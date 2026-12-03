"""Run a pipeline command on the us-east-1 batch runner, where reading the bucket costs nothing.

Scripts run on a workstation read the data bucket over the internet, at
$0.09/GB, and rocktalk/s3_cache.py stops them at ROCKTALK_S3_DAILY_GB a day.
Corpus-wide passes belong on the runner instead (terraform/batch_runner.tf):
an instance in us-east-1, launched for a batch and terminated once idle.
Examples are a full re-ingest, extract_pdf_dmu.py --all,
unit_coverage.py --refresh, and a tile build with nothing cached.

``submit`` does four things:
1. Ships this checkout's code to s3://$BUCKET_NAME/batch/jobs/<id>/: its
   tracked files as they are on disk, plus untracked .py/.sql files under
   rocktalk/ and tests/, never anything that looks like a secret.
2. Launches the runner from its launch template if none is running.
3. Runs the command there under systemd (deploy/batch/run-job.sh), from the
   same folder relative to the checkout as here, with a .env built from
   Parameter Store.
4. Follows the job's log.
review/ on the runner persists from one job to the next, and in S3 from one
box to the next. ``fetch`` brings a job's review/ outputs back to
review/batch/<id>/.

    uv run python rocktalk/ops/batch_run.py submit -- python rocktalk/descriptions/extract_pdf_dmu.py --all --no-ocr
    cd rocktalk && uv run python ops/batch_run.py submit --name reingest-utah -- \\
        python ingest/ingest_features.py --reingest --publisher '%Utah%' --shard 0/4
    uv run python rocktalk/ops/batch_run.py logs <id> -f
    uv run python rocktalk/ops/batch_run.py list
    uv run python rocktalk/ops/batch_run.py fetch <id>
    uv run python rocktalk/ops/batch_run.py journal <id>   # its systemd journal, if its log never reached S3
    uv run python rocktalk/ops/batch_run.py stop       # terminate it now, not after the idle timer
    uv run python rocktalk/ops/batch_run.py submit --name check -- python rocktalk/ops/batch_run.py check

LLM passes that use ``--llm-backend claude-code`` can't run on the runner.
Run the rules-only pass there, fetch its run log, and run the LLM over what's
left here. docs/deploy.md, "Batch runner", has the one-time setup.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

log = logging.getLogger("batch_run")

APPLICATION_TAG = "rocktalk-batch"  # terraform/batch_runner.tf
LAUNCH_TEMPLATE = "rocktalk-batch"  # terraform/batch_runner.tf
# A box is used in this order of states, then oldest first. Terminated and
# shutting-down boxes are gone; stopped ones were stopped by hand.
RUNNER_STATES = ("running", "pending", "stopping", "stopped")
JOB_PREFIX = "batch/jobs/"
JOB_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[a-z0-9-]{1,40}-[a-z0-9]{4}$")
BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
REGION_RE = re.compile(r"^[a-z]{2}-[a-z]+-[0-9]$")
# Untracked files that go along: new code not committed yet. A checkout also
# holds untracked keyfiles and .env backups; nothing that looks like a secret
# is ever shipped, tracked or not, unless git tracks it.
UNTRACKED_DIRS = ("rocktalk/", "tests/")
UNTRACKED_SUFFIXES = (".py", ".sql")
UNTRACKED_MAX_BYTES = 1_000_000
SECRET_RE = re.compile(
    r"(^|/)\.env|key|secret|credential|token|password|\.pem$|id_rsa", re.I
)
BOOTSTRAP_MARKER = "/var/lib/rocktalk/bootstrap-complete"
JOB_SCRIPTS = (
    "deploy/batch/start-job.sh",
    "deploy/batch/run-job.sh",
)  # ship with each job
# The runner reaches Postgres only over the VPC peering: a run-job.sh without
# this can't connect from it, so submit refuses a checkout that has one.
RUN_JOB_NEEDS = "DB_HOST"


# ------------------------------------------------------------------- jobs


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40].strip("-") or "job"


def new_job_id(name: str, now: dt.datetime | None = None) -> str:
    """<UTC time>-<slug of name>-<4 random characters>; it sorts by time."""
    now = now or dt.datetime.now(dt.timezone.utc)
    rand = "".join(
        secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(4)
    )
    return check_job_id(f"{now:%Y%m%dT%H%M%SZ}-{slug(name)}-{rand}")


def check_job_id(job: str) -> str:
    if not JOB_ID_RE.match(job):
        raise SystemExit(f"not a job id: {job!r}")
    return job


def start_command(job: str, bucket: str, region: str, max_hours: int) -> str:
    """The shell script sent through SSM (AWS-RunShellScript, as root, run
    with sh): copy the job down, then hand over to start-job.sh. Every value
    in it is checked against a strict pattern first."""
    check_job_id(job)
    if not BUCKET_RE.match(bucket):
        raise SystemExit(f"not a bucket name: {bucket!r}")
    if not REGION_RE.match(region):
        raise SystemExit(f"not a region: {region!r}")
    max_hours = int(max_hours)
    if not 1 <= max_hours <= 999:
        raise SystemExit("--max-hours must be 1 to 999")
    src = f"s3://{bucket}/{JOB_PREFIX}{job}"
    return "\n".join(
        [
            "set -eu",
            f"for _ in $(seq 240); do [ -f {BOOTSTRAP_MARKER} ] && break; sleep 5; done",
            f"[ -f {BOOTSTRAP_MARKER} ] || {{ echo \"the runner's first-boot setup hasn't finished\" >&2; exit 1; }}",
            "touch /var/lib/rocktalk/last-active",
            f"dir=/srv/rocktalk/jobs/{job}",
            'mkdir -p "$dir/src"',
            f'aws s3 cp --only-show-errors --region {region} {src}/code.tar.gz "$dir/code.tar.gz"',
            f'aws s3 cp --only-show-errors --region {region} {src}/job.json "$dir/job.json"',
            'tar -xzf "$dir/code.tar.gz" -C "$dir/src"',
            f'exec bash "$dir/src/deploy/batch/start-job.sh" {job} {bucket} {region} {max_hours}',
        ]
    )


# ------------------------------------------------------------------- code


def repo_root(start: Path) -> Path:
    out = subprocess.run(
        ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(out.stdout.strip())


def _git_ls(root: Path, *args: str) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", *args],
        capture_output=True,
        check=True,
    ).stdout
    return [p for p in out.decode().split("\0") if p]


def code_files(root: Path) -> tuple[list[str], list[str], list[str]]:
    """What submit ships: (all files, the untracked ones among them, the
    untracked ones refused as secret-looking or too big)."""
    tracked = [p for p in _git_ls(root, "-c") if (root / p).is_file()]
    extra, refused = [], []
    for p in _git_ls(root, "-o", "--exclude-standard", "--", *UNTRACKED_DIRS):
        if not p.endswith(UNTRACKED_SUFFIXES):
            continue
        if SECRET_RE.search(p) or (root / p).stat().st_size > UNTRACKED_MAX_BYTES:
            refused.append(p)
        else:
            extra.append(p)
    return sorted(set(tracked) | set(extra)), sorted(extra), sorted(refused)


def make_tarball(root: Path, files: list[str], dest: Path) -> int:
    with tarfile.open(dest, "w:gz") as tf:
        for p in files:
            tf.add(root / p, arcname=p, recursive=False)
    return dest.stat().st_size


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True
    ).stdout.strip()


# ----------------------------------------------------------------- the box


def find_runner(ec2) -> dict | None:
    """The runner if there is one, or None. There's normally one at most, but
    two submits at once can launch two: take a running one, the oldest."""
    resp = ec2.describe_instances(
        Filters=[
            {"Name": "tag:Application", "Values": [APPLICATION_TAG]},
            {"Name": "instance-state-name", "Values": list(RUNNER_STATES)},
        ]
    )
    found = [i for r in resp["Reservations"] for i in r["Instances"]]
    if not found:
        return None
    return min(
        found,
        key=lambda i: (
            RUNNER_STATES.index(i["State"]["Name"]),
            str(i.get("LaunchTime", "")),
        ),
    )


def launch_runner(ec2) -> dict:
    """Launch a runner from its launch template; the new instance."""
    from botocore.exceptions import ClientError

    try:
        inst = ec2.run_instances(
            LaunchTemplate={
                "LaunchTemplateName": LAUNCH_TEMPLATE,
                "Version": "$Default",
            },
            MinCount=1,
            MaxCount=1,
        )["Instances"][0]
    except ClientError as e:
        err = e.response.get("Error", {})
        if err.get("Code", "").startswith("InvalidLaunchTemplateName"):
            raise SystemExit(
                f"no launch template {LAUNCH_TEMPLATE}: apply terraform/batch_runner.tf "
                'first (docs/deploy.md, "Batch runner")'
            ) from None
        if err.get("Code") == "UnauthorizedOperation" and "iam:PassRole" in err.get(
            "Message", ""
        ):
            raise SystemExit(
                "not allowed to pass the runner's role to EC2: add this IAM user to "
                "batch_launch_users in terraform.tfvars and apply (docs/deploy.md, "
                '"Batch runner")'
            ) from None
        raise
    log.info(
        "launched the runner %s; its first boot takes a few minutes", inst["InstanceId"]
    )
    return inst


def ensure_running(
    ec2, ssm, instance: dict, *, poll: float = 5.0, timeout: float = 900
) -> None:
    """Start the runner if it was stopped by hand (or is stopping), and wait
    until it's running and SSM can reach it."""
    iid, state = instance["InstanceId"], instance["State"]["Name"]
    if state == "stopping":
        log.info("the runner is stopping; waiting to start it again")
        ec2.get_waiter("instance_stopped").wait(InstanceIds=[iid])
        state = "stopped"
    if state == "stopped":
        log.info("starting the runner %s", iid)
        ec2.start_instances(InstanceIds=[iid])
    ec2.get_waiter("instance_running").wait(InstanceIds=[iid])
    deadline = time.monotonic() + timeout
    while True:
        info = ssm.describe_instance_information(
            Filters=[{"Key": "InstanceIds", "Values": [iid]}]
        )["InstanceInformationList"]
        if info and info[0].get("PingStatus") == "Online":
            return
        if time.monotonic() > deadline:
            raise SystemExit(
                f"the runner {iid} didn't come online in SSM within {timeout:.0f} s"
            )
        time.sleep(poll)


