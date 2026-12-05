# HEAD probes and following redirects (cluster 18)

**What we found:** `follow_redirects` exists and two resolvers re-do it; five "is a file served here" probes. **Effort:** S. **Payoff:** small in lines; one rule for "a 200 that is really an error page".

## Why

Resolvers guess file URLs and check them with a HEAD request, and follow DOIs to their landing page. Servers misbehave in a few known ways: HEAD refused with 405, an HTML error page served with 200. Each probe handles the ones its author met.

## Where it is

Paths are under `rocktalk/rocktalk/resolvers/`.

**The final URL after redirects**

| Where | HEAD ≥ 400 | Fails → |
|---|---|---|
| `handle.py:71` `follow_redirects` (the helper; used by `follow_doi`, `follow_handle`) | GET | returns the URL it was given; records hops |
| `usgs_pubs.py:751` `follow_doi` | GET | raises on a network error; returns the final URL even on a 4xx |
| `wgnhs.py:187` `_follow_doi` | GET | raises (`raise_for_status`) |

**Is a file served here**

| Where | Live means | 405 → GET | HTML is not a file | Network error |
|---|---|---|---|---|
| `isgs.py:140` `_exists` | 200 | yes | no | raises |
| `nebraska_csd.py:202` `_is_live` | 200 | no | yes | raises |
| `usgs_pubs.py:740` `exists` | 200 | no | yes | False |
| `nbmg.py:151` `_free_file_exists` | not 403/404; other errors raise | no | yes | raises |
| `mbmg.py:219` `follow` | < 400; returns the final URL | no | yes | raises |

`cgs._status` and `dogami._first_live` want the status code itself, for their messages; they are not copies.

## Design

In `http.py`:

```python
def file_exists(url: str) -> bool:
    """Whether a file (not an HTML error page) answers at ``url``: HEAD, or a
    GET when the server refuses HEAD with 405."""
```

and the two DOI followers call `handle.follow_redirects`.

No flags. A probe that needs a different rule keeps its own function.

## Decisions to make first

This is the cluster where the copies differ in behaviour, and some of it is deliberate:

- **Convert only `nebraska_csd`, `usgs_pubs.exists` and `isgs`.** They agree on "200"; the helper adds the 405 fallback to the first two and the HTML check to isgs. For isgs, confirm that chf.isgs.illinois.edu never serves a real file as `text/html`.
- **A network error.** `usgs_pubs.exists` returns False; the other two raise, and the worker records the error. Keep raising in the helper; usgs_pubs wraps the call.
- **nbmg stays.** It raises on a 5xx so that the URL is retried rather than recorded as having no file.
- **mbmg stays.** It needs the final URL and treats every status under 400 as live.
- **wgnhs raises on a dead DOI; `follow_redirects` returns the input.** wgnhs then has to check that the result is a catalog URL, which it does next (`package_id`), but the error it records changes from the HTTP status to "not a package page".
- **`usgs_pubs.follow_doi` returns the final URL even on a 4xx; `follow_redirects` returns the original.** Check what line 1001 does with a DOI that lands on a 404.

## Steps

- [x] `http.file_exists`, with tests (200 file, 200 HTML, 404, 405 then 200).
- [x] nebraska_csd, usgs_pubs.exists, isgs.
- [x] The two DOI followers, through a new `http.head_or_get` (below), so neither changes.

### What changed from the design

- **The DOI followers share the request, not `follow_redirects`.** The design had `usgs_pubs.follow_doi` and `wgnhs._follow_doi` call `handle.follow_redirects`, and listed what that would change: wgnhs would stop raising on a dead DOI, and usgs_pubs would get its own URL back where it got the final one. What the three really share is two lines, "HEAD, and a GET if that is an error". That is now `http.head_or_get(url, timeout)`, which returns the response. Each caller does what it did with it:

  | Caller | With the response |
  |---|---|
  | `handle.follow_redirects` | records the hops; the final URL, or the one it was given on an error |
  | `usgs_pubs.follow_doi` | `.url`, whatever the status |
  | `wgnhs._follow_doi` | `raise_for_status()`, then `.url` |

  So the two open decisions about the followers don't need taking.
- **`file_exists` takes a `timeout`.** nebraska_csd probes with its own, shorter than the default.
- **The decisions above, as taken:** only nebraska_csd, `usgs_pubs.exists` and isgs are converted. A network error is raised; `usgs_pubs.exists` catches it and says False, as before. nbmg and mbmg stay.

### What behaves differently now

| Resolver | Case | Before | Now |
|---|---|---|---|
| nebraska_csd, usgs_pubs | the server refuses HEAD (405) | no file | asked again with GET |
| isgs | a 200 whose type is HTML | a file | not a file |
| nebraska_csd | a 200 whose type is `application/xhtml+xml` | a file (it looked for `text/html`) | not a file |

**The isgs row is not confirmed against the site.** `isgs.guess_files` probes names ending in `.zip` and `.pdf` on chf.isgs.illinois.edu; a 200 with an HTML type there would be an error page, which is the case the rule is for. I didn't request the site to check that it never labels a real file as HTML.

### Left as they are

- `nbmg._free_file_exists`: raises on a 5xx so the URL is retried.
- `mbmg`'s `follow`: needs the final URL, on its own session.
- `cgs._status`, `dogami._first_live`: want the status code.

Eight lines shorter over the six files; the gain is the rule, written once.

## Tests

`tests/test_nebraska_csd.py`, `test_usgs_pubs.py`, `test_isgs.py` and `test_wgnhs.py` pass with the same assertions; the whole suite passes (3664 passed, 58 skipped). Changed:

- `tests/test_wgnhs.py` also installs its fake as `http._session`: a DOI is now followed by `http.head_or_get`, which uses the shared session and not `wgnhs.session`.
- `tests/test_resolvers.py`'s User-Agent table called `isgs._exists` and `nebraska_csd._is_live`; it calls `file_exists` through each module.

Added to `tests/test_resolvers.py`: `test_file_exists` (ten cases: a file, no type given, two HTML types, 404, 403, 500, and 405 followed by a file, a 404 and an HTML page), `test_file_exists_raises_a_network_error`, and `test_head_or_get_asks_again_with_get_on_any_error`.

## Done when

`grep -rn 'session().head(' rocktalk/rocktalk/resolvers` finds `http.py` and the three left on purpose (nbmg, cgs, dogami; mbmg uses its own session). `handle.py` no longer has one. ✓
