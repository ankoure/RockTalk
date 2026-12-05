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

- [ ] `raw_extension` in `direct_file.py`, with tests (URL with a query, a name, a dotted directory, no extension, a long one).
- [ ] Replace the eleven.

## Tests

Each resolver's own test file asserts the `file_type` of its candidates.

## Done when

`grep -rn 'rsplit(".", 1)\[-1\]' rocktalk/rocktalk` finds `direct_file.py` and `parsers/scgs.py`.
