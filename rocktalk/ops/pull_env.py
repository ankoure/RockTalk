"""Write the workstation .env from Parameter Store, once for every checkout.

The pipeline's CONNECTION_STRING lives in AWS as the SecureString
/rocktalk-batch/connection-string, which the batch runner reads too
(docs/deploy.md, "Batch runner"). ``pull`` writes it, with BUCKET_NAME,
AWS_REGION and TILES_DISTRIBUTION_ID (the CloudFront distribution that
``build_tiles.py --upload`` invalidates) from /rocktalk-batch/settings, to one
file outside the checkouts,
~/.config/rocktalk/env (mode 600), and makes this checkout's .env a symlink to
it. Every worktree then reads the same file, and a rotated password is one
``pull`` away.

    uv run python rocktalk/ops/pull_env.py --profile KourePowerUser  # fetch, write, link
    uv run python rocktalk/ops/pull_env.py link   # link this checkout only; no AWS call
    uv run python rocktalk/ops/pull_env.py hook   # new worktrees link themselves

- Once Terraform has made them (terraform/archives_cdn.tf), the settings
  that read raw downloads through CloudFront come too (rocktalk/cdn.py):
  ROCKTALK_CDN_URL and ROCKTALK_CDN_KEY_PAIR_ID from the settings, and
  ROCKTALK_CDN_SIGNING_KEY, the base64 of the SecureString
  /rocktalk-batch/archives-signing-key.
- Lines of the shared file that ``pull`` doesn't manage (CRAWLER_CONTACT_EMAIL,
  ...) are kept, so add local settings there.
- The runner's own settings (ROCKTALK_IN_AWS, ROCKTALK_S3_CACHE, TMPDIR) never
  come along: ROCKTALK_IN_AWS would lift the S3 egress cap on a workstation.
- A checkout with its own .env file keeps it; only a missing .env is linked.
- The S3 cache needs nothing: ROCKTALK_S3_CACHE defaults to
  ~/.cache/rocktalk-s3, one cache and one egress ledger for all checkouts.
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import subprocess
import sys
from pathlib import Path

PARAM_PREFIX = "/rocktalk-batch"  # terraform/batch_runner.tf
FROM_SETTINGS = (
    "BUCKET_NAME",
    "AWS_REGION",
    "TILES_DISTRIBUTION_ID",
    "ROCKTALK_CDN_URL",
    "ROCKTALK_CDN_KEY_PAIR_ID",
)
HOOK_MARKER = "# rocktalk/ops/pull_env.py hook"
HOOK_SCRIPT = f"""#!/bin/sh
{HOOK_MARKER}: a worktree without a .env gets a symlink to the shared
# file rocktalk/ops/pull_env.py writes. Never fails the checkout.
shared="${{XDG_CONFIG_HOME:-$HOME/.config}}/rocktalk/env"
[ -e .env ] || [ -L .env ] || [ ! -f "$shared" ] || ln -s "$shared" .env
exit 0
"""
_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def shared_env_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "rocktalk" / "env"


def parse_env(text: str) -> dict[str, str]:
    """KEY=value lines, first occurrence wins; values as written, unquoted."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = _LINE_RE.match(line)
        if m and m.group(1) not in out:
            out[m.group(1)] = line[m.end() :].strip().strip("'\"")
    return out


def fetch(ssm, prefix: str = PARAM_PREFIX) -> dict[str, str]:
    """CONNECTION_STRING, the FROM_SETTINGS keys and, with a CDN key pair in
    the settings, its signing key, from Parameter Store."""

    def get(name, decrypt):
        return ssm.get_parameter(Name=f"{prefix}/{name}", WithDecryption=decrypt)[
            "Parameter"
        ]["Value"]

    settings = parse_env(get("settings", False))
    values = {k: settings[k] for k in FROM_SETTINGS if settings.get(k)}
    values["CONNECTION_STRING"] = get("connection-string", True).strip()
    if values.get("ROCKTALK_CDN_KEY_PAIR_ID"):
        # A PEM spans lines; .env takes one.
        pem = get("archives-signing-key", True).strip()
        values["ROCKTALK_CDN_SIGNING_KEY"] = base64.b64encode(pem.encode()).decode()
    for k, v in values.items():
        if not v or "\n" in v:
            raise SystemExit(f"{prefix}: {k} is empty or spans lines; not written")
    return values


