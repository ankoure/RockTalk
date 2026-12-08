# Downloading blocked files by hand

Some records have GIS data that the crawler may not or cannot fetch: a bot
check, a robots.txt rule, a WAF that answers 403. A person with a browser
can usually still get the files. This page records how those downloads are
kept, so every blocked source is handled the same way.

Started 2026-12-08, for the PDF-only datasets whose GIS is an NGMDB-hosted
GeMS database. Digitizing a map from its PDF is only worth doing when no
GIS for that publication exists anywhere, so these come first.

## Layout

```
downloads/<set>/<publisher>/<ngmdb_id>_<short title>/   one folder per record
downloads/<set>/index.csv                               the checklist
```

- `downloads/` is gitignored. Nothing here is committed.
- The folder name starts with the NGMDB id. That id is the only thing that
  ties a file back to its record, so keep each file in its own record's
  folder and leave the folder names alone.
- Save the files as the site names them. Don't unzip or rename.
- `index.csv` has the fact page, the links NGMDB gives for the record, the
  triage status and reason, and the folder.

## Making the folders

`rocktalk/links/hand_download_folders.py` reads `record_triage` and makes
the folders and the index. It writes nothing to the DB. A re-run adds
folders for new records and never removes a folder or a file.

From `rocktalk/`:

```
uv run python links/hand_download_folders.py wgnhs --publisher '%Wisconsin Geological%'
uv run python links/hand_download_folders.py nhgs --publisher '%New Hampshire%'
uv run python links/hand_download_folders.py misc --ngmdb-id 64 4107
```

`--status` defaults to `blocked`. With `--ngmdb-id` it defaults to any status.

## Sets so far

| Set | Records | What | Where to download |
|---|---|---|---|
| `ngmdb_gems` | 66 | PDF-only datasets (`skipped`, only documents downloaded) that have a `gems_download.pl` file row | The "GIS data" button on each NGMDB fact page |
| `wgnhs` | 53 | Every WGNHS record with status `blocked` | The record's WGNHS catalog page (`links` column) |

`ngmdb_gems` was made before the script existed, from a dataset query, not
from `record_triage`: its records have a downloaded PDF, so their triage
status is empty. Its `index.csv` has the GeMS download URL for each record.
It merges "Geological Survey of Alabama" into "Alabama Geological Survey",
and "Virginia Division of Mineral Resources" into the Division of Geology
and Mineral Resources.

It covers only the PDF-only datasets. In all, 181 `skipped` datasets have an
NGMDB GeMS file row (2026-12-08).

## Other blocked records

`record_triage` on 2026-12-08: 178 records with status `blocked`.

| Publisher | Records | Why |
|---|---|---|
| Wisconsin GNHS | 53 | robots.txt disallows `/catalog/` and `/pubshare/` |
| New Hampshire GS | 27 | Akamai bot protection (403) |
| Delaware GS | 19 | robots.txt disallows our crawler |
| Iowa GS | 18 | 403 |
| South Carolina GS | 14 | NGMDB GeMS form |
| Maine GS | 13 | 403 at digitalmaine.com; some also NGMDB GeMS |
| USGS | 10 | NGMDB GeMS form, no other link |
| Kentucky GS | 10 | 403 at uknowledge.uky.edu; some also NGMDB GeMS |
| 7 others | 14 | bot protection or NGMDB GeMS |

## Permission

robots.txt and bot checks are addressed to automated clients, and the
crawler obeys them. A hand download through the site's own pages is a
different act, but two requests already drafted ask about it, and neither
has an answer recorded:

- **NGMDB:** Draft 4 in `docs/permission_requests.md` asks for an automated
  route, and failing that whether the databases may be downloaded by hand
  and used.
- **WGNHS:** the draft in `docs/sources/wgnhs.md` says nothing has been
  fetched and asks first. It has not been sent.

Whether to download before those are answered is the owner's call. Showing
the data is a separate question from fetching it: a publisher's terms still
decide that (`docs/data_terms.md`).

## Loading the files

`rocktalk/ingest/load_hand_downloads.py` puts each file where
`download_worker.py` would have: the object in S3 under
`rocktalk/<page id>/<sha256>/<name>`, and a `downloaded` file row linked to
the record's destination page. Without `--apply` it only prints the plan.

From `rocktalk/`:

```
uv run python ingest/load_hand_downloads.py ngmdb_gems             # plan only
uv run python ingest/load_hand_downloads.py ngmdb_gems --apply
uv run python ingest/load_hand_downloads.py wgnhs --ngmdb-id 49369 \
    --page-url https://wgnhs.wisc.edu/catalog/publication/000316 --apply
```

Which row a file gets:

1. a `skipped` row whose URL ends in the file's name (a file the resolver
   listed but couldn't fetch);
2. the blocked row whose NGMDB GeMS id is in the file's name:
   `X_GeMS.1653.zip` belongs to `gems_download.pl?id=1653`. A GeMS file with
   another record's id is refused as saved in the wrong folder;
3. the blocked page's one blocked row, when there is one new data file;
4. otherwise a new row, with the URL `<page url>#hand-download=<file name>`
   and resolver `hand_download`. A WGNHS record has no file rows, so all of
   its files get one.

Every loaded row has `last_error` = `hand_download: saved through a browser,
loaded <date>`. A row from rule 1 to 3 keeps its URL and resolver; its
`file_type` becomes the file's extension, which is how the ingester knows a
`gems_download` row is now a zip.

A re-run loads only what is new: a file whose bytes the record already has
is left alone. The same name with new bytes replaces the row's object.
Unfinished browser downloads, hidden files and subfolders are passed over.

A record with two blocked pages is reported, not guessed at. 17 WGNHS
records link both a catalog page and an NGMDB GeMS database; unless the file
name carries the GeMS id, `--page-url` has to say which site the files are
from.

The loader does not touch datasets. Its last lines print the next commands
for the records that got data files:

```
uv run python ingest/ingest_features.py --reingest --dataset-id <ids>
uv run python links/triage_status.py rollup
```

`--reingest` takes the datasets from `skipped` without putting them in the
shared pending queue. The rollup clears a record's automatic `blocked`
status once it has a downloaded file. A status entered by hand in
`triage_manual.csv` (10 USGS records) is never overwritten; remove the row
there.

For `ngmdb_gems`, a record that ingests stops being PDF-only: its
`pdf_text` units stay, and the GeMS `DescriptionOfMapUnits` rows join them.

The writes were checked on 2026-12-08 against the live schema in a
transaction that was rolled back, and `ingest_features.py --local` read the
Charlotte quadrangle's zip (113404) at 10 of 10 codes described.

## Loaded so far

**`ngmdb_gems`, 2026-12-08:** 64 of the 66 records loaded with `--apply`
and re-ingested. All 64 datasets went from `skipped` to `ingested`, 27,110
polygons in all. No rollup was needed: these records already had a
downloaded PDF, so they had no triage status.

Not loaded: Ogilby (117801) and Picacho Peak (117802). NGMDB gives them and
Hedges (117800) the same file under three names, one Salton Sea database
covering all three quadrangles (`gems_download.pl?id=2872`, 1,064 polygons).
Only Hedges was loaded, so the polygons are in the corpus once. Its dataset
therefore covers all three quadrangles, and the other two stay PDF-only
until a database can be clipped to one record's map.

`wgnhs`: nothing downloaded.
