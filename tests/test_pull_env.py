"""rocktalk/ops/pull_env.py: the shared .env from Parameter Store, its merge with
local lines, the per-checkout symlink, and the worktree hook."""

import os
import stat
import subprocess

import pytest

from ops import pull_env

CONN = "postgresql://u:p@db.example:5432/surficialgeology?options=-csearch_path%3Drocktalk,public"
RUNNER_SETTINGS = (
    "AWS_REGION=us-east-1\nBUCKET_NAME=surficialgeology\nROCKTALK_IN_AWS=1\n"
    "ROCKTALK_S3_CACHE=/srv/rocktalk/s3-cache\nTMPDIR=/srv/rocktalk/tmp"
)


class FakeSSM:
    def __init__(self, params):
        self.params, self.calls = params, []

    def get_parameter(self, Name, WithDecryption):
        self.calls.append((Name, WithDecryption))
        return {"Parameter": {"Value": self.params[Name]}}


def _ssm(conn=CONN):
    return FakeSSM(
        {
            "/rocktalk-batch/settings": RUNNER_SETTINGS,
            "/rocktalk-batch/connection-string": conn,
        }
    )


def test_fetch_takes_only_workstation_settings():
    ssm = _ssm()
    assert pull_env.fetch(ssm) == {
        "BUCKET_NAME": "surficialgeology",
        "AWS_REGION": "us-east-1",
        "CONNECTION_STRING": CONN,
    }
    assert ("/rocktalk-batch/connection-string", True) in ssm.calls


def test_fetch_takes_the_tiles_distribution_once_terraform_has_it():
    ssm = FakeSSM(
        {
            "/rocktalk-batch/settings": RUNNER_SETTINGS
            + "\nTILES_DISTRIBUTION_ID=E123",
            "/rocktalk-batch/connection-string": CONN,
        }
    )
    assert pull_env.fetch(ssm)["TILES_DISTRIBUTION_ID"] == "E123"


@pytest.mark.parametrize("conn", ["", "a\nb"])
def test_fetch_refuses_a_bad_connection_string(conn):
    with pytest.raises(SystemExit):
        pull_env.fetch(_ssm(conn))


def test_merge_keeps_local_lines_and_sets_managed_keys_in_place():
    existing = (
        "# mine\nCRAWLER_CONTACT_EMAIL=me@example.org\nexport CONNECTION_STRING=old\n"
        "BUCKET_NAME=surficialgeology\nCONNECTION_STRING=dup\n"
    )
    text, status = pull_env.merge(
        existing,
        {
            "CONNECTION_STRING": CONN,
            "BUCKET_NAME": "surficialgeology",
            "AWS_REGION": "us-east-1",
        },
    )
    assert text == (
        "# mine\nCRAWLER_CONTACT_EMAIL=me@example.org\n"
        f"CONNECTION_STRING={CONN}\nBUCKET_NAME=surficialgeology\n"
        "AWS_REGION=us-east-1\n"
    )
    assert status == {
        "CONNECTION_STRING": "updated",
        "BUCKET_NAME": "unchanged",
        "AWS_REGION": "added",
    }


def test_pull_writes_a_private_file(tmp_path):
    path = tmp_path / "cfg" / "rocktalk" / "env"
    status = pull_env.pull(_ssm(), path, "KourePowerUser")
    assert set(status.values()) == {"added"}
    assert pull_env.parse_env(path.read_text()) == {
        "BUCKET_NAME": "surficialgeology",
        "AWS_REGION": "us-east-1",
        "CONNECTION_STRING": CONN,
        "AWS_PROFILE": "KourePowerUser",
    }
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]
    # A second pull changes nothing and keeps a line added by hand.
    path.write_text(path.read_text() + "CRAWLER_CONTACT_EMAIL=me@example.org\n")
    assert set(pull_env.pull(_ssm(), path, "KourePowerUser").values()) == {"unchanged"}
    assert "CRAWLER_CONTACT_EMAIL=me@example.org" in path.read_text()


def test_link(tmp_path):
    target = tmp_path / "env"
    wt = tmp_path / "wt"
    wt.mkdir()
    with pytest.raises(SystemExit):  # nothing to link to yet
        pull_env.link(wt, target)
    target.write_text("A=1\n")
    assert pull_env.link(wt, target).startswith("linked")
    assert os.readlink(wt / ".env") == str(target)
    assert "already links" in pull_env.link(wt, target)

    own = tmp_path / "own"
    own.mkdir()
    (own / ".env").write_text("B=2\n")
    assert "left alone" in pull_env.link(own, target)
    assert (own / ".env").read_text() == "B=2\n"


def _git(cwd, *args, env=None):
    subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, env=env
    )


def test_hook_links_new_worktrees(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.org",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "init",
    )
    cfg = tmp_path / "cfg"
    (cfg / "rocktalk").mkdir(parents=True)
    (cfg / "rocktalk" / "env").write_text("A=1\n")
    env = {**os.environ, "XDG_CONFIG_HOME": str(cfg)}

    assert pull_env.install_hook(repo).startswith("installed")
    assert pull_env.install_hook(repo).startswith("installed")  # ours: rewritten
    _git(repo, "worktree", "add", "-q", "-b", "wt", str(tmp_path / "wt"), env=env)
    assert os.readlink(tmp_path / "wt" / ".env") == str(cfg / "rocktalk" / "env")

    # Another hook is never overwritten.
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\necho theirs\n")
    with pytest.raises(SystemExit):
        pull_env.install_hook(repo)
    assert hook.read_text() == "#!/bin/sh\necho theirs\n"


def test_fetch_takes_the_cdn_settings_and_its_key_once_terraform_has_them():
    pem = "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n"
    ssm = FakeSSM(
        {
            "/rocktalk-batch/settings": RUNNER_SETTINGS
            + "\nROCKTALK_CDN_URL=https://maps.example\nROCKTALK_CDN_KEY_PAIR_ID=K123",
            "/rocktalk-batch/connection-string": CONN,
            "/rocktalk-batch/archives-signing-key": pem,
        }
    )
    values = pull_env.fetch(ssm)
    assert values["ROCKTALK_CDN_URL"] == "https://maps.example"
    assert values["ROCKTALK_CDN_KEY_PAIR_ID"] == "K123"
    import base64

    assert base64.b64decode(values["ROCKTALK_CDN_SIGNING_KEY"]).decode() == pem.strip()
    assert ("/rocktalk-batch/archives-signing-key", True) in ssm.calls
    # Without the key pair in the settings, the key is never asked for.
    assert "ROCKTALK_CDN_SIGNING_KEY" not in pull_env.fetch(_ssm())
