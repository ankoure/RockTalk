# Link scripts: page and link upserts, and the fact-page URL (cluster 4)

**What we found:** the helper exists and is used by 2 of the 5 link scripts. **Effort:** S. **Payoff:** about 60 lines; the fact-page URL defined once.

## Why

The stage-3 link scripts all do the same write: upsert a `page` row for the target URL, then add a `link` from the record's seed (fact) page to it.

`rocktalk/rocktalk/pipelines.py` already has `_upsert_page` and `_upsert_link`. The spider pipeline uses them, and so do `links/add_curated_links.py` and `links/link_nebraska_csd.py`. The three `match_*` scripts each carry their own copy of the same two SQL statements, identical across all three.

The NGMDB fact-page URL also has a constant, `usgs_spider.NGMDB_FACTPAGE_URL`, that four other places spell out again. One of those copies is never used.

## Where it is

Paths are under `rocktalk/`.

**The existing helpers:**

- `rocktalk/pipelines.py:94` `_upsert_page(conn, *, url, title, crawl_run_id, is_seed)`
- `rocktalk/pipelines.py:132` `_upsert_link(conn, *, source_page_id, destination_page_id, anchor_text)`

Used by `links/add_curated_links.py:90–102` and `links/link_nebraska_csd.py:127–135`.

**Private copies** of `UPSERT_PAGE_SQL` and `INSERT_LINK_SQL`, and where `main()` uses them:

| Script | SQL | Used in `main()` |
|---|---|---|
| `links/match_fgs_catalog.py` | 61–74 | 117–130 |
| `links/match_mdeq_catalog.py` | 64–77 | 132–148 |
| `links/match_usgs_pubs.py` | 65–78 | 122–134 |

**The fact-page URL** `https://ngmdb.usgs.gov/Prodesc/proddesc_{ngmdb_id}.htm`:

- The constant: `rocktalk/spiders/usgs_spider.py:8` `NGMDB_FACTPAGE_URL`
- `links/add_curated_links.py:45` `SEED_URL`
- `links/link_nebraska_csd.py:62` `SEED_URL`, **defined and never used**
- `ingest/ingest_features.py:2003`, in an f-string
- `ingest/download_worker.py:199`, in an f-string

## What's the same, what varies

```
same:   INSERT INTO page (id, url, title, is_seed) … ON CONFLICT (url) DO UPDATE … RETURNING id
        INSERT INTO link (…) ON CONFLICT (source_page_id, destination_page_id) DO NOTHING
        uuid4 ids
varies: title on conflict
          pipelines._upsert_page:  COALESCE(EXCLUDED.title, page.title)    -- the new title wins
          match_* scripts:         COALESCE(page.title, EXCLUDED.title)    -- the existing title wins
        anchor text
          _upsert_link truncates to 512 characters and stores "" as NULL
          match_fgs truncates; match_mdeq and match_usgs don't
        crawl_run_id
          _upsert_page writes it; match_* leave it NULL (the same as passing None)
```

## Design

Make the helpers public and add a keyword for the one real difference. They stay in `rocktalk/rocktalk/pipelines.py`, which `links/` already imports from. The mechanism is a parameter. One boolean is acceptable here because it picks a SQL fragment, not a branch in the code.

```python
def upsert_page(conn, *, url, title=None, crawl_run_id=None, is_seed=False,
                keep_title: bool = False) -> str:
    """Insert or update a page by URL; its id. On conflict a new title replaces
    the stored one, unless keep_title (then a stored title is kept)."""
    merge = "COALESCE(page.title, EXCLUDED.title)" if keep_title else "COALESCE(EXCLUDED.title, page.title)"
    ...

def upsert_link(conn, *, source_page_id, destination_page_id, anchor_text) -> None: ...

_upsert_page, _upsert_link = upsert_page, upsert_link   # the spider pipeline's names
```

**Fact-page URL:** move `NGMDB_FACTPAGE_URL` to `rocktalk/rocktalk/settings.py`, next to `USER_AGENT`, so `ingest/` doesn't import from `spiders/`. `usgs_spider.py` then imports it from there.

