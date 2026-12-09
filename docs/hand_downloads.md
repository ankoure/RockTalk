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
| `publisher_sites` | 48 | `blocked` records at ten other publishers: New Hampshire GS 20, Iowa GS 9, Delaware GS 5, seven more with 1 to 3 each | The publisher's own site. For New Hampshire the index names each record's map and summary PDF (`direct_pdf`, `companion_pdf`, `direct_pdf_note`) |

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

**`wgnhs`, 2026-12-08:** all 53 folders filled, 126 files (58 zips, 68
PDFs). 18 NGMDB GeMS zips went into their blocked rows and 102 catalog files
became `hand_download` rows; 6 were already loaded through a twin record
(below). 49 datasets were re-ingested: 47 ingested (55,190 polygons;
2,335 of 2,636 units described) and 2 have no map-unit polygons: the
Bayfield County water-table map (106524) and the Driftless Area map
(118048). Castle Rock and Long Hollow (113928) and Fennimore and Mount Hope
(115660) ingested with no units. The rollup cleared all 53 `blocked`
statuses.

NGMDB lists some WGNHS publications twice, once as the report (Information
Circular or Bulletin) and once as its County Map Series map. Both records
get the same database. For four pairs only the map record was ingested:

| County | Report record, left `skipped` | Map record, ingested |
|---|---|---|
| Juneau | 49369 (IC 66) | 49370 (CMS 15) |
| Dane | 49423 (B095) | 49424 (CMS 20) |
| Lincoln | 49428 (B093) | 49429 (CMS 19) |
| Vilas | 49441 (IC 50) | 49442 (CMS 5) |

Two more pairs were seen only after the ingest, because their two folders
held different files (an NGMDB GeMS zip in the report's, the WGNHS dataset
zip in the map's). Both records of each had ingested, with the same extent
and polygon count. Here the report record is the one kept, because its
GeMS database has the fuller unit list: Langlade 172 units (162 described)
against the WGNHS zip's 118 (108), Forest 19 (16) against 11 (8).

| County | Report record, ingested (GeMS) | Map record, taken out | Polygons |
|---|---|---|---|
| Langlade | 49375 (IC 52) | 49427 (CMS 7) | 1,542 |
| Forest | 49425 (IC 61) | 49426 (CMS 13) | 2,689 |

The map records were taken out the same day with the ingester's
`_mark_skipped`, which drops the features key, the ingester's `map_unit`
rows and `feature_unit_codes`; `last_error` names the twin. Their files
stay loaded, so `--reingest` brings a record back.

That leaves 45 WGNHS datasets `ingested`, 50,959 polygons.

**`publisher_sites`, New Hampshire only, 2026-12-09:** 19 of the 20 folders
filled, 35 files, all PDFs: 14 maps and 11 summary sheets, some saved in two
folders. The loader was run with `--ngmdb-id` for the 20 New Hampshire
records; the other 28 records of the set were loaded the same day
(below). It made 26
`hand_download` rows and skipped 9 files as already loaded. Nothing was
ingested: there is no GIS in these files.

Every one of these records links the same page,
`https://www.des.nh.gov/land/geology`, and a file row belongs to a page, not
a record. So a PDF saved in two records' folders is stored once, and 25 of
the 26 rows hang off that one page. The other row is the Tamworth north half
under the north-half Tamworth record
(110802), whose link is the PDF itself.

Two things follow from the shared page:

- **Counts are per page.** After the rollup all 27 New Hampshire records
  read `downloaded`, each with all 25 files, whichever folder the files were
  in. That includes the seven records that had no folder (115990, 115992,
  115993, 115994, 115995, 115996, 115998); they were `downloaded` already
  through a second link. `record_triage` cannot say which PDF is which
  record's map. The folders and the index's `direct_pdf` column can.
- **Silver Lake (119770) has no map.** The index notes that the NHGS map
  index lists the quadrangle as "No Map Available". Its folder is empty, but
  the rollup marked it `downloaded` with the rest, so it has a `no_files`
  row in `triage_manual.csv`.

Ten folders hold the map that replaced the record's own: the superseded
and half-quadrangle records, marked "successor map only" in
`direct_pdf_note`. An eleventh, Tuftonboro (114251), is marked uncertain.
Berlin, Mount Tripyramid, Mount Osceola, Tuftonboro and
Ossipee are each in two records' folders. Tamworth (112060) has both halves,
because the index could not tell which half the record is.

The rollup cleared 20 `blocked` statuses, leaving 30 across all publishers.

**`publisher_sites`, the other publishers, 2026-12-09:** the loader was run
on the whole set. It made 45 `hand_download` rows and skipped the 35 New
Hampshire files as already loaded. Four of the 48 folders are empty: CGS
113341, New Jersey 46687, USGS 64 and Silver Lake (above).

| Publisher | Records | Files |
|---|---|---|
| Iowa GS | 9 | 10 PDFs |
| Delaware GS | 5 | 12: four `.7z`, one zip, a `.7z` of TIFFs and six PDFs |
| Geological Society of America | 3 | 3 zips |
| Kentucky GS | 3 | 11: geodatabase zips up to 2.6 GB, metadata and readmes. One `Resources.zip` is in two folders and stored once |
| New Jersey GS | 2 | 6 zips |
| Illinois SGS | 2 | 2 PDFs |
| Maine GS | 1 | 1 PDF |

The 13 datasets with data files were re-ingested, and all 13 ingested:
51,820 polygons.

| Publisher | Datasets | Polygons | Unit column | Codes described |
|---|---|---|---|---|
| Kentucky GS (111090, 111981, 115448) | 3 | 17,884 | `MapUnit` (GeMS) | 165 of 165 |
| Delaware GS (51912, 107196, 114811, 118757, 119840) | 5 | 5,545 | `geo_unit_s` / `GEO_UNIT_S`; Kenton `Symbol` | 27 of 76, from the map PDFs (below) |
| Geological Society of America (118190, 118191, 118192) | 3 | 7,978 | `NewLabel` | 0 of 236 |
| New Jersey GS (82726, 112562) | 2 | 20,413 | `GEOABB`; the 1:24,000 map `LOCALUNIT` | 0 of 108 |

- **Kentucky** needed nothing more: each zip holds one GeMS database per
  quadrangle, read as plates of one map, with its `DescriptionOfMapUnits`.
- **Unit columns.** The tagger's auto pass set two: Kenton `Symbol` and the
  New Jersey statewide map `GEOABB`. The other eight were set by hand, then
  `unit_coverage.py --refresh` was run on all 13.
  - Delaware: the symbol column beside `geo_unit_n` (name) and `geo_unit_a`
    (age).
  - GSA: `NewLabel`, not `UNITLABEL`. Both hold codes. `NewLabel` writes
    Neogene units with `N` (`Nmv`, where `UNITLABEL` has `Tvd`), so it is
    taken as the published labelling; no PDF was at hand to confirm it. The
    two differ on 1,618 of Slate Range Crossing's 2,100 polygons.
  - New Jersey 1:24,000: `LOCALUNIT` (43 codes) over `STATEUNIT` (20).
- **Descriptions.** The Delaware, GSA and New Jersey GIS files carry none.
  - The New Jersey 1:24,000 map's `LOCALNAME` column holds a short text per
    unit ("Berkshire Valley deposits, sand, pebble gravel, ..."), which
    nothing reads yet.
  - The GSA zips came without the article or its plates.
  - Delaware's map PDFs were read with `extract_pdf_dmu.py` (run with
    `uv run --group ocr`), along with the 12 PDF-only records:

    | Records | Result |
    |---|---|
    | Delaware: Kenton (119840) | 7 of 7 codes described, by OCR |
    | Delaware: Coastal Plain (118757) | 10 of 16 |
    | Delaware: Millington, Clayton and Smyrna (107196) | 10 of 14 |
    | Delaware: Elkton (114811), Piedmont (51912) | `no_units`: 0 of 16 and 0 of 23. Not looked into yet |
    | Iowa GS, 9 PDF-only records | 129 units, 125 described |
    | Illinois SGS: Jackson Park (119098), Lake Calumet (119099) | 41 units, 37 described |
    | Maine GS: Farmington Falls (116384) | 16 units, all described |

    The Iowa, Illinois and Maine records have no GIS, so their datasets
    stay `skipped` and their units are found by search only.
