# Virginia DGMR (Virginia Energy online store): 29 records (#36)

Publishers: Virginia Division of Geology and Mineral Resources (28) and Virginia Division of Mineral Resources (1). Probed on 2026-11-17 and 2026-11-19; live DB and store rechecked on 2026-12-05.

## Summary

**Not archetype F.** NGMDB links the store's product pages, which show a price and a cart. Every one also has a "Free Download" button that returns the publication, including RI 40 at $3.00 (the price is for a printed copy). `VaEnergyStoreResolver` downloads through that button.

| Outcome (live DB, 2026-12-05) | Records |
|---|---|
| File downloaded | **28 / 29**: the 26 that NGMDB links, and 118787 and 118891 through curated links |
| `no_link`, not on the store | 1: 119778 |
| Vector data ingested (GeMS) | 3: 109476 (ScienceBase), 112979 and 112980 (one store zip) |
| PDF only, unit list with descriptions | 17 |
| PDF only, few or no units | 8 (below) |

Vector datasets against the ≥90% criterion:

| NGMDB id | Unit codes in features | Matched | Described |
|---|---|---|---|
| 109476 | 11 | 11 | 10 (the eleventh is `unmapped`) |
| 112979 | 30 | 30 | 30 |
| 112980 | 30 | 30 | 30 |

Every `map_unit` row of these 29 records has a `description_source` and a `source_locator`.

## Links and files

- **Store pages:** `www.energy.virginia.gov/commerce/ProductDetails.aspx?productID=<id>` (also spelled `ProductID`). The Free Download button is an ASP.NET postback, so the file has no URL of its own. The resolver yields `…productID=<id>#free-download`, and `download_worker` fetches that through `open_free_download()`. Details are in the docstring of `rocktalk/rocktalk/resolvers/va_energy_store.py`.
- **Files:** 26 PDFs (2.9 to 336 MB) and one zip. `OFR_2022_01.zip` holds a GeMS geodatabase. NGMDB has two records for it (areas one and two, areas three and four), so both datasets hold the same 597 features.
- **ScienceBase:** 109476 also links `doi.org/10.5066/P9VPCEHJ`, a ScienceBase release with a GeMS geodatabase, which the existing resolver downloads.
- **NGMDB "GIS data" links (10 records):** 38894, 87547, 94331, 94332, 109436, 109457, 109458, 109459, 109474 and 119042 link `ngmdb.usgs.gov/ngm-bin/gems_download.pl`. NGMDB hosts a GeMS database for each, behind a Cloudflare Turnstile form, and robots.txt disallows `/ngm-bin/`. They are recorded as skipped (`gems_download`), so these records are PDF only until someone downloads the databases by hand from the fact pages.
- **Store listings:** `PublicationCatList.aspx?CategoryId=32&TblPcCode=4` lists the Open File Reports (548 products) and `TblPcCode=5` the Publications (392).

## Records with no NGMDB link

| NGMDB id | Record | Store | Result |
|---|---|---|---|
| 118787 | OFR 2025-03, surficial map of the Middlesboro 30 x 60 | product 3117: same number, title, author and scale; returns `OFR_2025_03.pdf` (6.8 MB) | curated, downloaded |
| 118891 | OFR 2024-09, Crockett quadrangle | product 3126, sold as **OFR 2025-21**: same title, authors, year and scale; returns `OFR_2025_21.pdf`. The store has no 2024-09 and no other Crockett map | curated, downloaded |
| 119778 | OFR 2026-15, Roanoke 30 x 60 map database | not listed. The list goes from 2026-14 to 2026-16, and Publication 148 (1997) is a different Roanoke map | `no_link`, with this evidence in `triage_manual.csv` |

The two curated links are in `rocktalk/links/curated_links/virginia_dgmr.csv`.

## Descriptions (#6)

The 17 PDF-only records with a unit list have 380 `map_unit` rows, read from the map sheet's text (`pdf_text`), or by OCR for parts of 109474 and 118888. The Crockett sheet (118891) gave 33 units, all described. Two of its rows need a hand fix: Brallier Formation has the code `DmnDb`, and the Knobs formation description starts "he Knobs".

Eight PDF-only records have few or no units:

| NGMDB id | File | Units in DB | Why |
|---|---|---|---|
| 38894 | `RI_40.pdf` | 0 | A scanned 120-page report from 1975 with no "Description of map units" section |
| 94331 | `OFR_10_08.pdf` | 0 | Legend box labels are drawn outlines, not text (see below) |
| 94332 | `OFR_10_06.pdf` | 3, all wrong | Same layout. The three rows are `D`, `U` and `bs` from the map-symbol key, not units |
| 119042 | `OFR_2024_17.pdf` | 0 | 336 MB, over the extractor's 200 MB limit (`--max-mb`); not read |
| 119790 | `OFR_2026_12.pdf` | 0 | A karst database report. The plate is an image with no text, and the report has no unit descriptions |
| 119789 | `OFR_2026_07.pdf` | 24, 1 described | The sheet gives unit names; the extractor found a description for one |
| 113392 | `OFR_08_08.pdf` | 7 (`pdf_ocr`) | A scan |
| 118787 | `OFR_2025_03.pdf` | 0 | The extractor fell back to OCR and found no units; not looked into |

