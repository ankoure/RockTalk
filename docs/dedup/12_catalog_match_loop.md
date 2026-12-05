# Catalog resolvers' match loop (cluster 12)

**What we found:** nine copies of one loop, and three of a lazy catalog fetch. **Effort:** S–M. **Payoff:** about 120 lines; "every seed gets a match row, every file is emitted once" is written once.

## Why

`resolvers/catalog.py` says what a catalog resolver must do: match each linking seed to at most one entry, record a `CatalogMatch` for every seed (matched or not), and emit files only for matched entries. Each resolver then writes the loop that does it.

## Where it is

Paths are under `rocktalk/rocktalk/resolvers/`.

| Resolver | The loop | Repeats dropped by | A matched seed's files |
|---|---|---|---|
| `mgs.py:126` `match_entries` | | entry key | `candidates_for(key, …)` |
| `scgs.py:211` `match_entries` | | entry key | `candidates_for(entry.key, entry.files, …)` |
| `ogs.py:183` `match_entries` | | entry key | `candidates_for` over `select_files(entry)` |
| `cgs.py:289` `match_entries` | | entry key | `candidates_for_entry(entry)` |
| `mn_dnr_cga.py:188` `resolve_catalog` | | entry key | `self.candidates(entry)`, **which fetches a page** |
| `gsa_alabama.py:148` `resolve_catalog` | | URL | `entry.candidates()` |
| `indiana_dnr.py:251` `resolve_catalog` | | URL | `m.entry.candidates(m.kind)` |
| `vermont.py:328` `resolve_catalog` | | URL | built inline |
| `beg_store.py:140` `resolve_catalog` | | URL | `candidates_from_product(…)` |

The lazy fetch (`__init__(self, fetch=…)`, `self._catalog = None`, `catalog()`): `gsa_alabama.py:135`, `indiana_dnr.py:239`, `mn_dnr_cga.py:158`, the same nine lines each.

`colorado_gs.py:289` is not a copy: it matches every seed against one publication.

## What's the same, what varies

```
same:   for each seed → a CatalogMatch (unmatched with a reason, or matched with key and method)
        → the entry's files, once → CatalogResult(matches, candidates)
varies: how one seed is matched and why not (each site's rules)
        how an entry's files become candidates
        whether a matched seed also carries a reason (cgs, gsa_alabama, indiana_dnr)
        dropping repeats by key or by URL
```

## Design

A higher-order function in `catalog.py`, next to `candidates_for`:

```python
def match_seeds(seeds, match_one) -> CatalogResult:
    """``match_one(seed)`` gives (CatalogMatch, files): ``files`` is None for an
    unmatched seed, else a callable giving the entry's FileCandidates. It is
    called once per catalog_key, and a URL is emitted once."""
```

`files` is a callable so that mn_dnr_cga's page fetch still happens once per entry, not once per seed.

For the lazy fetch, a small base class in `catalog.py`; the resolvers already subclass `CatalogResolver`:

```python
class FetchedCatalogResolver(CatalogResolver):
    def __init__(self, fetch): self._fetch, self._catalog = fetch, None
    def catalog(self): ...
```

## Before / after

`scgs.py` `match_entries`:

```python
matches, candidates, emitted = [], [], set()
for seed in seeds:
    entry, method, reason = match_seed(seed, entries)
    if entry is None:
        matches.append(CatalogMatch(seed.seed_page_id, None, reason=reason))
        continue
    if not entry.files:
        matches.append(CatalogMatch(seed.seed_page_id, None, reason=_no_file_reason(entry, entries)))
        continue
    matches.append(CatalogMatch(seed.seed_page_id, entry.key, method=method))
    if entry.key not in emitted:
        emitted.add(entry.key)
        candidates += candidates_for(entry.key, entry.files, self.name)
return CatalogResult(matches=matches, candidates=candidates)
```

