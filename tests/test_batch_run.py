"""rocktalk/ops/batch_run.py: job ids, what gets shipped, the start script, and the
runner's start/follow logic against fake AWS clients."""

import datetime as dt
import io
import json
import subprocess
import tarfile

import pytest
from botocore.exceptions import ClientError

from ops import batch_run


# ----------------------------------------------------------------- job ids


def test_job_ids_sort_by_time_and_are_safe():
    job = batch_run.new_job_id(
        "Re-ingest Utah (#16)!",
        dt.datetime(2026, 11, 20, 15, 4, 5, tzinfo=dt.timezone.utc),
    )
    assert job.startswith("20261120T150405Z-re-ingest-utah-16-")
    assert batch_run.JOB_ID_RE.match(job)
    assert batch_run.slug("") == "job" and len(batch_run.slug("x" * 99)) == 40


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "x",
        "20261120T150405Z-a-abcd; rm -rf /",
        "20261120T150405Z-A-abcd",
        "../20261120T150405Z-a-abcd",
    ],
)
def test_check_job_id_rejects(bad):
    with pytest.raises(SystemExit):
        batch_run.check_job_id(bad)


def test_start_command_only_carries_checked_values():
    job = "20261120T150405Z-utah-ab12"
    script = batch_run.start_command(job, "surficialgeology", "us-east-1", 12)
    assert script.splitlines()[0] == "set -eu"  # sh, not bash, runs it
    assert script.splitlines()[-1] == (
        f'exec bash "$dir/src/deploy/batch/start-job.sh" {job} surficialgeology us-east-1 12'
    )
    assert f"s3://surficialgeology/batch/jobs/{job}/code.tar.gz" in script
    for bucket, region, hours in [
        ("Bad_Bucket", "us-east-1", 1),
        ("b; reboot", "us-east-1", 1),
        ("bucket", "us-east-1; reboot", 1),
        ("bucket", "us-east-1", 0),
    ]:
        with pytest.raises(SystemExit):
            batch_run.start_command(job, bucket, region, hours)


# ------------------------------------------------------------------ the code


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "wt"
    (root / "rocktalk").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "deploy").mkdir()
    (root / "rocktalk" / "ingest.py").write_text("print('tracked')\n")
    (root / "rocktalk" / "api_keys.py").write_text(
        "# tracked, so shipped despite its name\n"
    )
    (root / "deploy" / "run.sh").write_text("echo\n")
    (root / "gone.py").write_text("x\n")
    (root / ".gitignore").write_text("review/\n.env\n")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(
        root,
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=t",
        "commit",
        "-qm",
        "init",
    )
    (root / "gone.py").unlink()  # deleted, not committed
    (root / "rocktalk" / "ingest.py").write_text("print('changed')\n")
    (root / "rocktalk" / "new_family.py").write_text(
        "NEW = 1\n"
    )  # untracked code: shipped
    (root / "tests" / "test_new.py").write_text("def test(): pass\n")
    (root / "rocktalk" / "notes.txt").write_text("not code\n")
    (root / "rocktalk" / "aws_secret.py").write_text("KEY = 'x'\n")
    (root / "rocktalk" / "huge.py").write_text("#" * 1_100_000)
    (root / "keyfile").write_text("PRIVATE\n")  # untracked, top level
    (root / ".env.bak-pre-rocktalk").write_text("CONNECTION_STRING=secret\n")
    (root / ".env").write_text("CONNECTION_STRING=secret\n")  # ignored
    (root / "review").mkdir()
    (root / "review" / "run.jsonl").write_text("{}\n")  # ignored
    return root


def test_code_files_ships_code_and_never_secrets(checkout):
    files, extra, refused = batch_run.code_files(checkout)
    assert files == [
        ".gitignore",
        "deploy/run.sh",
        "rocktalk/api_keys.py",
        "rocktalk/ingest.py",
        "rocktalk/new_family.py",
        "tests/test_new.py",
    ]
    assert extra == ["rocktalk/new_family.py", "tests/test_new.py"]
    assert refused == ["rocktalk/aws_secret.py", "rocktalk/huge.py"]


