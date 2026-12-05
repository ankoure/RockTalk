# The extension of a URL or file name (cluster 13)

**What we found:** eleven copies of a four-line function, beside a module 16 resolvers already import for the related one. **Effort:** S. **Payoff:** about 40 lines; one answer to "what goes in `file_type` for a file we don't know".

## Why

`direct_file._extension_for` answers "is this one of the file types we know" (it has a list, and compound ones like `.gdb.zip`). Resolvers that take whatever a catalog or API lists need the other question, "what comes after the last dot", and each wrote it.

## Where it is

Paths are under `rocktalk/rocktalk/resolvers/`.

| Where | Takes | Capped at 32 | No dot → |
|---|---|---|---|
| `mgs.py:50` `_file_type` | URL | no | None |
| `nbmg.py:106` `_file_type` | URL | no | None |
| `nebraska_csd.py:210` `_file_type` | URL | no | None |
| `ugs.py:63` `_extension_of` | URL | yes | None |
| `azlibrary.py:48` `_extension_of` | name | yes | None |
| `nps_datastore.py:54` `_extension_of` | name | yes | None |
| `sciencebase.py:23` `_extension_of` | name | yes | None |
| `mbmg.py:254` inline | name | no | None |
| `nmbgmr.py:52` inline | URL | no | `""` |
| `cgs.py:181`, the tail of `_file_type` | name | no | None |
| `dspace7.py:94`, the tail of `file_type_for` | name | yes | None |

The cap is the width of `filereference.file_type`.

## Design

One function in `direct_file.py`, beside `_extension_for`:

```python
def raw_extension(name_or_url: str | None) -> str | None:
    """What follows the last dot of a file name, or of a URL's last path
    segment: lower-cased, at most 32 characters. None without one."""
```

A URL's query and fragment are ignored; a bare name has neither. `cgs._file_type` and `dspace7.file_type_for` keep their first step (the known list) and call this for the fallback.

## Before / after

```python
def _file_type(url):
    path = urlparse(url).path.lower()
    return path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else None
```

```python
from rocktalk.resolvers.direct_file import raw_extension
```

## Decisions to make first

- **The cap is new for mgs, nbmg, nebraska_csd, mbmg and cgs.** Without it an odd file name would fail the insert, so it is a fix.
- **A name with a `?` or `#` in it** would be cut there if treated as a URL. The name-taking callers pass names from JSON APIs; check a fixture for one before converting them, or keep a `name=` path that doesn't parse.
- **`parsers/scgs._file_type` stays.** It returns only `pdf` or `zip`: a filter, not an extension.

## Steps

- [x] `raw_extension` and `url_extension` in `direct_file.py`, with tests.
- [x] Replace the eleven.

### What changed from the design

- **Two functions, not one.** The design had `raw_extension(name_or_url)` treat everything as a URL, and flagged that a bare name with a `?` or `#` in it would be cut there. So `raw_extension(name)` takes a file name (or a path) and cuts nothing, and `url_extension(url)` is `raw_extension` of the URL's path. Each caller says which it has:

  | Function | Callers |
  |---|---|
  | `url_extension` | mgs, nbmg, nebraska_csd, ugs, mbmg, nmbgmr |
  | `raw_extension` | azlibrary, nps_datastore, sciencebase, cgs (the `?q=` name of a file request), dspace7 (after its known list) |

- **The local functions are gone**, not kept as aliases: `_file_type` in mgs, nbmg and nebraska_csd, `_extension_of` in ugs, azlibrary, nps_datastore and sciencebase. No test used them by name.
- **The decisions above, as taken:** the cap at 32 is in the helper, so it is new for mgs, nbmg, nebraska_csd, mbmg, nmbgmr and cgs. `parsers/scgs._file_type` stays.

### What reads differently now

Only odd names:

| Case | Before | Now |
|---|---|---|
| An extension over 32 characters (mgs, nbmg, nebraska_csd, mbmg, nmbgmr, cgs) | whole; the insert would fail | cut at 32 |
| A name that ends in a dot, `map.` | `""` in most copies, None in ugs and dspace7 | None |
| A bare name with a `/` in it, `v1.2/readme` (azlibrary, nps_datastore, sciencebase, cgs) | `2/readme` | None |

22 lines shorter over the twelve files (42 in, 66 out).

## Tests

Each resolver's own tests assert the `file_type` of its candidates; they pass unchanged, and the whole suite passes (3638 passed, 58 skipped). Added to `tests/test_resolvers.py`: `test_raw_extension` (nine cases: upper case, a compound name, a `?` in a name, a dotted directory, none, a trailing dot, empty, None, a long one) and `test_url_extension_reads_the_path_only` (five: a query and fragment, a dotted directory, a file named only in the query, no path, None).

## Done when

`grep -rn 'rsplit(".", 1)\[-1\]' rocktalk/rocktalk` finds `direct_file.py` and `parsers/scgs.py`. ✓