def ensure_runner(ec2, ssm, *, poll: float = 5.0, timeout: float = 900) -> str:
    """A running runner's instance id: the one already up, or a new one."""
    instance = find_runner(ec2) or launch_runner(ec2)
    ensure_running(ec2, ssm, instance, poll=poll, timeout=timeout)
    return instance["InstanceId"]


def run_on_runner(
    ssm, instance_id: str, script: str, *, comment: str, poll: float = 2.0
) -> dict:
    """Run a shell script on the runner as root through SSM and wait for it;
    the command invocation (Status, StandardOutputContent, ...)."""
    from botocore.exceptions import ClientError

    cid = ssm.send_command(
        InstanceIds=[instance_id],
        DocumentName="AWS-RunShellScript",
        Parameters={"commands": [script], "executionTimeout": ["1800"]},
        Comment=comment,
    )["Command"]["CommandId"]
    while True:
        time.sleep(poll)
        try:
            inv = ssm.get_command_invocation(CommandId=cid, InstanceId=instance_id)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "InvocationDoesNotExist":
                continue
            raise
        if inv["Status"] not in ("Pending", "InProgress", "Delayed"):
            return inv


def run_start(ssm, instance_id: str, script: str, *, poll: float = 2.0) -> str:
    """Send the start script and wait for it: it ends as soon as the job's
    systemd unit has started."""
    inv = run_on_runner(
        ssm, instance_id, script, comment="rocktalk batch job", poll=poll
    )
    if inv["Status"] != "Success":
        raise SystemExit(
            f"starting the job failed ({inv['Status']}):\n"
            f"{inv.get('StandardErrorContent', '')[-3000:]}"
        )
    return inv.get("StandardOutputContent", "")


