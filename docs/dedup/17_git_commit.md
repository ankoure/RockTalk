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

- [x] `rocktalk/provenance.py` with tests (a repo, no repo, a `job.json`).
- [x] The four callers.

### What changed from the design

Nothing. `git_commit()` and `git_dirty(*paths, untracked=True)` are as designed; each caller keeps the shape it stores.

**The decisions, as taken:**

- **Does `nlp/extract.py` run on the batch runner?** Nothing in `docs/` or `deploy/batch/` submits an NLP command there, so I can't say it has. If it does, its `model_run.git_commit` and its `rules-v1-<sha>` version now carry the job's commit, where they had None and `rules-v1-unknown`.
- **`dirty` on the batch runner is None.** `job.json` does record a `dirty` flag (tracked files, the whole tree), which is what `ls_model` asks for; `git_dirty` doesn't read it, because its other caller asks a different question (changes under `rocktalk/`, untracked files included). `ls_model` still counts unknown as changed.
- **Both `status` commands are kept**, as arguments.

### What behaves differently now

| Where | Case | Before | Now |
|---|---|---|---|
| `nlp/extract.py`, `nlp/build_dataset.py`, `nlp/ls_model.py` | on the batch runner | no commit (`None`, `None`, `"0000000"`) | the commit in `job.json` |
| `nlp/ls_model.py` | `git status` fails after `rev-parse` worked | counted as clean | counted as changed |
| `nlp/ls_model.py`, `nlp/build_dataset.py` | which folder git runs in | the module's folder, or the repository root | the repository root (the same checkout) |

On a laptop all four return what they did.

## Tests

No existing test patched or asserted on these functions. The whole suite passes (3652 passed, 58 skipped). Added `tests/test_provenance.py`:

- in a checkout the commit is HEAD, and a `job.json` beside it is not read;
- `git_dirty` with and without paths, and with and without untracked files;
- with no checkout, the commit is `job.json`'s `git_head`, `git_dirty` is None, and an unreadable `job.json` gives None;
- `build_dataset._git` and `ls_model._git_sha` keep their shapes with no git, and take the job's commit.

## Done when

`grep -rn '"rev-parse", "HEAD"' rocktalk` finds `provenance.py`, and `ops/batch_run.py`, which asks about the checkout it is submitting (a path it is given), not the code that is running. ✓