def test_tarball_has_the_files_as_they_are_on_disk(checkout, tmp_path):
    files, _, _ = batch_run.code_files(checkout)
    tgz = tmp_path / "code.tar.gz"
    batch_run.make_tarball(checkout, files, tgz)
    with tarfile.open(tgz) as tf:
        assert sorted(tf.getnames()) == files
        assert tf.extractfile("rocktalk/ingest.py").read() == b"print('changed')\n"


# -------------------------------------------------------------------- the box


class Waiter:
    def __init__(self, log, name):
        self.log, self.name = log, name

    def wait(self, **kw):
        self.log.append(("wait", self.name))


class FakeEC2:
    def __init__(self, *states, launch_error=None):
        self.instances = [
            {
                "InstanceId": f"i-{n}",
                "InstanceType": "m7g.4xlarge",
                "State": {"Name": s},
                "LaunchTime": f"2026-11-22T0{n}:00:00",
            }
            for n, s in enumerate(states)
        ]
        self.launch_error = launch_error
        self.log = []

    def describe_instances(self, Filters):
        assert {"Name": "tag:Application", "Values": ["rocktalk-batch"]} in Filters
        wanted = next(
            f["Values"] for f in Filters if f["Name"] == "instance-state-name"
        )
        return {
            "Reservations": [
                {
                    "Instances": [
                        i for i in self.instances if i["State"]["Name"] in wanted
                    ]
                }
            ]
        }

    def run_instances(self, LaunchTemplate, MinCount, MaxCount):
        assert LaunchTemplate == {
            "LaunchTemplateName": "rocktalk-batch",
            "Version": "$Default",
        }
        assert MinCount == MaxCount == 1
        if self.launch_error:
            code, message = self.launch_error
            raise ClientError(
                {"Error": {"Code": code, "Message": message}}, "RunInstances"
            )
        self.log.append(("launch",))
        inst = {"InstanceId": "i-new", "State": {"Name": "pending"}}
        self.instances.append(inst)
        return {"Instances": [inst]}

    def start_instances(self, InstanceIds):
        self.log.append(("start", InstanceIds[0]))

    def get_waiter(self, name):
        return Waiter(self.log, name)


class FakeSSM:
    def __init__(self, pings=("Online",), invocations=("InProgress", "Success")):
        self.pings, self.invocations = list(pings), list(invocations)
        self.sent = []

    def describe_instance_information(self, Filters):
        return {
            "InstanceInformationList": [{"PingStatus": self.pings.pop(0)}]
            if self.pings
            else []
        }

    def send_command(self, **kw):
        self.sent.append(kw)
        return {"Command": {"CommandId": "c-1"}}

    def get_command_invocation(self, CommandId, InstanceId):
        status = self.invocations.pop(0)
        return {
            "Status": status,
            "StandardOutputContent": "started rocktalk-job-x\n",
            "StandardErrorContent": "boom" if status == "Failed" else "",
        }


def test_find_runner():
    assert batch_run.find_runner(FakeEC2()) is None
    assert batch_run.find_runner(FakeEC2("terminated", "shutting-down")) is None
    assert batch_run.find_runner(FakeEC2("stopped"))["InstanceId"] == "i-0"
    # Two submits at once can launch two: a running one wins, then the oldest.
    assert batch_run.find_runner(FakeEC2("pending", "running"))["InstanceId"] == "i-1"
    assert batch_run.find_runner(FakeEC2("running", "running"))["InstanceId"] == "i-0"


def test_ensure_runner_uses_a_running_box_or_launches_one():
    ec2 = FakeEC2("terminated", "running")
    assert batch_run.ensure_runner(ec2, FakeSSM(), poll=0) == "i-1"
    assert ec2.log == [("wait", "instance_running")]
    ec2 = FakeEC2("terminated")
    assert (
        batch_run.ensure_runner(
            ec2, FakeSSM(pings=["ConnectionLost", "Online"]), poll=0
        )
        == "i-new"
    )
    assert ec2.log == [("launch",), ("wait", "instance_running")]


@pytest.mark.parametrize(
    "code, message, says",
    [
        (
            "InvalidLaunchTemplateName.NotFoundException",
            "",
            "apply terraform/batch_runner.tf",
        ),
        (
            "UnauthorizedOperation",
            "User: x is not authorized to perform: iam:PassRole on resource: y",
            "batch_launch_users",
        ),
    ],
)
def test_launch_runner_explains_what_to_apply(code, message, says):
    with pytest.raises(SystemExit, match=says):
        batch_run.launch_runner(FakeEC2(launch_error=(code, message)))


