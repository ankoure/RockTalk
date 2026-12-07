# Asking publishers for permission (#182)

RockTalk is free to use, behind a login, and funded by sponsors who cover
the running costs (#181). Nothing is sold. That use still needs permission
from the publishers whose terms reserve their copyright, and terms from the
publishers who state none. This page holds the email drafts and who to send
them to. The owner is sending them (2026-11-22).

Results and classes: `docs/data_terms.md`. When a publisher answers, update
its row in `rocktalk/publish/publisher_terms.csv`, then run
`source_terms.py load-publishers && source_terms.py classify`:

- `decision`: `permitted` or `drop`, for the map and exports;
- `terms_class` / `summary`: its terms, if it states some;
- `dataset_use`: `permitted` or `refused`, for the training dataset (#233,
  docs/data_terms.md "Datasets and models"). Say why in `decision_note`.

Both drafts ask about the training dataset in their own paragraph (added
2026-12-03). For publishers already written to, send that paragraph as a
follow-up.

## Draft 1: permission (restricted publishers)

> **Subject:** Permission to show [Publisher] geologic map data in a free,
> credited map service
>
> Hello,
>
> I run RockTalk (https://rocktalk.gtfscast.com), a free web map and search
> service for US geologic maps. It gathers the GIS data that the USGS
> National Geologic Map Database catalogues, so that someone can look at an
> area and see what every published map there says about it.
>
> It includes [N] of [Publisher]'s maps, for example [two titles]. From each
> one RockTalk shows the geologic unit polygons and the unit descriptions.
> Your terms ask for permission for that, so I am writing before going any
> further with them.
>
> How the data is used:
>
> - The service is free; users sign in to use it. Nobody pays for the data.
>   Voluntary sponsorship covers the hosting costs.
> - Every map view, report and export cites the source map: title,
>   authors, publisher, and a link to your page for it.
> - RockTalk adds harmonised lithology and age terms so that maps can be
>   compared. These are labelled as RockTalk's interpretation, not yours,
>   and your original unit labels and descriptions are kept as published.
> - Users can export the polygons in an area (GeoPackage, GeoJSON or
>   shapefile) with the same citation attached.
>
> Could you let me know whether [Publisher] permits this, and how you would
> like to be credited? If exports or anything else is a problem, I'm happy to
> leave it out, or to remove your maps entirely.
>
> One more question. I am also building a research dataset from the unit
> descriptions: each is labelled by hand with the ages, thicknesses and
> rock types it states, so that software can learn to read geologic map
> text. May descriptions from [Publisher]'s maps be included in a public
> release of that dataset, credited on every entry, together with models
> trained on it? If not, they stay in a private copy that is never
> published.
>
> Thank you,
> [Your name]

## Draft 2: terms (publishers that state none)

> **Subject:** Terms of use for [Publisher] GIS data
>
> Hello,
>
> I run RockTalk (https://rocktalk.gtfscast.com), a free web map and search
> service for US geologic maps, built from the GIS data the USGS National
> Geologic Map Database catalogues. It includes [N] of [Publisher]'s maps.
>
> I couldn't find terms of use for your GIS data on your site or in its
> metadata, and I'd like to be sure RockTalk uses it the way you want. The
> service is free behind a login and is funded by voluntary sponsorship. It
> shows the unit polygons and descriptions, cites each source map (title,
> authors, publisher, link), and lets users export the polygons in an area
> with that citation attached.
>
> Is that use fine with [Publisher]? Is there a credit line you would like
> used, or any restriction I should follow?
>
> I am also building a research dataset from the unit descriptions: each is
> labelled by hand with the ages, thicknesses and rock types it states, so
> that software can learn to read geologic map text. May descriptions from
> [Publisher]'s maps be included in a public release of that dataset,
> credited on every entry, together with models trained on it? If not, they
> stay in a private copy that is never published.
>
> Thank you,
> [Your name]

## Who to ask

Contacts are as they appeared on each publisher's site or in search results
on 2026-11-22; check them before sending. Dataset counts are ingested
datasets on 2026-11-22. `source_terms.py report` gives current counts, and
this query lists titles for the [N] / [two titles] fields:

```sql
SELECT d.title, d.source_url FROM dataset d JOIN dataset_terms t ON t.dataset_id = d.id
 WHERE d.publisher = 'Louisiana Geological Survey' ORDER BY d.title;
```

### Draft 1: restricted

| Publisher | Datasets | Contact | Note |
|---|---:|---|---|
| California Geological Survey | 8 | CalGeology@conservation.ca.gov (reprint permission) | Most valuable: 172k polygons, including the statewide map |
| Indiana DNR, Division of Water | 90 | water_inquiry@dnr.IN.gov | Aquifer maps |
| Louisiana Geological Survey | 82 | lgs@lsu.edu, 225-578-5320 | |
| NM Bureau of Geology and Mineral Resources | 58 | Publications office via geoinfo.nmt.edu (no email found) | Covers both names |
| Illinois State Geological Survey | 41 | info@isgs.illinois.edu, 217-333-4747 (Information Office) | May quote a licence fee |
| UT Bureau of Economic Geology | 7 | pubsales@beg.utexas.edu | Permission comes from the Director |
| Kansas Geological Survey | 13 | Publications, 785-864-3965 (no email found) | Ask only to confirm its noncommercial policy covers GIS data |
| Indiana Geological and Water Survey | 7 | igwsinfo@indiana.edu | |
| Geological Society of America | 5 | editing@geosociety.org (Copyright Permissions) | Drop if it wants a fee |
| Geological Survey of Alabama | 4 | No contact found | |
| MN DNR, Division of Waters | 1 | No contact found | |
| Arizona Geological Survey | 1 + 160 | No contact found | One email: Draft 1 for Blythe, Draft 2 for the rest |

Vermont needs no email: its open geodata policy allows free, value-added
use (decision `permitted`).

### Draft 2: unknown

| Publisher | Datasets | Contact |
|---|---:|---|
| Utah Geological Survey | 121 | 801-537-3300 (no email found) |
| Minnesota Geological Survey | 81 | No contact found |
| Oklahoma Geological Survey | 67 | No contact found |
| Montana Bureau of Mines and Geology | 53 | No contact found |
| Colorado Geological Survey | 46 | askcgs@coloradogeologicalsurvey.org |
| UNL Conservation and Survey Division | 38 | No contact found |
| South Dakota Geological Survey | 31 | No contact found |
| Mississippi Office of Geology | 22 | 601-961-5523 (Publications) |
| Michigan Geological Survey | 10 | geos-mgsmaps@wmich.edu |

The rest (Alabama 2, Maryland 2, New Jersey 2, Florida 1, Virginia 1) can
wait.

### Not yet fetched

Wisconsin GNHS (57 NGMDB records) is blocked by its robots.txt, so its
request also asks for leave to fetch. The draft and contact are in
`docs/sources/wgnhs.md` (#27).

## Data requests (#301)

These two ask where the GIS data for some maps is, not for permission.
The background is in `docs/sources/kansas_gs.md`, "Records with no vector
data". When an answer comes in, re-check with the commands there and tick
the matching box in #301.

| To | Contact | Draft |
|---|---|---|
| KGS / DASC | dasc@ku.edu, the distributor named in the M-29, M-102 and M-127 metadata. Cc KGS Cartographic Services, the metadata's point of contact: Emily Bunse (ebunse@ku.edu, 785-864-6809) and John Dunham (jdunham@ku.edu, 785-864-2148). | 3 |
| NGMDB | David Soller, drsoller@usgs.gov, 703-648-6907 (the site's listed contact) | 4 |

The KGS row in Draft 1 above has no email address. If that note hasn't
gone out yet, these KGS contacts can take it, and its question can go in
the same email as Draft 3.

### Draft 3: KGS, GIS for the 2023 OFR quads and three county maps

> **Subject:** GIS data for the 2023 preliminary surficial quadrangle maps,
> and for M-29, M-102 and M-127
>
> Hello,
>
> I run RockTalk (https://rocktalk.gtfscast.com), a free web map and search
> service for US geologic maps, built from the GIS data that the USGS
> National Geologic Map Database catalogues. It includes the Kansas
> Geological Survey's county and quadrangle maps. I have two questions
> about where to find GIS data for some of them.
>
> 1. The 18 preliminary surficial geology quadrangle maps published as
>    open-file reports in 2023 (OFR 2023-23 to 2023-40: quadrangles in
>    Sedgwick, Sumner, Cowley, Harper and Logan counties). I found the
>    sheet PDFs, but no GIS data. The Preliminary STATEMAP Geology feature
>    service shows their footprints, and its geologic units layer holds
>    the earlier quadrangles. Is the GIS data for these 18 maps published
>    anywhere, or is it planned?
>
> 2. The GeMS databases for M-29 (Phillips County), M-102 (Osborne County)
>    and M-127 (Lincoln County). The NCGMP09-GeMS download grid links each
>    one to the NGMDB download page. That page has a Cloudflare check
>    meant for people using a browser, and the NGMDB's robots.txt asks
>    automated clients to stay out, so RockTalk doesn't download from it.
>    The grid's other counties download from DASC. Could these three be
>    put at a DASC or KGS address as well?
>
> RockTalk cites every map it shows: title, authors, publisher and a link
> to your page for it.
>
> Thank you,
> [Your name]

### Draft 4: NGMDB, automated access to GeMS downloads

> **Subject:** Automated downloads of GeMS databases hosted by the NGMDB
>
> Hello,
>
> I run RockTalk (https://rocktalk.gtfscast.com), a free web map and search
> service for US geologic maps, built from the maps the National Geologic
> Map Database catalogues. It finds each record's GIS data through its
> NGMDB fact page and the publisher's site, and cites the source on every
> map, report and export.
>
> For GeMS databases that the NGMDB hosts, the only download is the "GIS
> data" button. It leads to ngm-bin/gems_download.pl, which sits behind a
> Cloudflare Turnstile check, and robots.txt disallows /ngm-bin/. RockTalk
> respects both, so it skips these databases. 369 of the records it
> covers link one, and for 102 of them it is the only data. Among them are
> Maine, Delaware, South Carolina and Kentucky survey maps, Kansas
> Geological Survey M-29, M-102 and M-127, and several USGS data releases.
>
> Is there a way for an automated client to get these files? A direct
> file URL, a bulk listing, an API, or a key issued on request would all
> work. RockTalk keeps its request rate low and names itself in its
> User-Agent. If there isn't one, may I download the databases by hand
> through the fact pages and use them, citing the NGMDB?
>
> Thank you,
> [Your name]