def journal_command(job: str, lines: int = 80) -> str:
    """What `journal` runs on the runner: the job unit's journal, and the
    end of its log as written on the box (for when uploads to S3 failed)."""
    check_job_id(job)
    lines = int(lines)
    return "\n".join(
        [
            f"journalctl -u rocktalk-job-{job} --no-pager -n {lines} || true",
            f"echo '== /srv/rocktalk/jobs/{job}/log.txt'",
            f"tail -n {lines} /srv/rocktalk/jobs/{job}/log.txt || true",
        ]
    )


# ---------------------------------------------------------- connection


def replace_host(url: str, host: str) -> str:
    """The connection URL with ``host`` in place of its own host, keeping the
    user, password, port, database and options. run-job.sh points the job's
    CONNECTION_STRING at the host reached over the VPC peering with it."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url.strip())
    userinfo, at, _ = parts.netloc.rpartition("@")
    if not parts.scheme.startswith("postgres") or not parts.hostname or not host:
        raise ValueError("not a postgresql:// URL with a host")
    port = f":{parts.port}" if parts.port else ""
    return urlunsplit(parts._replace(netloc=f"{userinfo}{at}{host}{port}"))


def client_route(addr: str | None) -> str:
    """How a connection whose inet_client_addr() is ``addr`` reached Postgres:
    a private address came over the VPC peering, a public one over the
    internet (through the Crunchy Bridge firewall)."""
    import ipaddress

    if not addr:
        return "over a local socket"
    return (
        "over the VPC peering"
        if ipaddress.ip_address(addr).is_private
        else "over the internet"
    )


# ------------------------------------------------------------- job files


def _missing(e) -> bool:
    return e.response.get("Error", {}).get("Code") in (
        "NoSuchKey",
        "404",
        "InvalidRange",
        "416",
    )


def read_from(s3, bucket: str, key: str, offset: int) -> bytes:
    """The object's bytes from ``offset`` on; b"" if it doesn't exist yet or
    has nothing new. (Logs are a few kB, so these reads aren't charged to the
    egress ledger.)"""
    from botocore.exceptions import ClientError

    try:
        return s3.get_object(Bucket=bucket, Key=key, Range=f"bytes={offset}-")[
            "Body"
        ].read()
    except ClientError as e:
        if _missing(e):
            return b""
        raise


def job_status(s3, bucket: str, job: str) -> dict | None:
    from botocore.exceptions import ClientError

    try:
        body = s3.get_object(Bucket=bucket, Key=f"{JOB_PREFIX}{job}/status.json")[
            "Body"
        ].read()
    except ClientError as e:
        if _missing(e):
            return None
        raise
    return json.loads(body)


def follow(
    s3,
    bucket: str,
    job: str,
    *,
    poll: float = 10.0,
    out=None,
    status_timeout: float = 900.0,
) -> int | None:
    """Print the job's log as it grows, until it's done; its exit code. A job
    writes its status.json first thing, so none after ``status_timeout``
    seconds means it can't reach S3: stop, and point at its journal."""
    out = out or sys.stdout
    key, offset = f"{JOB_PREFIX}{job}/log.txt", 0
    started = time.monotonic()
    while True:
        status = job_status(s3, bucket, job)
        if status is None and time.monotonic() - started > status_timeout:
            raise SystemExit(
                f"job {job} hasn't written s3://{bucket}/{JOB_PREFIX}{job}/status.json "
                f"in {status_timeout / 60:.0f} minutes; see what happened with "
                f"`uv run python rocktalk/ops/batch_run.py journal {job}`"
            )
        data = read_from(s3, bucket, key, offset)
        if data:
            out.write(data.decode(errors="replace"))
            out.flush()
            offset += len(data)
        if status and status.get("state") == "done":
            return status.get("exit_code")
        time.sleep(poll)