- **Harmonize and groups**, same day: `harmonize_units.py run` (rules
  only) on each dataset, then `group_units.py run`, `canonical_units.py
  run` and `borrow_descriptions.py run` for the four publishers. All 179
  Kentucky units have a GeoMaterial and an age. Kentucky had 75 groups (see below);
  Delaware has 34, each with a canonical row. GSA and New Jersey have none, and
  nothing was borrowed: their new datasets have codes but no `map_unit`
  rows.
  After the PDF rows landed, harmonize was rerun on the 15 datasets that got
  them, and the group upkeep for Delaware, Iowa GS, Illinois SGS and Maine
  GS. Nothing was borrowed for Delaware's undescribed codes.
- **Kentucky's compilations overlapped its quadrangle records.** All 75
  Kentucky groups paired a unit in one of the three compilations loaded
  here with the same unit in a 7.5-minute quadrangle record ingested on
  2026-12-08, so those seven quadrangles' polygons were in the corpus
  twice. One side of each was taken out the same day with the ingester's
  `_mark_skipped`, as for the WGNHS twins; `last_error` names what stays.
  The files stay loaded, so `--reingest` brings a record back.

  | Taken out | Polygons | Kept |
  |---|---|---|
  | 111981, the StateMap 2020-2021 compilation | 4,109 | Its four quadrangle records, which cover all of it: Cecilia (111982), Sonora (111983), Constantine (111984), Howe Valley (111985) |
  | Summit (115444) and Millerstown (115445) | 3,720 | 115448, the 2021-2022 compilation: 8,586 polygons, most in no other record |
  | Lebanon Junction (111088) | 2,041 | 111090, the I-65 corridor compilation: 5,189 polygons, most in no other record |

  That leaves six Kentucky datasets `ingested`, 17,940 polygons, with every
  unit code described. `group_units.py` and `canonical_units.py` were rerun
  for Kentucky: no groups remain, since none of the six share a unit across
  a sheet edge by the grouping rules.
- **Not run yet** for these datasets: seam matching, the tiles and a
  release.

**Triage after the load.** The rollup cleared 23 automatic `blocked`
statuses. Eleven hand-entered ones were removed too, from
`triage_manual.csv` and from `record_status`, since the rollup never
overwrites a manual row:

- nine USGS records (4107, 111596, 116182, 117109, 118645, 118876, 118893,
  118894, 118895), whose NGMDB GeMS zips in `ngmdb_gems_blocked` were
  already loaded and ingested;
- the two Illinois records (119098, 119099), now with their IDEALS PDFs.

Three records are still `blocked`, each with an empty folder:

| Record | Why |
|---|---|
| CGS 113341 | 403 from the Mineral Land Classification page |
| New Jersey 46687 | Incapsula bot protection |
| USGS 64 (I-1125) | Its only GIS is the GeMS database record 116182 already has; its manual row stays |

Before ingesting a set, check for records with the same title and scale.
Across all publishers, 17 groups of `ingested` datasets share an extent and
a polygon count (2026-12-08).
