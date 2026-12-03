# Resolvers: use the shared HTTP session (cluster 1)

**What we found:** the helper exists and #113 adopted it halfway. **Effort:** M. **Payoff:** every resolver request identifies itself.

## Why

`rocktalk/rocktalk/resolvers/http.py` promises that every resolver request carries the crawler's User-Agent (`settings.USER_AGENT`), so site operators can tell who is fetching.

#113 moved nine resolvers onto `http.session()`: cgs, colorado_gs, dggs, fgs, igs, mgs, ugs, dspace7 and azlibrary. That leaves:

- **14 modules calling `requests` directly.** Thirteen resolvers and `rocktalk/rocktalk/arcgis_export.py` call `requests.get`/`requests.head` and send `python-requests/x.y`.
- **Five building their own session or headers.** One of these, mbmg, sends no User-Agent at all.
- **A timeout redeclared 23 times.** `_TIMEOUT = (10, 60)` appears in 23 resolver modules, each identical to `http.TIMEOUT`.

## Where it is

**The helper:** `http.session()` (`http.py:22`) and `http.TIMEOUT` (`http.py:17`).

**Bare `requests` calls, which send python-requests' User-Agent:**

| Module (`rocktalk/rocktalk/…`) | Lines | Function |
|---|---|---|
| `resolvers/ogs.py` | 154 | `_fetch_entries` |
| `resolvers/kgs.py` | 86 | `_get` |
| `resolvers/usgs_pubs.py` | 705, 719, 732, 743, 752, 754 | `UsgsPubsResolver.fetch_record`, `fetch_html`, `fetch_text`, `exists`, `follow_doi` |
| `resolvers/dogami.py` | 171, 173 | `DogamiResolver._first_live` |
| `resolvers/isgs.py` | 142, 144, 181 | `_exists`, `IsgsResolver.resolve` |
| `resolvers/sdgs.py` | 141 | `SdgsResolver._listing` |
| `resolvers/nps_datastore.py` | 99 | `NpsDataStoreResolver._get_json` |
| `resolvers/scgs.py` | 206 | `SCGSPublicationsCatalogResolver.fetch_entries` |
| `resolvers/nmbgmr.py` | 106 | `NmbgmrResolver.resolve` |
| `resolvers/nebraska_csd.py` | 174, 204 | `fetch_catalog`, `_is_live` |
| `resolvers/arcgis_item.py` | 136 | `_get` |
| `resolvers/sciencebase.py` | 45 | `ScienceBaseResolver.resolve` |
| `arcgis_export.py` | 87 | `_get_json` |

**Own session or hand-set headers:**

| Module | Where | What it does |
|---|---|---|
| `resolvers/mbmg.py` | `make_session` (170) | Retries MBMG's intermittent timeouts; **no User-Agent** |
| `resolvers/nbmg.py` | `_HEADERS` (53); `_get_store_page`, `_free_file_exists` | Sets the right User-Agent by hand on bare `requests` calls |
| `resolvers/vermont.py` | `VermontResolver.resolve` (389) | Sets the User-Agent by hand, although the module already imports `session` |
| `resolvers/mdeq.py` | `_session` (58) | A fresh session with the User-Agent on each call |
| `resolvers/va_energy_store.py` | `_new_session` (144) | A fresh session with the User-Agent for each product, on purpose: the ASP.NET cookie selects the file |
| `resolvers/box.py` | `_HEADERS` (41) | A different, browser-like User-Agent: `Mozilla/5.0 (compatible; rocktalk-resolver)` |

## What's the same, what varies

```
same:   GET/HEAD with a timeout, allow_redirects, raise_for_status or a status check
varies: session  – shared | fresh per call or item | none
        UA       – crawler | none | browser-like (box)
        retries  – mbmg only
        stream=  – usgs_pubs, dogami, isgs, kgs
        timeout  – (10, 60) almost everywhere; (10, 30) in handle, nebraska_csd and sniff
```

## Design

Don't add a new abstraction; finish #113. Add one function to `http.py` for modules that need a session of their own, so they still get the User-Agent. Rebuild `session()` on top of it.

```python
def new_session(*, retries: Retry | None = None) -> requests.Session:
    """A fresh session with the crawler User-Agent: for per-item cookies
    (va_energy_store) or retries (mbmg). Everything else uses session()."""
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    if retries is not None:
        adapter = HTTPAdapter(max_retries=retries)
        s.mount("http://", adapter)
        s.mount("https://", adapter)
    return s


def session() -> requests.Session:
    global _session
    if _session is None:
        _session = new_session()
    return _session
```

