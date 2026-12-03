# Nevada BMG (pubs.nbmg.unr.edu): 28 records (#35)

Publisher: Nevada Bureau of Mines and Geology. Probed on 2026-11-17 (#56) and 2026-11-19.

## Summary

**Archetype C.** NGMDB links NBMG's Volusion store, mostly the paid "Complete Digital Product with GIS" (`…z`). The free download for the same code, `data.nbmg.unr.edu/public/freedownloads/<series>/<code>.zip`, holds the plate and text PDFs only, with no GIS. `NbmgResolver` maps the store URL to that zip.

| Outcome | Records |
|---|---|
| Free zip downloaded | **26 / 28** (24 from NGMDB links, 2 attached by `curated_links/nevada_bmg.csv`) |
| `paywalled` (no free download; store only) | 2: Bulletins 109 and 111 |
| Unit list with descriptions (`pdf_text`) | **16 / 26**: 485 `map_unit` rows, every one with a page + bbox |
| Scans only (OCR), no units written | 9: M50, M76, M77, M97, M98, FS16, FS20, OF 1998-07, B92 |
| No geologic units | 1: M190, a surface-rupture map of the 2020 Monte Cristo Range earthquake |

## Links and files

- **Store pages:** `pubs.nbmg.unr.edu/CDP-…-p/<code>z.htm`, `ProductDetails.asp?ProductCode=<CODE>[z]`, and plain `…-p/<code>.htm`. `z` is the paid GIS product and `y` a software edition. Since 2026-11 the store answers `ProductDetails.asp` with a 307 to `ProductDetails.php`. The resolver reads the product code from the query, so either works.
- **Free zips:** `freedownloads/{m,of,fs,b}/<code>.zip`, 5–132 MB. Members:
  - **Plate:** `<code>_plate.pdf` or `<code>_sheet.pdf`, or `M097.pdf` for M97.
  - **Pamphlet:** `<code>_text.pdf`, present from the 1990s on.
  - **Extras in M190:** `MCRE_offset_table.xlsx`, a `.kmz` and a `.mpk`.
  - Store pages also link a georeferenced copy of the plate, `freedownloads/geospatial-pdf/<code>_plate.pdf`. The zip has the same plate.
- **Bulletins 109 and 111:** `b/b109.zip` and `b/b111.zip` are 404, and neither store page (B109z $30, B109 $18) links a free file. `NbmgPaywalled` is an `Unobtainable('paywalled')`, so the page and the record get `paywalled`. Before #35 they rolled up as `unreachable`.
- **No NGMDB link (2 records):** 119037 is OF 2024-01 and 26345 is Bulletin 92. Both have a free zip, and `curated_links/nevada_bmg.csv` links their store pages.

## Descriptions (#6)

NBMG's DMU is in the text pamphlet. `extract_pdf_dmu.py --dataset-id` now looks inside a dataset's zips: each PDF member is a sibling, and the one with the most units wins. `source_locator` names the member, e.g. `{"filereference_id": …, "member": "m188_text.pdf", "page": 9, "bbox": […]}`.

The pamphlets broke the archetype-C (no code list) extractor in several ways, all fixed in the extractor itself:

| Problem in NBMG pamphlets | Fix |
|---|---|
| Two columns: the right column of the heading's page sits above "DESCRIPTION OF MAP UNITS" | Gate by reading order, not page/y |
| Heads are a **bold** run with no separator: `Qy  **Youngest alluvium (upper Holocene)**  Unconsolidated…` | The bold run is the name and the regular text is the description; `age_text` comes from the name's closing parenthetical |
| Justified text sets one word per line or block, so `and`/`to`/`the`/`Fish` became codes and a head split mid-line | Function words are never codes in C mode; a code-like word continuing the line being read is text; same-line words join the entry |
| Prose lines starting with a formation name ("Ely Limestone is commonly fractured…") | If most code-labelled heads in a document are bold, regular-weight ones are dropped |
| Word-like codes `Tapf`, `Taci` | Accepted when the text cites them in parentheses ("(Tapf) caught between…") |
| FGDC GeoAge glyphs extracted at a Private Use Area offset (U+E05F) or as control codes (`\x1f` Cambrian, `\x1e` Pennsylvanian; checked by rendering) | Mapped, so `\x1fpc` is `Cpc` and not `pc` |
| Descriptions cut at column and page breaks, and by running headers and folios | Continue into the next column/page; drop lines repeated in the page margins |
| OF 2025-02's Cambria font gives 55 pt line boxes, so rows come out of order | Line boxes at font size around the baseline |
| Bulletin 92's 145-page report (no DMU section) gave 23 "units" from its index and references | In C mode a document over 4 pages needs a DMU heading; `run_dataset` writes nothing when the best document gives fewer than 3 units (`no_legend`) |
| A plate's box legend names as many units as the pamphlet describes (OF 2013-06: 31 each, 9 described) | In C mode `run_dataset` scores a document by units *with a description* |

**Hand check (precision)** against the bold heads of three DMUs:

| Pamphlet | Units in the DMU | Extracted | Wrong codes | Missed |
|---|---|---|---|---|
| M188 (Times, one word per line, PUA glyphs) | 27 | 27 | 0 | none |
| OF 2013-06 (em-dash heads, wrapped bold names) | 32 | 31 | 0 | Qlm |
| OF 2025-05 (MinionPro, control-code glyphs) | 47 | 40 | 0 | To; `Trci, Trc` and `Taci, Tac` (two codes on one head); Trrv, Trro |

I read every extracted row of these three. Names and descriptions belong to their unit, and no description runs into the next head. Across all 16 pamphlets (54,588 words of description):
- 461 of 489 descriptions end on a full stop or bracket. The rest mostly stop where a head wraps oddly (M184) or a group heading follows.
- 480 rows have an `age_text`.
- 4 codes are described twice (OF 2025-02's Op, Cn, Cd and Cpc, for the upper and the lower plate). `map_unit` keeps the first description of each, and the second goes to the review queue at confidence 0.5. So 489 extracted units make 485 rows.

**Scans.** OCR (`ocrmypdf`, `uv run --group ocr`) reads the scanned plates' text well once the map's colour fill is out of the way. M76's legend comes out as "Qha1 Alluvium 1. Gravel and sand, well vege-". But Tesseract's lines run across the legend columns, and map-face labels add false codes. In a 2026-11-19 trial the units it found were real, but the descriptions bled between entries, so no OCR output was written. These 9 records need the column-aware or LLM-assisted step in #6 (`--llm`). Run them with `--no-ocr` until then.

## Running it

From `rocktalk/`. Every step can be scoped to NBMG:

```
uv run python links/add_curated_links.py                       # links 119037 and 26345
uv run python links/resolve_links.py                           # only pages with no resolve_status
uv run python ingest/download_worker.py --publisher 'Nevada Bureau of Mines and Geology'
uv run python descriptions/extract_pdf_dmu.py --no-ocr --dataset-id <uuid> [--dataset-id <uuid> ...]
uv run python links/triage_status.py rollup
```

Without `--publisher` (or `--url-regex`) the worker drains every pending file in the database.

## Per record

| NGMDB id | Series | NGMDB link | Free zip (members) | Units |
|---|---|---|---|---|
| 26345 | Bulletin 92 | none (curated) | b092 (text: report with no DMU; plate1, plate2: scans) | scan |
| 26350 | Map 97 | CDP | m097 (one scanned plate) | scan |
| 26355 | Map 76 | CDP | m076 (scanned plate) | scan |
| 26357 | Bulletin 109 | CDP | none, `paywalled` | — |
| 26415 | Map 77 | CDP + zip | m077 (scanned plate) | scan |
| 26433 | Map 50 | CDP + zip | m050 (scanned plate) | scan |
| 26449 | Map 98 | CDP | m098 (scanned plate) | scan |
| 26502 | Field Studies Map 16 | CDP | fs016 (plate, text: scans) | scan |
| 26508 | Open File Report 98-7 | ProductDetails | of1998-07 (plate, text: scans) | scan |
| 26522 | Field Studies Map 20 | CDP + zip | fs020 (plate: scan; text: no DMU) | scan |
| 82247 | Bulletin 111 | CDP | none, `paywalled` | — |
| 102289 | Open File Report 2013-06 | ProductDetails | of2013-06 (plate, text) | 31 |
| 102353 | Map 184 | ProductDetails | m184 (plate, text) | 41 |
| 113915 | Map 188 | base page | m188 (plate, text) | 27 |
| 114026 | Open File Report 2022-08 | base page | of2022-08 (sheet, text) | 19 |
| 114027 | Open File Report 2022-07 | base page | of2022-07 (sheet, text) | 17 |
| 114028 | Map 190 | base page | m190 (2 sheets, text, xlsx, kmz, mpk) | no units (surface rupture) |
| 114470 | Open File Report 2023-03 | base page | of2023-03 (sheet, text) | 41 |
| 118429 | Map 194 | base page | m194 (sheet, text) | 15 |
| 118879 | Open File Report 2025-02 | base page | of2025-02 (sheet, text) | 71 |
| 119037 | Open File Report 2024-01 | none (curated) | of2024-01 (sheet, text) | 28 |
| 119038 | Open File Report 2025-05 | base page | of2025-05 (sheet, text) | 40 |
| 119039 | Open File Report 2025-03 | base page | of2025-03 (sheet, text) | 31 |
| 119040 | Open File Report 2025-04 | base page | of2025-04 (sheet, text) | 27 |
| 119041 | Open File Report 2025-06 | base page | of2025-06 (sheet, text) | 26 |
| 119384 | Open File Report 2026-02 | base page | of2026-02 (sheet, text) | 28 |
| 119421 | Open File Report 2025-07 | base page | of2025-07 (sheet, text) | 22 |
| 119596 | Open File Report 2025-08 | base page | of2025-08 (2 sheets, text) | 25 |
