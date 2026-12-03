# Source: Wisconsin Geological and Natural History Survey (issue #27)

57 NGMDB records. 52 link a WGNHS catalog page (`wgnhs.wisc.edu/catalog/publication/<package>`, 48 links) or a WGNHS DOI (`doi.org/10.54915/*`, 4 links, which redirect into the catalog). 5 have no link.

## Status: blocked by robots.txt (checked 2026-11-19)

Both WGNHS hosts ask crawlers to stay out of the paths that hold the data:

```
wgnhs.wisc.edu/robots.txt       Disallow: /pubshare/   Disallow: /catalog/
data.wgnhs.wisc.edu/robots.txt  Disallow: pubshare/*
```

The data host's rule has no leading slash, so Python's `urllib.robotparser` reads it as allowing `/pubshare/...`. The intent is clear, so `WgnhsResolver` doesn't rely on a live robots check. It claims every WGNHS URL and refuses it without any network request:

| Records | Triage status | Evidence |
|---|---|---|
| 52 | `blocked`: "WGNHS robots.txt disallows /catalog/ and /pubshare/" | `https://wgnhs.wisc.edu/robots.txt` |
| 5 | `no_link`: the fact page has no outbound links (e.g. `68645` Florence Co., `49419` Adams Co., `49459` Ozaukee/Washington Co.) | – |

There's no other official copy to use instead. WGNHS's own ArcGIS Online account (`owner:wgnhs`) holds 6 items, and none of them are these publications' datasets. The Wisconsin geology layers on ArcGIS Online are third-party clips.

## What the data looks like

This comes from one probe of IC 66, Juneau Co. (`49369`, package `000316`), made during triage before the robots.txt rules were noticed. It hasn't been repeated.

- The catalog is CKAN. `/catalog/api/3/action/package_show?id=<package>` lists every resource with a static `data.wgnhs.wisc.edu/pubshare/...` URL, including the "GIS Data" zips that the HTML only shows on `/resource/<x>dataset01` sub-pages. `tests/fixtures/wgnhs/package_000316.json` is a saved response.
- Resources: a report PDF, plate PDFs, and `IC66-dataset01-v2.zip` (17.7 MB). The zip holds `Juneau_Co_Geology_GeMS.gdb`, a `-shapefile/…-open/` export (`GM_MapUnitPolys.shp`, `DescriptionOfMapUnits.csv`, …), a `-simple` export and FGDC metadata. This is archetype A.
- The ingester already handles this layout. `test_gdb_preferred_over_shapefile_export` in `tests/test_ingest_schema.py` builds the same gdb-plus-`-open` arrangement and selects the gdb. Its `DescriptionOfMapUnits` goes through the `gems` family crosswalk.

## Once WGNHS grants permission

What the resolver would fetch: one `package_show` call per package (about 50), one HEAD per DOI (4), then the resources. That is the newest version of each dataset zip plus every PDF: 4 files for IC 66, so perhaps 200 in all. Requests are sequential and carry the project User-Agent (`rocktalk/rocktalk/settings.py`).

After the go-ahead:

1. Set `WGNHS_CRAWL_PERMITTED=1` in the main checkout's `.env`.
2. Re-resolve only the WGNHS pages. First check that nothing else is waiting with a NULL status, because `resolve_links.py` picks up every NULL page:

   ```sql
   UPDATE page SET resolve_status = NULL
    WHERE (url ILIKE '%wgnhs.wisc.edu%' OR url ILIKE '%doi.org/10.54915/%')
      AND resolve_status = 'blocked';
   ```

   ```
   uv run python rocktalk/links/resolve_links.py
   uv run python rocktalk/ingest/download_worker.py
   uv run python rocktalk/links/triage_status.py rollup --publisher '%Wisconsin Geological%'
   ```

3. Ingest, then check unit coverage (#7) for the new datasets.
4. The 5 no-link records can then be matched by title with CKAN `package_search` and entered as `relocated` in `triage_manual.csv`.