The mechanism is parameters: only data varies between the copies, not behaviour.

## Before / after

`resolvers/sciencebase.py:45`:

```python
r = requests.get(_API.format(id=item_id), timeout=_TIMEOUT)
```

```python
r = session().get(_API.format(id=item_id), timeout=TIMEOUT)
```

`resolvers/mbmg.py` `make_session`:

```python
retry = Retry(total=4, connect=4, read=1, status=2, backoff_factor=1.5, ...)
s = requests.Session()
adapter = HTTPAdapter(max_retries=retry)
s.mount("http://", adapter)
s.mount("https://", adapter)
return s
```

```python
return new_session(retries=Retry(total=4, connect=4, read=1, status=2, backoff_factor=1.5, ...))
```

## Decisions to make first

- **box.py's browser-like User-Agent.** It may be deliberate if Box refuses bot User-Agents. Try the crawler's User-Agent against a fixture link before switching. If Box refuses it, keep `_HEADERS` and add a comment saying why.
- **Shared cookies.** `session()` shares one cookie jar across resolvers. That's harmless for the HEAD-then-GET flows (usgs_pubs, isgs, dogami, nebraska_csd). va_energy_store must stay on `new_session()` (see its comment), and mdeq can use `new_session()` to keep its fresh-per-call behaviour.
- **nebraska_csd's timeouts.** `fetch_catalog` uses `(10, 60)` inline, while the module's `_TIMEOUT` is `(10, 30)`. Pick one on purpose.
- **Which `_TIMEOUT`s to keep.** Replace a module's `_TIMEOUT` with `http.TIMEOUT` only where the values are equal. Keep handle, nebraska_csd and sniff's `(10, 30)` as local constants.

## Steps

- [x] Add `new_session()` to `http.py`, and rebuild `session()` on it.
- [x] Bare calls → `session().get/head`, module by module, in the order of the "Bare calls" table: ogs, kgs, usgs_pubs, dogami, isgs, sdgs, nps_datastore, scgs, nmbgmr, nebraska_csd, arcgis_item, sciencebase and `arcgis_export.py`.
- [x] vermont: `VermontResolver.resolve` → `session().get(...)`, and drop the hand-set header.
- [x] nbmg: `_get_store_page` and `_free_file_exists` → `session()`, and drop `_HEADERS`. Keep `_CRAWL_DELAY`.
- [x] mbmg: `make_session` → `new_session(retries=...)`.
- [x] mdeq: `_session` → `new_session()`. va_energy_store: `_new_session` → `new_session()`, keeping its comment.
- [x] box: kept as is. Its browser-like User-Agent is deliberate, so it keeps its own `_TIMEOUT` too.
- [x] Remove the `import requests` lines that are no longer needed, and replace equal `_TIMEOUT`s with `http.TIMEOUT`.
- [x] indiana_dnr (missed by the report): `fetch_catalog` fell back to `requests.get` when no session was passed, and no caller passed one. The greps above didn't catch it because the call was written `requests.get` with no `(`. It now uses `session()`, and the unused `session=` parameter is gone.

## Tests

The existing harness is `SESSION_CALLS` in `tests/test_resolvers.py:511`. It mounts a recording adapter on `http.session()` and asserts the User-Agent. **Add one entry per migrated resolver.** That locks the fix in.

These test files monkeypatch `module.requests.get/head` and will need to patch `http.session` instead, or mount an adapter as `SESSION_CALLS` does:

`test_isgs.py`, `test_dogami.py`, `test_sdgs.py`, `test_kgs.py`, `test_nbmg.py`, `test_usgs_pubs.py`, `test_arcgis_item.py`, `test_arcgis_export.py`, `test_vermont.py`, `test_lgs_index.py`, `test_nebraska_csd.py`, `test_nps_datastore.py`.

A shared fixture in `tests/conftest.py` would save each file from repeating the set-up. It would reset `http._session`, mount a fake adapter, and return the recorded requests.

## Done when

- `grep -rn 'requests\.\(get\|head\|post\)(' rocktalk/rocktalk` finds nothing outside `http.py`, except box.py if it keeps its own User-Agent.
- `grep -rn 'requests.Session()' rocktalk/rocktalk/resolvers` finds only `http.py`.
- `SESSION_CALLS` covers every resolver that makes a request.