**Outlined box labels (OFR 10-06, OFR 10-08).** These sheets set each entry as a coloured box, a bold name and the description. The label in the box (`Qal`, `Dm`) is glyph outlines, so the text layer has names and descriptions but no codes. `find_legend_columns(glyph_labels=True)` finds the boxes and reads the labels by OCR: 17 on OFR 10-06 and 18 on OFR 10-08. The extractor accepts an OCR'd label only when it can check it against a code list, and these records have none, because their GIS is the NGMDB-hosted GeMS database. On OFR 10-08 the OCR reads `Qal` as `Qa` and `Єs` as `eS`, so accepting unchecked labels would write wrong codes. Once the GeMS databases are downloaded by hand, both sheets become archetype B and the existing code handles them.

## Running it

From `rocktalk/`. All of it was run against the live DB on 2026-12-05, with `resolve_links.py --url-regex` and `download_worker.py --ngmdb-id 118787 118891` to keep the run to the two curated pages.

```
uv run python links/add_curated_links.py
uv run python links/resolve_links.py                           # only pages with no resolve_status
uv run python ingest/download_worker.py --publisher 'Virginia Division of Geology and Mineral Resources'
uv run python links/triage_status.py load-manual
uv run python links/triage_status.py rollup --publisher 'Virginia Division%'
uv run python descriptions/extract_pdf_dmu.py --dataset-id d63c0af3-923a-489b-a2e7-f08666e4cb12 --dataset-id 3d715fdf-5d64-4f53-9ded-3b90ec0268b0
```

The last line reads the two new PDFs (118787 and 118891).

## Per record

| NGMDB id | Series | Store product | File | Units (described) |
|---|---|---|---|---|
| 38894 | RI 40 | 2387 | `RI_40.pdf` | 0 |
| 87547 | OFR 09-01 | 2619 | `OFR_09_01.pdf` | 27 (27) |
| 94331 | OFR 10-08 | 2632 | `OFR_10_08.pdf` | 0 |
| 94332 | OFR 10-06 | 2629 | `OFR_10_06.pdf` | 3 wrong |
| 109436 | OFR 2012-01 | 3046 | `OFR_12_01.pdf` | 26 (26) |
| 109457 | OFR 2016-04 | 3067 | `OFR_16_04.pdf` | 21 (21) |
| 109458 | OFR 2016-05 | 3068 | `OFR_16_05.pdf` | 23 (23) |
| 109459 | OFR 2016-06 | 3069 | `OFR_16_06.pdf` | 18 (17) |
| 109474 | Publication 187 | 3019 | `PUB_187.pdf` | 24 (23) |
| 109476 | Publication 189 | 3026 | `PUB_189.pdf` + ScienceBase GeMS | GeMS: 11 codes, 10 described |
| 112979 | OFR 2022-01 | 3085 | `OFR_2022_01.zip` (GeMS) | GeMS: 30 codes, 30 described |
| 112980 | OFR 2022-01 | 3085 | same zip | GeMS: 30 codes, 30 described |
| 113392 | OFR 08-08 | 3086 | `OFR_08_08.pdf` | 7 (7), OCR |
| 114033 | OFR 21-01 | 3093 | `OFR_21_01.pdf` | 27 (25) |
| 114034 | OFR 21-04 | 3095 | `OFR_21_04.pdf` | 14 (14) |
| 114035 | OFR 21-08 | 3097 | `OFR_21_08.pdf` | 37 (37) |
| 114043 | OFR 21-05 | 3096 | `OFR_21_05.pdf` | 21 (21) |
| 118787 | OFR 2025-03 | 3117 (curated) | `OFR_2025_03.pdf` | 0 |
| 118886 | OFR 2025-25 | 3121 | `OFR_2025_25.pdf` | 14 (14) |
| 118888 | OFR 2025-06 | 3115 | `OFR_2025_06.pdf` | 11 (9) |
| 118889 | Publication 192 | 3125 | `PUB_192.pdf` | 19 (19) |
| 118890 | Publication 193 | 3124 | `PUB_193.pdf` | 20 (20) |
| 118891 | OFR 2024-09 | 3126 (curated; store says 2025-21) | `OFR_2025_21.pdf` | 33 (33) |
| 119042 | OFR 2024-17 | 3127 | `OFR_2024_17.pdf` | 0 (file too large) |
| 119778 | OFR 2026-15 | none | `no_link` | — |
| 119779 | OFR 2026-10 | 3135 | `OFR_2026_10.pdf` | 9 (9) |
| 119789 | OFR 2026-07 | 3133 | `OFR_2026_07.pdf` | 24 (1) |
| 119790 | OFR 2026-12 | 3136 | `OFR_2026_12.pdf` | 0 |
| 119791 | OFR 2026-19 | 3119 | `OFR_2026_19.pdf` | 36 (36) |