def list_jobs(s3, bucket: str, limit: int = 20) -> list[tuple[str, dict | None]]:
    jobs = []
    for page in s3.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=JOB_PREFIX, Delimiter="/"
    ):
        jobs += [
            p["Prefix"][len(JOB_PREFIX) :].rstrip("/")
            for p in page.get("CommonPrefixes", [])
        ]
    jobs = sorted((j for j in jobs if JOB_ID_RE.match(j)), reverse=True)[:limit]
    return [(j, job_status(s3, bucket, j)) for j in jobs]


def fetch_outputs(s3, bucket: str, job: str, root: Path) -> Path:
    """The job's log, status and review/ outputs, into review/batch/<id>/."""
    import s3_cache

    dest = root / "review" / "batch" / check_job_id(job)
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("log.txt", "status.json"):
        data = read_from(s3, bucket, f"{JOB_PREFIX}{job}/{name}", 0)
        if data:
            (dest / name).write_bytes(data)
    tgz = dest / "review.tar.gz"
    s3_cache.download_file(s3, bucket, f"{JOB_PREFIX}{job}/review.tar.gz", tgz)
    try:
        with tarfile.open(tgz) as tf:
            tf.extractall(dest, filter="data")  # no absolute paths, .. or outside links
    finally:
        tgz.unlink(missing_ok=True)
    return dest


