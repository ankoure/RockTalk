# Source: Wisconsin Geological and Natural History Survey (issue #27)

57 NGMDB records. 52 link a WGNHS catalog page (`wgnhs.wisc.edu/catalog/publication/<package>`, 48 links) or a WGNHS DOI (`doi.org/10.54915/*`, 4 links, which redirect into the catalog). 5 have no link.

## Status: blocked by robots.txt (checked 2026-11-19, again 2026-12-05: unchanged)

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

## Downloading by hand

The other route is a person downloading each record's files through the catalog pages. `docs/hand_downloads.md` describes it. The folders for the blocked records are made with:

```
uv run python links/hand_download_folders.py wgnhs --publisher '%Wisconsin Geological%'
```

That gave 53 folders under `downloads/wgnhs/` on 2026-12-08. Nothing has been downloaded into them. `ingest/load_hand_downloads.py wgnhs` loads what is there; 17 of these records also link an NGMDB GeMS database, so it needs `--page-url` to know which site a file came from. The request below is still unsent, so whether to download before WGNHS answers is undecided.

## What the data looks like

This comes from one probe of IC 66, Juneau Co. (`49369`, package `000316`), made during triage before the robots.txt rules were noticed. It hasn't been repeated.

- The catalog is CKAN. `/catalog/api/3/action/package_show?id=<package>` lists every resource with a static `data.wgnhs.wisc.edu/pubshare/...` URL, including the "GIS Data" zips that the HTML only shows on `/resource/<x>dataset01` sub-pages. `tests/fixtures/wgnhs/package_000316.json` is a saved response.
- Resources: a report PDF, plate PDFs, and `IC66-dataset01-v2.zip` (17.7 MB). The zip holds `Juneau_Co_Geology_GeMS.gdb`, a `-shapefile/…-open/` export (`GM_MapUnitPolys.shp`, `DescriptionOfMapUnits.csv`, …), a `-simple` export and FGDC metadata. This is archetype A.
- The ingester already handles this layout. `test_gdb_preferred_over_shapefile_export` in `tests/test_ingest_schema.py` builds the same gdb-plus-`-open` arrangement and selects the gdb. Its `DescriptionOfMapUnits` goes through the `gems` family crosswalk.

## Asking WGNHS

No request has been sent yet. This one asks for two things at once: leave to
fetch the files despite robots.txt, and the use and dataset questions that
`docs/permission_requests.md` puts to every publisher (#182). WGNHS has no
row in `publisher_terms.csv` because nothing of theirs is ingested; add one
when they answer.

Contact, as shown on `home.wgnhs.wisc.edu/about/contact/` on 2026-12-05 (check
before sending): info@wgnhs.wisc.edu, 608-262-1705.

> **Subject:** Permission to fetch WGNHS map datasets for a free, credited
> map service
>
> Hello,
>
> I run RockTalk (https://rocktalk.gtfscast.com), a free web map and search
> service for US geologic maps. It gathers the GIS data that the USGS
> National Geologic Map Database catalogues, so that someone can look at an
> area and see what every published map there says about it.
>
> NGMDB lists 57 WGNHS maps, for example "Geology of Juneau County,
> Wisconsin" (IC 66) and "Quaternary geology of Vernon County, Wisconsin"
> (M513). Your robots.txt asks crawlers to stay out of /catalog/ and
> /pubshare/, so I have not fetched any of them and am writing first.
>
> What I would like to do, with your permission:
>
> - Fetch each publication's file list from the catalog's CKAN API (about
>   50 requests), then its dataset zip and PDFs from
>   data.wgnhs.wisc.edu/pubshare (about 200 files, roughly 20 MB per zip).
>   This happens once, one request at a time, with the User-Agent
>   "rocktalk-research-crawler" and my contact address. If you would
>   prefer to send the files another way, or have a bulk copy, that works
>   just as well.
> - Show each map's geologic unit polygons and unit descriptions in the
>   service. It is free; users sign in; nobody pays for the data. Every map
>   view, report and export cites the source map (title, authors, WGNHS)
>   and links to your catalog page for it.
> - Add harmonised lithology and age terms so that maps can be compared.
>   These are labelled as RockTalk's interpretation, and your unit labels
>   and descriptions are kept as published.
>
> Could you let me know whether WGNHS permits this, and how you would like
> to be credited? If exports or anything else is a problem, I'm happy to
> leave it out.
>
> One more question. I am also building a research dataset from unit
> descriptions: each is labelled by hand with the ages, thicknesses and
> rock types it states, so that software can learn to read geologic map
> text. May descriptions from WGNHS maps be included in a public release of
> that dataset, credited on every entry, together with models trained on
> it? If not, they stay out of it.
>
> Thank you,
> [name, contact]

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
