"""The commit of the code that is running, for the records it writes.

A release, an extraction run, a dataset build and a trained model each say
which commit made them. On a laptop that is HEAD of the checkout. The batch
runner (``ops/batch_run.py``) gets the files without ``.git``; the commit it
was submitted from is in the job's ``job.json``, beside the source folder.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _git(*args: str) -> str | None:
    """A git command's output in this checkout; None if it can't run here."""
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO), *args], capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout.strip()


def git_commit() -> str | None:
    """HEAD of this checkout or, on the batch runner, the commit batch_run.py
    recorded in the job's job.json. None if neither is there."""
    head = _git("rev-parse", "HEAD")
    if head:
        return head
    try:
        return (
            json.loads((REPO.parent / "job.json").read_text()).get("git_head") or None
        )
    except (OSError, ValueError, AttributeError):
        return None


def git_dirty(*paths: str, untracked: bool = True) -> bool | None:
    """Whether the checkout has changes that aren't committed: under
    ``paths`` (relative to the repository) if given, and counting files git
    doesn't track unless ``untracked`` is False. None where there is no
    checkout to ask, as on the batch runner."""
    args = ["status", "--porcelain"]
    if not untracked:
        args.append("--untracked-files=no")
    out = _git(*args, "--", *paths)
    return None if out is None else bool(out)