# ------------------------------------------------------------------- check


def check() -> int:
    """Run as a job (submit -- python rocktalk/ops/batch_run.py check): report the
    runner's environment, tools, database and S3 reads; exit 1 if any fails."""
    from dotenv import load_dotenv

    load_dotenv()
    failed = []

    def report(name: str, ok: bool, detail: str) -> None:
        print(f"{'ok  ' if ok else 'FAIL'}  {name}: {detail}", flush=True)
        if not ok:
            failed.append(name)

    report(
        "ROCKTALK_IN_AWS",
        os.getenv("ROCKTALK_IN_AWS") == "1",
        f"{os.getenv('ROCKTALK_IN_AWS')!r} (S3 reads here aren't charged to an egress cap)",
    )
    for tool, flag in (
        ("tippecanoe", "--version"),
        ("tesseract", "--version"),
        ("ogr2ogr", "--version"),
        ("ocrmypdf", "--version"),
        ("aws", "--version"),
    ):
        exe = shutil.which(tool)
        if not exe:
            report(tool, False, "not on PATH")
            continue
        res = subprocess.run([exe, flag], capture_output=True, text=True, timeout=60)
        first = (res.stdout or res.stderr).strip().splitlines()[:1]
        report(
            tool, res.returncode == 0, first[0] if first else f"exit {res.returncode}"
        )
    key = None
    try:
        from sqlalchemy import create_engine, text

        with create_engine(os.environ["CONNECTION_STRING"]).connect() as c:
            n = c.execute(
                text("SELECT count(*) FROM dataset WHERE status = 'ingested'")
            ).scalar()
            key = c.execute(
                text(
                    "SELECT s3_feature_key FROM dataset WHERE s3_feature_key IS NOT NULL "
                    "ORDER BY feature_count LIMIT 1"
                )
            ).scalar()
            addr = c.execute(text("SELECT host(inet_client_addr())")).scalar()
        report(
            "database",
            True,
            f"{n} ingested datasets, from {addr} ({client_route(addr)})",
        )
    except Exception as e:
        report("database", False, f"{type(e).__name__}: {e}"[:300])
    if key:
        try:
            import boto3
            import s3_cache

            s3 = boto3.Session(
                region_name=os.getenv("AWS_REGION") or "us-east-1"
            ).client("s3")
            f = s3_cache.fetch(s3, os.environ["BUCKET_NAME"], key)
            report(
                "S3 through the cache",
                True,
                f"{key} ({s3_cache.human(f.size)}, "
                f"{'hit' if f.hit else 'downloaded'}); ledger today: {s3_cache.used_today()} bytes",
            )
        except (
            BaseException
        ) as e:  # EgressCapExceeded too: it would mean no ROCKTALK_IN_AWS
            report("S3 through the cache", False, f"{type(e).__name__}: {e}"[:300])
    print("all good" if not failed else f"failed: {', '.join(failed)}", flush=True)
    return 1 if failed else 0


