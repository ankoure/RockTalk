# The commit a run was made from (cluster 17)

**What we found:** four copies; one knows about the batch runner. **Effort:** S. **Payoff:** every provenance record names a commit, on a laptop or on the batch runner.

## Why

Several commands stamp what they write with the commit of the code that wrote it. `ops/batch_run.py` ships the files to the runner without `.git`, and records the commit in the job's `job.json`. Only one of the four readers looks there.

## Where it is

Paths are under `rocktalk/`.

| Where | Returns | Dirty? | `job.json` fallback | No git → |
|---|---|---|---|---|
| `publish/publish_release.py:784` `git_commit` | sha | no | **yes** | None |
| `nlp/extract.py:152` `git_commit` | sha | no | no | None |
| `nlp/build_dataset.py:1578` `_git` | `{"commit", "dirty"}` | `status --porcelain -- rocktalk` | no | both None |
| `nlp/ls_model.py:70` `_git_sha` | `(sha, dirty)` | `status --porcelain --untracked-files=no` | no | `("0000000", True)` |

## Design

A top-level module beside `connect.py` (say `rocktalk/provenance.py`):

```python
def git_commit() -> str | None:
    """HEAD of this checkout; on the batch runner, the commit in job.json."""

def git_dirty(*paths: str, untracked: bool = True) -> bool | None:
    """Whether the tree has changes (under ``paths``, if given). None without git."""
```

Each caller keeps the shape it stores: `build_dataset` its dict, `ls_model` its tuple and its `"0000000"`.

## Decisions to make first

- **Does `nlp/extract.py` run on the batch runner?** If it does, its records carry `git: None` today, and this fixes them. I didn't check the job definitions.
- **`dirty` on the batch runner** is unknown (None): there is no tree to compare. `ls_model` treats no-git as dirty; keep that in its caller.
- **The two `status` commands differ** (a path filter in one, tracked files only in the other). Keep both as arguments; don't pick one.

## Steps

- [ ] `rocktalk/provenance.py` with tests (a repo, no repo, a `job.json`).
- [ ] The four callers.

## Tests

`tests/test_releases.py`, `tests/test_nlp_extract.py`, `tests/test_nlp_dataset.py`, `tests/test_nlp_model.py` monkeypatch or assert on the commit; check what name each patches.

## Done when

`grep -rn '"rev-parse", "HEAD"' rocktalk` finds only `provenance.py`.
