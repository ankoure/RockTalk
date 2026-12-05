"""provenance: the commit a run was made from."""

import json
import subprocess

import pytest

import provenance


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A repository with one commit: rocktalk/a.py and docs/b.md."""
    repo = tmp_path / "src"
    (repo / "rocktalk").mkdir(parents=True)
    (repo / "docs").mkdir()
    (repo / "rocktalk" / "a.py").write_text("a = 1\n")
    (repo / "docs" / "b.md").write_text("b\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "one")
    monkeypatch.setattr(provenance, "REPO", repo)
    return repo


def test_in_a_checkout_the_commit_is_head(checkout):
    head = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert provenance.git_commit() == head and len(head) == 40
    # A job.json is not looked at where there is a checkout.
    (checkout.parent / "job.json").write_text(json.dumps({"git_head": "f" * 40}))
    assert provenance.git_commit() == head


def test_dirty_counts_the_paths_and_the_untracked_files_asked_for(checkout):
    assert provenance.git_dirty() is False
    (checkout / "docs" / "new.md").write_text("n\n")  # not tracked
    assert provenance.git_dirty() is True
    assert provenance.git_dirty(untracked=False) is False
    assert provenance.git_dirty("rocktalk") is False
    (checkout / "rocktalk" / "a.py").write_text("a = 2\n")
    assert provenance.git_dirty("rocktalk") is True
    assert provenance.git_dirty(untracked=False) is True


def test_on_the_batch_runner_the_commit_is_the_jobs(tmp_path, monkeypatch):
    # batch_run.py unpacks the files to <job>/src, without .git, beside job.json.
    src = tmp_path / "src"
    src.mkdir()
    monkeypatch.setattr(provenance, "REPO", src)
    assert provenance.git_commit() is None
    (tmp_path / "job.json").write_text(json.dumps({"git_head": "a" * 40}))
    assert provenance.git_commit() == "a" * 40
    assert provenance.git_dirty() is None
    (tmp_path / "job.json").write_text("not json")
    assert provenance.git_commit() is None


def test_each_caller_keeps_its_shape_without_git(tmp_path, monkeypatch):
    from nlp import build_dataset, ls_model

    src = tmp_path / "src"
    src.mkdir()
    monkeypatch.setattr(provenance, "REPO", src)
    assert build_dataset._git() == {"commit": None, "dirty": None}
    assert ls_model._git_sha() == ("0000000", True)
    (tmp_path / "job.json").write_text(json.dumps({"git_head": "b" * 40}))
    assert build_dataset._git() == {"commit": "b" * 40, "dirty": None}
    assert ls_model._git_sha() == ("b" * 40, True)