def merge(existing: str, values: dict[str, str]) -> tuple[str, dict[str, str]]:
    """``existing`` with each key of ``values`` set: replaced where it is,
    appended if missing, later duplicates dropped. Returns the new text and,
    per key, "added", "updated" or "unchanged"."""
    old = parse_env(existing)
    status = {
        k: "added" if k not in old else "unchanged" if old[k] == v else "updated"
        for k, v in values.items()
    }
    lines, seen = [], set()
    for line in existing.splitlines():
        m = _LINE_RE.match(line)
        key = m.group(1) if m else None
        if key in values:
            if key not in seen:
                lines.append(f"{key}={values[key]}")
                seen.add(key)
            continue
        lines.append(line)
    if not existing:
        lines.append(
            "# Written by rocktalk/ops/pull_env.py from Parameter Store. "
            "Lines it doesn't manage are kept."
        )
    lines += [f"{k}={v}" for k, v in values.items() if k not in seen]
    return "\n".join(lines) + "\n", status


def write_private(path: Path, text: str) -> None:
    """Replace ``path`` atomically with a file only the owner can read."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def link(checkout: Path, target: Path) -> str:
    """Point ``checkout``/.env at ``target`` unless .env is already there."""
    env = checkout / ".env"
    if env.is_symlink():
        if env.resolve() == target.resolve():
            return f"{env} already links to {target}"
        return f"{env} links to {os.readlink(env)}, not {target}; left alone"
    if env.exists():
        return f"{env} is this checkout's own file; left alone"
    if not target.is_file():
        raise SystemExit(f"{target} doesn't exist yet: run `pull` first")
    env.symlink_to(target)
    return f"linked {env} -> {target}"


def install_hook(checkout: Path) -> str:
    """Install HOOK_SCRIPT as the repository's post-checkout hook, which
    `git worktree add` runs in each new worktree."""
    hooks = Path(
        subprocess.run(
            [
                "git",
                "-C",
                str(checkout),
                "rev-parse",
                "--path-format=absolute",
                "--git-path",
                "hooks",
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    hook = hooks / "post-checkout"
    if hook.exists() and HOOK_MARKER not in hook.read_text(errors="replace"):
        raise SystemExit(
            f"{hook} exists and isn't ours. Add these lines to it instead:\n"
            + "\n".join(HOOK_SCRIPT.splitlines()[3:5])
        )
    hooks.mkdir(parents=True, exist_ok=True)
    hook.write_text(HOOK_SCRIPT)
    hook.chmod(0o755)
    return f"installed {hook}"


def pull(
    ssm, path: Path, profile: str | None, prefix: str = PARAM_PREFIX
) -> dict[str, str]:
    values = fetch(ssm, prefix)
    if profile:
        values["AWS_PROFILE"] = profile  # the scripts' S3 reads use it too
    existing = path.read_text() if path.exists() else ""
    text, status = merge(existing, values)
    write_private(path, text)
    return status


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "cmd",
        nargs="?",
        default="pull",
        choices=("pull", "link", "hook"),
        help="pull (default): fetch, write the shared file, link this "
        "checkout; link: link only; hook: install the worktree hook",
    )
    ap.add_argument(
        "--profile",
        help="AWS profile that reads Parameter Store (default: "
        "$AWS_PROFILE, else the shared file's AWS_PROFILE)",
    )
    ap.add_argument(
        "--region", help="default: $AWS_REGION, the shared file's, or us-east-1"
    )
    ap.add_argument("--prefix", default=PARAM_PREFIX, help=f"default {PARAM_PREFIX}")
    args = ap.parse_args(argv)

    path = shared_env_path()
    checkout = Path(__file__).resolve().parents[2]
    if args.cmd == "hook":
        print(install_hook(checkout))
        return
    if args.cmd == "pull":
        import boto3

        current = parse_env(path.read_text()) if path.exists() else {}
        profile = (
            args.profile or os.environ.get("AWS_PROFILE") or current.get("AWS_PROFILE")
        )
        region = (
            args.region
            or os.environ.get("AWS_REGION")
            or current.get("AWS_REGION")
            or "us-east-1"
        )
        ssm = boto3.Session(profile_name=profile, region_name=region).client("ssm")
        status = pull(ssm, path, profile, args.prefix)
        print(f"wrote {path}: " + ", ".join(f"{k} {s}" for k, s in status.items()))
    print(link(checkout, path))


if __name__ == "__main__":
    sys.exit(main())