```python
def one(seed):
    entry, method, reason = match_seed(seed, entries)
    if entry is None:
        return CatalogMatch(seed.seed_page_id, None, reason=reason), None
    if not entry.files:
        return CatalogMatch(seed.seed_page_id, None, reason=_no_file_reason(entry, entries)), None
    return (CatalogMatch(seed.seed_page_id, entry.key, method=method),
            lambda: candidates_for(entry.key, entry.files, self.name))

return match_seeds(seeds, one)
```

## Decisions to make first

- **Key or URL.** The helper does both: files are asked for once per key, and a URL already emitted is skipped. For the four "by key" resolvers the URL check is new. It can only matter if two entries list the same file, and then the database already keeps one row: `filereference` is unique on `url`, and `resolve_links.py:490` keeps the first `catalog_key`. So the stored result is the same.
- **Once per key for the "by URL" resolvers.** This assumes a key always gives the same files. Check `indiana_dnr` (`entry.catalog_key(kind)` and `entry.candidates(kind)` take the same `kind`) and `vermont` (`files_for_record` returns key and files together) before converting them.
- **beg_store fetches inside its loop** and turns a 404 into an unmatched seed. That stays in its `match_one`.

## Steps

- [x] `match_seeds` and `FetchedCatalogResolver` in `catalog.py`, with tests.
- [x] mgs, scgs, ogs, cgs.
- [x] gsa_alabama, indiana_dnr, mn_dnr_cga (also the base class).
- [x] vermont, beg_store.

### What changed from the design

- **`match_one` returns the files, not a callable that gives them.** The design had `files` as a callable, asked once per `catalog_key`, so that mn_dnr_cga's page fetch ran once per entry. That rests on "a key always gives the same files", and vermont breaks it: `files_for_record` adds an index zip chosen from the *seed's* title, so two records matched to one Open File Report can give different lists, and today both are emitted. So the helper only drops repeated URLs, which holds for every resolver, and mn_dnr_cga, the one resolver whose files cost a fetch, keeps a dict of the entries it has fetched (three lines in its `resolve_catalog`).
- **Files given with an unmatched row are not emitted.** The helper checks it, so rule 3 in `catalog.py`'s docstring holds whatever a `match_one` returns.
- **The decisions above, as taken:**
  - Repeats are dropped by URL in all nine. For mgs, scgs, ogs, cgs and mn_dnr_cga, which dropped them by key, this is new in two cases: an entry that lists one URL twice now gives it once, and a URL two entries list is emitted for the first only. `filereference` is unique on `url` and `insert_file_reference` keeps the first `catalog_key`, so what is stored is the same.
  - beg_store still fetches a product page per seed, inside its `match_one`, and a 404 or 410 is still an unmatched seed.
- **vermont builds its candidates with `candidates_for`**, as mgs, scgs and ogs do, in place of an inline `FileCandidate`.
- **No lines saved.** The estimate was about 120; the nine resolvers and `catalog.py` together are the same length as before (174 lines in, 176 out). Each resolver keeps its own match rules and reasons, which were most of each loop, and the helper, its docstring and the longer imports take back what the loops gave up. What is gained is that the rule is written once: a row for every seed, files only for a matched one, each file once.

### Left as they are

- `vermont.py` fetches two pages lazily (`entries()`, `zips()`); `FetchedCatalogResolver` holds one.
- `colorado_gs.py`, as above.

## Tests

The resolver tests pass unchanged, including the order of candidates, and the whole suite passes (3624 passed, 58 skipped). Added to `tests/test_resolvers.py`:

- `test_match_seeds_gives_every_seed_a_row_and_each_file_once`: four seeds over two entries that share a file, one seed unmatched (and returning files that must not be emitted).
- `test_fetched_catalog_resolver_fetches_once`.

## Done when

- `grep -rn 'matches, candidates' rocktalk/rocktalk/resolvers` finds only `catalog.py` and `colorado_gs.py`. ✓
- `grep -rn 'self._catalog = None' rocktalk/rocktalk/resolvers` finds only `catalog.py`. ✓