## Before / after

`links/match_usgs_pubs.py:122–134`:

```python
page_id = conn.execute(
    UPSERT_PAGE_SQL,
    {"id": str(uuid.uuid4()), "url": url, "title": detail[:512]},
).scalar_one()
conn.execute(
    INSERT_LINK_SQL,
    {
        "id": str(uuid.uuid4()),
        "src": r.seed_page_id,
        "dst": page_id,
        "anchor": f"{ANCHOR_PREFIX}{index_id}",
    },
)
```

```python
page_id = upsert_page(conn, url=url, title=detail[:512], keep_title=True)
upsert_link(conn, source_page_id=r.seed_page_id, destination_page_id=page_id,
            anchor_text=f"{ANCHOR_PREFIX}{index_id}")
```

## Decisions to make first

- **Title merge order.** This is the one behaviour difference. The match scripts' "keep the stored title" looks intentional: a filename (fgs), a listing title (mdeq) or a Pubs title (usgs) shouldn't overwrite a title the crawl or a resolver wrote. `keep_title=True` keeps that. **Don't let the match scripts move to "the new title wins" by accident.**
- **Truncating anchor text.** `upsert_link` truncates to 512 characters, which mdeq and usgs don't do today. Their anchors are short (`catalog match: MDEQ OF-320`), so nothing changes in practice.

## Steps

- [x] `pipelines.py`: `upsert_page` and `upsert_link` are public, and `upsert_page` takes `keep_title`. Its `title`, `crawl_run_id` and `is_seed` now have defaults (None, None, False).
- [x] `match_fgs_catalog.py`, `match_mdeq_catalog.py`, `match_usgs_pubs.py`: the private SQL and `import uuid` are gone, and each calls the helpers with `keep_title=True`.
- [x] `add_curated_links.py` and `link_nebraska_csd.py` call the public names and drop the arguments that equal the defaults.
- [x] `NGMDB_FACTPAGE_URL` is defined once, used by `usgs_spider.py`, `add_curated_links.py`, `download_worker.seed_urls` and `ingest_features`.
- [x] The unused `SEED_URL` in `link_nebraska_csd.py` is gone.

### What changed from the design

- **No `_upsert_*` aliases.** Only the pipeline and the two link scripts used those names, so they were renamed rather than aliased.
- **`NGMDB_FACTPAGE_URL` lives in `rocktalk/parsers/ngmdb.py`, not `settings.py`.** That module already holds NGMDB's other URL template (`GEMS_DOWNLOAD_URL`) and imports only `bs4` and `re`. Scrapy turns every uppercase name in `settings.py` into a setting, and that file keeps its non-settings lowercase for that reason.
- **Not done: the fact-page URL in SQL.** Nine queries join on `'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'` (`resolve_links`, `triage_status`, the match scripts, `backfill_datasets`, `csd_units`, `extract_pdf_dmu` twice). Building them from the Python constant would make the SQL harder to read. A SQL function or a view would be a migration, a separate change.

## Tests

The three match scripts' writes aren't tested, and neither are the pipeline upserts. The existing tests touch only `add_curated_links.load_rows` and `link_nebraska_csd.plan_link`.

Add `tests/test_pipelines.py` with a recording fake connection, the way `tests/test_extract_pdf_dmu.py` tests `write_map_units`. Check that `keep_title` picks the right `COALESCE`, and that `upsert_link` truncates the anchor and stores "" as NULL.

Done, but on sqlite rather than a recording fake (`NOW()` is registered as a function), so the tests check the merge itself, not the SQL text.

## Done when

- `grep -rn 'INSERT INTO page\|INSERT INTO link' rocktalk` finds only `pipelines.py` (and the separate `page_filereference` table). ✓
- `grep -rn 'Prodesc/proddesc_{' rocktalk --include=*.py` finds only `rocktalk/parsers/ngmdb.py`. ✓