def test_launch_runner_passes_other_errors_on():
    with pytest.raises(ClientError):
        batch_run.launch_runner(
            FakeEC2(launch_error=("InsufficientInstanceCapacity", "none left"))
        )


@pytest.mark.parametrize(
    "state, log",
    [
        ("running", [("wait", "instance_running")]),
        ("stopped", [("start", "i-0"), ("wait", "instance_running")]),
        (
            "stopping",
            [
                ("wait", "instance_stopped"),
                ("start", "i-0"),
                ("wait", "instance_running"),
            ],
        ),
    ],
)
def test_ensure_running(state, log):
    ec2 = FakeEC2(state)
    batch_run.ensure_running(
        ec2, FakeSSM(pings=["ConnectionLost", "Online"]), ec2.instances[0], poll=0
    )
    assert ec2.log == log


def test_ensure_running_gives_up(monkeypatch):
    ec2 = FakeEC2("running")
    with pytest.raises(SystemExit, match="online"):
        batch_run.ensure_running(
            ec2, FakeSSM(pings=[]), ec2.instances[0], poll=0, timeout=0
        )


def test_run_start_waits_for_the_ssm_command():
    ssm = FakeSSM()
    out = batch_run.run_start(ssm, "i-0", "set -eu", poll=0)
    assert out.startswith("started")
    assert ssm.sent[0]["DocumentName"] == "AWS-RunShellScript"
    assert ssm.sent[0]["Parameters"]["commands"] == ["set -eu"]
    with pytest.raises(SystemExit, match="boom"):
        batch_run.run_start(FakeSSM(invocations=["Failed"]), "i-0", "x", poll=0)


# ------------------------------------------------------------------ job files


class Body(io.BytesIO):
    """A botocore StreamingBody's read() and iter_chunks()."""

    def iter_chunks(self, size=1024):
        while chunk := self.read(size):
            yield chunk


class FakeS3:
    def __init__(self, objects):
        self.objects = objects
        self.reads = 0

    def get_object(self, Bucket, Key, Range=None, **kw):
        self.reads += 1
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        data = self.objects[Key]() if callable(self.objects[Key]) else self.objects[Key]
        start = int(Range.removeprefix("bytes=").rstrip("-")) if Range else 0
        if Range and start >= len(data):
            raise ClientError({"Error": {"Code": "InvalidRange"}}, "GetObject")
        return {
            "Body": Body(data[start:]),
            "ContentLength": len(data) - start,
            "ETag": '"e"',
        }


def test_follow_prints_the_log_as_it_grows_until_done():
    job = "20261120T150405Z-utah-ab12"
    pieces = iter([b"== job\n", b"== job\nline 1\n", b"== job\nline 1\n== exit 0\n"])
    current = {"log": b""}
    states = iter([None, {"state": "running"}, {"state": "done", "exit_code": 0}])

    def log():
        return current["log"]

    def status():
        st = next(states)
        current["log"] = next(pieces)
        if st is None:
            raise KeyError
        return json.dumps(st).encode()

    class S3(FakeS3):
        def get_object(self, Bucket, Key, Range=None, **kw):
            if Key.endswith("status.json"):
                try:
                    return {"Body": io.BytesIO(status())}
                except KeyError:
                    raise ClientError(
                        {"Error": {"Code": "NoSuchKey"}}, "GetObject"
                    ) from None
            return super().get_object(Bucket, Key, Range, **kw)

    s3 = S3({f"batch/jobs/{job}/log.txt": log})
    out = io.StringIO()
    assert batch_run.follow(s3, "b", job, poll=0, out=out) == 0
    assert out.getvalue() == "== job\nline 1\n== exit 0\n"


