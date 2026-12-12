# Source: Kentucky Geological Survey

The bedrock seed (2026-12-12) added the Kentucky records: 654 fact pages link a KGS publication page, and 659 link a KGS map viewer zoomed to the quadrangle (`kgs.uky.edu/kgsmap/KGSGeoServer/viewer.asp?...`, triage status `webmap_only`).

## Status: blocked by robots.txt (checked 2026-12-12)

```
kgs.uky.edu/robots.txt
User-Agent:*
Disallow: /*?
Disallow: /kgsweb/download/
Disallow: /kygeode/download/
```

`/*?` covers every URL with a query string, which is every publication page NGMDB links (`/kygeode/services/pubs/moreinfo.asp?id=<n>`). `/kgsweb/download/` is where the dataset zips are. Python's `urllib.robotparser` does not treat the `*` as a wildcard and reads the publication pages as allowed, so `KygsResolver` doesn't rely on a live robots check. It claims the publication pages and the files under the two download folders and refuses them without any network request: triage status `blocked`, evidence `https://kgs.uky.edu/robots.txt`.

Before the resolver existed, the first resolve run on 2026-12-12 fetched 259 of these pages through `generic_html` (which the robots check let through). 246 were recorded `no_files` ("JavaScript app shell with no static links") and 13 `unreachable`: the host stopped accepting the resolver's connections after a few hundred requests. To relabel them and the 395 not yet visited:

```
uv run python rocktalk/links/resolve_links.py --recheck --url-regex '^https://kgs\.uky\.edu/kygeode'
```

That makes no requests to KGS while `KYGS_CRAWL_PERMITTED` is unset.

## What the data looks like

From one probe (`moreinfo.asp?id=5183`), made before the robots.txt rules were noticed. It hasn't been repeated.

- `moreinfo.asp?id=5183` redirects to `pub.htm?id=5362`. The two ids differ.
- `pub.htm` is a JavaScript shell that reads `https://kgs.uky.edu/dpub/items/publications/5362` (a Directus API). `tests/fixtures/kygs/publication_5362.json` is a trimmed saved response.
- The record ("Spatial database of the Allensville quadrangle, Kentucky-Tennessee", 2003, type `dv`) has `url_download: https://kgs.uky.edu/kgsweb/download/dvgqdata/dvgqs/allensville.zip`. Other fields the page shows: `url_webpage`, `url_accessible`, `doi`, and `pockets` (plates and inserts, each with its own `url_download`).
- The zip itself has not been downloaded, so its layout and whether the ingester reads it are unknown.

## If KGS grants permission

1. Set `KYGS_CRAWL_PERMITTED=1` where the resolver and the download worker run.
2. Run the command above. The resolver follows each redirect, reads the API record, and records the record's download and its pockets' downloads. A record with no download but an external page is followed there. It waits 2 s before each request.
3. Check a handful of zips with `ingest_features.py --local` before running the ingest.

No request has been sent. `docs/permission_requests.md` has the questions put to every publisher.