# --------------------------------------------------------------------- CLI


def _session():
    import boto3
    from dotenv import load_dotenv

    load_dotenv()
    profile = os.getenv("AWS_PROFILE") or None
    region = os.getenv("AWS_REGION") or "us-east-1"
    bucket = os.getenv("BUCKET_NAME")
    if not bucket:
        raise SystemExit("BUCKET_NAME is required (from .env)")
    sess = boto3.Session(profile_name=profile, region_name=region)
    return sess, bucket, region


def submit(args) -> int:
    root = repo_root(Path.cwd())
    try:
        cwd = Path.cwd().resolve().relative_to(root.resolve())
    except ValueError:
        cwd = Path(".")
    files, extra, refused = code_files(root)
    missing = [f for f in JOB_SCRIPTS if f not in files]
    if missing:
        raise SystemExit(
            f"this checkout has no {', '.join(missing)}: it predates the batch "
            "runner, so merge main into it first"
        )
    if RUN_JOB_NEEDS not in (root / JOB_SCRIPTS[1]).read_text():
        raise SystemExit(
            f"this checkout's {JOB_SCRIPTS[1]} predates the runner's move to the "
            "VPC peering (#195), so its jobs couldn't reach the database: merge main into it first"
        )
    if refused:
        log.warning(
            "not shipped (untracked, and secret-looking or over 1 MB): %s",
            ", ".join(refused),
        )
    if extra:
        log.info("shipping %d untracked files: %s", len(extra), ", ".join(extra))
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        raise SystemExit(
            "give the command after --, e.g. submit -- python rocktalk/units/unit_coverage.py"
        )
    sess, bucket, region = _session()
    s3, ec2, ssm = sess.client("s3"), sess.client("ec2"), sess.client("ssm")
    job = new_job_id(args.name or root.name)
    with tempfile.TemporaryDirectory(prefix="batch_run_") as tmp:
        tgz = Path(tmp) / "code.tar.gz"
        size = make_tarball(root, files, tgz)
        doc = {
            "argv": command,
            "cwd": cwd.as_posix(),
            "worktree": str(root),
            "git_head": _git(root, "rev-parse", "HEAD"),
            "dirty": bool(_git(root, "status", "--porcelain", "--untracked-files=no")),
            "files": len(files),
            "submitted_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        s3.upload_file(str(tgz), bucket, f"{JOB_PREFIX}{job}/code.tar.gz")
        s3.put_object(
            Bucket=bucket,
            Key=f"{JOB_PREFIX}{job}/job.json",
            Body=json.dumps(doc, indent=2).encode(),
            ContentType="application/json",
        )
    log.info(
        "job %s: %d files (%.1f MB) from %s @ %s%s",
        job,
        len(files),
        size / 1e6,
        root,
        doc["git_head"][:9],
        " + local changes" if doc["dirty"] else "",
    )
    instance_id = ensure_runner(ec2, ssm)
    print(
        run_start(
            ssm, instance_id, start_command(job, bucket, region, args.max_hours)
        ).strip(),
        flush=True,
    )
    if args.no_follow:
        print(f"follow it with: uv run python rocktalk/ops/batch_run.py logs {job} -f")
        return 0
    code = follow(s3, bucket, job)
    print(
        f"job {job} finished with exit code {code}; "
        f"its review/ outputs: uv run python rocktalk/ops/batch_run.py fetch {job}",
        flush=True,
    )
    return int(code or 0)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("submit", help="run a command on the runner")
    p.add_argument(
        "--name",
        help="a few words for the job id (default: the checkout's folder name)",
    )
    p.add_argument(
        "--max-hours",
        type=int,
        default=24,
        help="stop the job after this long (default 24)",
    )
    p.add_argument(
        "--no-follow", action="store_true", help="return once the job has started"
    )
    p.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="-- then the command, as you'd run it here",
    )
    p = sub.add_parser("logs", help="print a job's log")
    p.add_argument("job")
    p.add_argument("-f", "--follow", action="store_true")
    p = sub.add_parser("status", help="the runner's state and the latest jobs")
    sub.add_parser("list", help="the latest jobs and how they ended")
    p = sub.add_parser(
        "fetch", help="download a job's review/ outputs into review/batch/<id>/"
    )
    p.add_argument("job")
    p = sub.add_parser(
        "journal",
        help="a job's systemd journal and on-box log, through SSM "
        "(when its log never reached S3)",
    )
    p.add_argument("job")
    sub.add_parser("stop", help="terminate the runner now; a running job is killed")
    sub.add_parser(
        "check", help="run as a job: check the runner's tools, database and S3 reads"
    )
    p = sub.add_parser(
        "replace-host",
        help="(run-job.sh) print the connection URL read from stdin "
        "with this host in place of its own",
    )
    p.add_argument("host")
    args = ap.parse_args(argv)

    if args.cmd == "submit":
        return submit(args)
    if args.cmd == "check":
        return check()
    if args.cmd == "replace-host":
        try:
            print(replace_host(sys.stdin.read(), args.host))
        except ValueError as e:
            raise SystemExit(str(e)) from None
        return 0
    sess, bucket, _ = _session()
    s3 = sess.client("s3")
    if args.cmd == "logs":
        job = check_job_id(args.job)
        if args.follow:
            code = follow(s3, bucket, job)
            print(f"== exit code {code}")
        else:
            sys.stdout.write(
                read_from(s3, bucket, f"{JOB_PREFIX}{job}/log.txt", 0).decode(
                    errors="replace"
                )
            )
    elif args.cmd in ("list", "status"):
        if args.cmd == "status":
            inst = find_runner(sess.client("ec2"))
            print(
                f"runner {inst['InstanceId']} ({inst['InstanceType']}): {inst['State']['Name']}"
                if inst
                else "no runner: the next submit launches one"
            )
        for job, st in list_jobs(s3, bucket, 10 if args.cmd == "status" else 20):
            state = (
                "?"
                if st is None
                else (
                    f"exit {st.get('exit_code')}"
                    if st.get("state") == "done"
                    else st.get("state")
                )
            )
            print(f"  {job}  {state}")
    elif args.cmd == "fetch":
        root = repo_root(Path.cwd())
        print(f"into {fetch_outputs(s3, bucket, args.job, root)}")
    elif args.cmd == "journal":
        job = check_job_id(args.job)
        inst = find_runner(sess.client("ec2"))
        if not inst or inst["State"]["Name"] != "running":
            raise SystemExit(
                f"the runner is {inst['State']['Name'] if inst else 'gone'}; its S3 log: "
                f"uv run python rocktalk/ops/batch_run.py logs {job}"
            )
        inv = run_on_runner(
            sess.client("ssm"),
            inst["InstanceId"],
            journal_command(job),
            comment="rocktalk batch journal",
        )
        sys.stdout.write(
            inv.get("StandardOutputContent", "") + inv.get("StandardErrorContent", "")
        )
    elif args.cmd == "stop":
        inst = find_runner(sess.client("ec2"))
        if not inst:
            print("no runner to stop")
            return 0
        sess.client("ec2").terminate_instances(InstanceIds=[inst["InstanceId"]])
        print(
            f"terminating {inst['InstanceId']}; its review/ goes to S3 as it shuts down"
        )
    return 0


if __name__ == "__main__":
    sys.path.insert(
        0, str(Path(__file__).resolve().parents[1])
    )  # rocktalk/, for s3_cache
    raise SystemExit(main())