def test_fetch_outputs(tmp_path):
    job = "20261120T150405Z-utah-ab12"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        data = b'{"dataset_id": "d1"}\n'
        info = tarfile.TarInfo("review/pdf_dmu_runs.jsonl")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    objects = {
        f"batch/jobs/{job}/review.tar.gz": buf.getvalue(),
        f"batch/jobs/{job}/log.txt": b"== exit 0\n",
        f"batch/jobs/{job}/status.json": b'{"state": "done", "exit_code": 0}',
    }

    class S3(FakeS3):
        def get_object(self, Bucket, Key, Range=None, **kw):
            return super().get_object(Bucket, Key, Range)

    dest = batch_run.fetch_outputs(S3(objects), "b", job, tmp_path)
    assert dest == tmp_path / "review" / "batch" / job
    assert (
        dest / "review" / "pdf_dmu_runs.jsonl"
    ).read_bytes() == b'{"dataset_id": "d1"}\n'
    assert (dest / "log.txt").read_bytes() == b"== exit 0\n"
    assert not (dest / "review.tar.gz").exists()


def test_submit_refuses_a_checkout_without_the_job_scripts(checkout, monkeypatch):
    import argparse

    monkeypatch.chdir(checkout)
    args = argparse.Namespace(
        command=["--", "python", "x.py"], name=None, max_hours=1, no_follow=True
    )
    with pytest.raises(SystemExit, match="predates the batch runner"):
        batch_run.submit(args)


def test_follow_gives_up_when_the_job_never_reports(capsys):
    job = "20261120T150405Z-utah-ab12"
    with pytest.raises(
        SystemExit, match="batch_run.py journal 20261120T150405Z-utah-ab12"
    ):
        batch_run.follow(FakeS3({}), "b", job, poll=0, status_timeout=0)


def test_submit_refuses_a_run_job_from_before_the_peering(checkout, monkeypatch):
    import argparse

    (checkout / "deploy" / "batch").mkdir()
    (checkout / "deploy" / "batch" / "start-job.sh").write_text("echo\n")
    (checkout / "deploy" / "batch" / "run-job.sh").write_text(
        "# writes the parameter as it is\n"
    )
    _git(checkout, "add", "deploy/batch")
    monkeypatch.chdir(checkout)
    args = argparse.Namespace(
        command=["--", "python", "x.py"], name=None, max_hours=1, no_follow=True
    )
    with pytest.raises(SystemExit, match="VPC peering"):
        batch_run.submit(args)


# --------------------------------------------------------------- connection


@pytest.mark.parametrize(
    "url, want",
    [
        (
            "postgresql://u:p%40ss@p.abc.db.postgresbridge.com:5432/postgres?options=-csearch_path%3Drocktalk\n",
            "postgresql://u:p%40ss@i.abc.db.postgresbridge.com:5432/postgres?options=-csearch_path%3Drocktalk",
        ),
        (
            "postgres://u:pw@p.abc.db.postgresbridge.com/db",
            "postgres://u:pw@i.abc.db.postgresbridge.com/db",
        ),
        (
            "postgresql://p.abc.db.postgresbridge.com/db",
            "postgresql://i.abc.db.postgresbridge.com/db",
        ),
    ],
)
def test_replace_host_keeps_everything_but_the_host(url, want):
    assert batch_run.replace_host(url, "i.abc.db.postgresbridge.com") == want


@pytest.mark.parametrize(
    "url, host",
    [
        ("host=x dbname=y", "i.x"),
        ("postgresql:///db", "i.x"),
        ("postgresql://u@h/db", ""),
    ],
)
def test_replace_host_refuses(url, host):
    with pytest.raises(ValueError):
        batch_run.replace_host(url, host)


def test_replace_host_command_reads_stdin(monkeypatch, capsys):
    monkeypatch.setattr(
        "sys.stdin", io.StringIO("postgresql://u:pw@p.abc.example.com:5432/db\n")
    )
    assert batch_run.main(["replace-host", "i.abc.example.com"]) == 0
    assert capsys.readouterr().out == "postgresql://u:pw@i.abc.example.com:5432/db\n"


def test_client_route():
    assert batch_run.client_route("172.31.42.13") == "over the VPC peering"
    assert batch_run.client_route("54.87.154.3") == "over the internet"
    assert batch_run.client_route(None) == "over a local socket"


def test_journal_command():
    cmd = batch_run.journal_command("20261120T150405Z-utah-ab12", 50)
    assert (
        "journalctl -u rocktalk-job-20261120T150405Z-utah-ab12 --no-pager -n 50" in cmd
    )
    assert "tail -n 50 /srv/rocktalk/jobs/20261120T150405Z-utah-ab12/log.txt" in cmd
    with pytest.raises(SystemExit):
        batch_run.journal_command("x; reboot")
