# Source: Colorado Geological Survey (issue #20)

93 NGMDB records. NGMDB links them as:
- WordPress publication pages, `coloradogeologicalsurvey.org/publications/<slug>/` (76 records);
- CGS DOIs, `doi.org/10.58783/cgs.<series>.<suffix>`, which 302 to the same pages (8);
- NGMDB's own GeMS download (`gems_download.pl`, 28 records, 2 of them with nothing else);
- nothing (7).

Probed 2026-11-21: the NGMDB catalog API and fact pages, all CGS publication pages in the sitemap, and all 93 downloads. Every number below comes from dry runs on those downloads:
- `ingest_features.py --local`;
- an offline replay of `tag_unit_columns.py` and `extract_pdf_dmu.py --no-ocr` (the same functions, fed from the local ingest).

**None of this has been applied to the live DB yet.** See [Applying to the live DB](#applying-to-the-live-db).

## Downloads

`ColoradoPublicationResolver` (`rocktalk/rocktalk/resolvers/colorado_gs.py`) is a catalog resolver. It treats each publication page as a catalog of one entry, keyed by the page's slug.

**Files.** The resolver follows the page's one download button, `a#download-publication`. The button points at one of:
- `wp-content/uploads/<yyyy>/<mm>/`;
- `wp-content/uploads/woocommerce_uploads/`;
- `/Docs/Pubs/`.

**No button.** Two pages say "Digital ZIP download" but show no button: OF-23-09 Montezuma and OF-25-08 La Plata Mountains. Their zips are in the WordPress media library. For such a page the resolver searches `/wp-json/wp/v2/media?search=<series>` and keeps only a `.zip` or `.pdf` whose name is exactly the series (`OF-23-09.zip`). A page with neither a button nor such a file raises `CgsPublicationUnavailable`, which becomes #9 `no_files`.

**Checking each record against the page.** Every record that links a page is matched against it:
1. by series number (NGMDB `Open-File Report 22-07` = page `OF-22-07 …`);
2. else by the place in the title (`… of the Georgetown Quadrangle`);
3. else it stays matched when there is nothing to compare.

A record whose series and place both disagree gets an `unmatched` `catalog_match` row and none of the page's files. NGMDB's 84 page and DOI links reach 83 pages (one is a 404, below). Exactly one disagrees:
- **`41277`**, OF-96-01 Cattle Creek (1996, superseded), links the OF-14-11 **Rules Hill** page. As a per-page resolver, `colorado_gs` gave it the Rules Hill zip, so the Rules Hill map would have been ingested a second time under the Cattle Creek record.
- `76317` Georgetown has the wrong series in NGMDB (OF-01-03 is Pikeview; Georgetown is OF-01-05). It is matched by place.

**Taking over old rows.** `colorado_gs` was a per-page resolver until this change, so the live DB may hold its files with no `catalog_key`. The `dataset_file` view gives such files to every record that links the page. `insert_file_reference` now sets `catalog_key` on a row that the same resolver inserted without one. `--rerun-resolver` also accepts catalog resolver names.

### Curated links (`rocktalk/links/curated_links/colorado_gs.csv`)

Each of these was matched by series and title on the CGS site:

| NGMDB | Series | Why |
|---|---|---|
| 118690, 118906, 118907, 118908, 118905, 118074, 117627 | OF-22-07, 24-01, 24-02, 24-03, 24-06, 23-02, 23-01 | NGMDB lists no link |
| 46593, 106265 | RS-37, OF-17-03 | NGMDB links only its own GeMS download (Turnstile: `blocked`) |
| 115138 | OF-22-11 | NGMDB's `…mount-evans…` page is HTTP 404. The quadrangle was renamed Mount Blue Sky |
| 41277 | OF-96-01 | its own page (`…cattle-creek…-2/`); the PDF only |
| 101352, 101353, 101354 | OF-96-01, 96-02, 97-01 | the 2014 updates' DMU is in the older report (added 2026-12-11; [below](#the-dmu-in-another-document-2026-12-11)) |

### Outcome

All 93 records reach a file: 92 zips and the OF-96-01 PDF. The 28 NGMDB GeMS links remain `skipped` (`blocked`) next to them.

## Geometry

| Layout | Records | Vintage | Polygon layer | Ingest |
|---|---|---|---|---|
| GeMS file gdb (`gems`) | 39 | RS 1999–2007, OF 2016–2026 | `MapUnitPolys` | family `gems` |
| CGS legacy file gdb | 27 | OF 2001–2020 | `geology`, `GeoUnit(s)`, `GeologicUnits`, `<quad>_geology` | no family; unit column from the tagger |
| CGS legacy personal gdb (ArcReader `.mdb`) | 14 | OF 2009–2015 | `geology`, `<quad>_geology` | converted with `ogr2ogr`; no family |
| CGS legacy shapefiles | 11 | OF 2002–2013 | `geology_pcon`, `geo_poly`, `geol`, `geology` | no family; unit column from the tagger |
| Shapefiles with no CRS | 1 | OF-01-05 Georgetown | `geology.shp` | fails: `missing CRS` (below) |
| PDF only | 1 | OF-96-01 | none | skipped |

Basemap gdbs (`*_Basemap/VECTOR_*.gdb`, `ArcReader/data/cw10`, `cw20` hillshades) are already dropped by `detect_schema.inventory`.

Two ingest fixes came out of the dry runs:

- **Personal geodatabases with one name.** The 2009–2015 ArcReader packages ship several `.mdb` files with the same name, e.g. `data/cw00/Elizabeth.mdb` (the geology) next to `cw10/` and `cw20/Elizabeth.mdb` (hillshades). `_open_pgeo` converted each one to `workdir/Elizabeth_pgeo.gpkg`, so the last conversion overwrote the geology after it had been inventoried. The ingest then failed with `Layer 'geology' could not be opened`. Each conversion now gets its own directory. Fixed: OF-09-03, 12-06, 12-08 and 12-09.
- **Bedrock and surficial compilations.** OF-22-13D Delta, 22-14D Grand Junction and 22-16D Montrose each ship two GeMS gdbs of the same 30′×60′ area: `*_Bedrock.gdb` and `*_Surficial.gdb`. Between two GeMS groups, polygon count decided. Delta and Grand Junction got their surficial map, Montrose its bedrock map. `select` now prefers a family container named as surficial (`_surficial_container`), as the name hints already do for layers without a family. The bedrock half is not ingested, because a dataset holds one map. NGMDB links both halves as separate GeMS downloads.

**Georgetown (`76317`).** `geology.shp` has no `.prj`, and nothing in the zip states a projection. Its coordinates run from x −5,366 to 5,366 m and y 0 to 13,881 m: a local plane centred on the quad's south edge, the size of a 7.5′ quad. The ingester never assumes a CRS, so this one fails. It could be placed by its quad corners (39°37′30″–39°45′N, 105°37′30″–105°45′W) if someone confirms the projection.

## Descriptions

| Layout | Datasets | Codes described | ≥90% |
|---|---|---|---|
| GeMS | 39 | 882 / 882 (100%) | 39 / 39 |
| CGS legacy (tagger + PDF) | 52 | 1,262 / 1,626 (77.6%) | 23 / 50 (two are left for `--review`) |
| **All vector datasets** | 91 | 2,144 / 2,508 (85.5%) | 62 / 89 |

**GeMS.** Every GeMS gdb has a full `DescriptionOfMapUnits`, so all 39 are 100% matched and 100% described. Most also have FGDC metadata and a `*_namescheck.xlsx` that the sidecar search finds, but the DMU ranks first.

**Legacy layouts.** These carry codes, but no descriptions, in the GIS. Unit column, as the tagger picks it (`COLUMN_TIERS` already names the CGS columns):

| Vintage | Unit column |
|---|---|
| 2001–2003 | `DESCRIPTIO`, `CADTEXT`, `FMTNEW` |
| 2009–2017 | `fmt` / `FMT` |
| 2018–2019 | `Formation` / `Fmt` |

The 2018–19 codes are typed with HTML subscripts (`Qa<sub>2</sub>`). `unit_codes.parse_unit_code` now drops `<sub>`/`<sup>` tags, which took those six datasets from 45–70% to 75–94%.

Two datasets have two qualifying columns with nearly the same codes, so the tagger leaves them for `--review`:
- OF-12-06 Leadville South: `FORMATION` 63 codes vs `MAP_LABEL` 62;
- OF-11-04 Jones Hill: `Label` 41 vs `fmt` 40.

The descriptions are in each zip's PDFs: Plate 1 (the map sheet's DMU), the 2001–03 booklets, "Authors Notes", or "Unit Descriptions". `extract_pdf_dmu.py` reads zip members.

### Below 90%

| NGMDB | Map | Described | Why |
|---|---|---|---|
| 78129 | OF-02-07 Breckenridge | 0% (73 codes) | the booklet is not read at all (#6) |
| 101353, 101354, 101352 | OF-14-10 Center Mtn, 14-11 Rules Hill, 14-14 Cattle Creek | 45–50% | Plate 1 legend only partly read (#6). Cattle Creek also has glyph codes (`&e`) |
| 111957 | OF-18-05 Antero Reservoir NE | 49% | glyph codes (`$a`, `$bb`); see below |
| 104650 | OF-15-08 Lazear | 50% | `Unit Descriptions.pdf`: `Qag1a`…`Qag7` terrace subunits not read (#6) |
| 76327, 76326, 76318, 76329, 76333, 76319 | 2002–03 booklets (Monument, Hermosa, Elsmere, Fort Garland SW, Taylor Ranch, Keystone) | 67–80% | numbered subunits (`Qp1`, `Qa3-4`), `unk`, `Breccia Zone` (#6, #7) |
| 99079, 104651, 113990, 109146, 104649, 109142 | Antero Reservoir, North Delta, Mesa Lakes, Lands End, Paonia, Mack | 72–78% | glyph codes (Mesa Lakes `:g`, Lands End `$g`), `QaC_1` suffixes, Mancos members (#6) |
| 99082, 99073, 99081, 111978, 109144 | Marmot Peak, Minturn, Elbert, Gowanda, Hartsel | 79–82% | Pennsylvanian glyphs (`P*m`, `P&m`, `&me`), `wate` (sic), `gp` |
| 76328, 111952, 76316, 101037 | Cheyenne Mtn, Hells Kitchen, Pikeview, Rattlesnake Mesa | 85–89% | `Qg1l`/`Qg1u`, `:g`/`PeKoc`, `water` |

`water` / `Water` / `w` / `H2O` / `Lake` / `Ice` are polygons but not units, and they count against small maps: 1 of 13 codes is 8%.

**Age glyphs, for #6/#7.** CGS types age symbols as ASCII in two fonts. Rendered from the TTF shipped in the zips (`GIS_Data/font/aaaGeology.ttf`) and from the font subset embedded in OF-19-05 Plate 1:

| Font | `$` | `&` | `:` | `^` | `#` | `!` | `@` | `~` | `` ` `` | `/` | `_` | `=` | `|` | `{` / `}` |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `aaaGeology` (GIS labels, map face) | Pε | IP | Ph | TR | Eo | Mi | Og | Po | Ps | Pg | C | pC | Pz | Cz / Mz |
| `FGDCGeoAge` (DMU boxes, 2018–19 plates) | | | **Pε** | | | | | | | | | | | |

The embedded `FGDCGeoAge` subset only draws `:`. CGS uses that Pε symbol for Paleogene units (Green River, Wasatch, Ohio Creek), and the GIS types it three ways:
- `$` in an `aaaGeology` GIS (`$g`, Lands End);
- `:` in a GIS typed for `FGDCGeoAge` (`:g`, Mesa Lakes);
- spelt out as `Pe` (`PeKoc`, Hells Kitchen).

The DMU boxes type `:`. `unit_codes.GEOAGE_FONT_MAP` reads `:` as `Ph` (Phanerozoic), which these plates contradict. The global map is unchanged; the CGS reading is applied to CGS datasets only (below).

### Coverage follow-up (2026-12-05)

Five extractor changes, measured by dry runs on the 29 datasets that were under 90% on the live DB on 2026-12-03 (text layer only, nothing written):

- **CGS glyph convention.** `unit_codes.CGS_CODE_GLYPHS` reads `$` and `:` in a GIS code as `Pe`, `&` and `*` as `IP`. PDF text in the `aaaGeology` font is read the same way, and on CGS plates the FGDCGeoAge `:` is `Pe` (`CGS_GEOAGE_GLYPHS`). These layouts have no schema family, so `extract_pdf_dmu.PUBLISHER_GLYPHS` applies the convention by `ngmdb_item.publisher`. The stored code does not change: `$g` stays `$g`, and the plate's `Peg` resolves to it.
- **One DMU in several documents.** `run_dataset` kept only the best document. It now also takes, from the dataset's other documents, confident rows for codes the best one leaves undescribed (`fill_from_documents`). Each row's `source_locator` names its own zip member.
- **Bold heads whose age wraps.** `**Younger fan deposits (Holocene and latest**` / `**Pleistocene)—**` was cut at the second line, and its label found no entry (2001–03 booklets).
- **Labels in a second margin column** share the entry (`Qa2r`, `Qa2` beside `Qa2b`, `Qa2a`; OF-03-15).
- **Words split by PyMuPDF's gap-based spaces.** The 2014–2019 plates read as `conglom erate`, `Fo rma tio n`. The existing check compares word counts over the whole page, and the map face hides the DMU. `page_text_flags` now also measures the share of words read in pieces (`SPLIT_WORD_SHARE`).

The last one lowers the count as well as cleaning the text. On the three 2014 plates and the OF-15-09 plate the legend is a **list of unit names**. With the words split, a name such as `Lan dslide deposits (Holocen e an d Pleistocen e)` passed as a description; read correctly it is a name, and the row has no description. So part of the 86.9% reported on 2026-12-03 was split-up unit names.

| | Live, 2026-12-03 | Dry run, these changes |
|---|---|---|
| The 29 datasets: codes described | 790 / 1,097 | 851 / 1,097 |
| The 29 datasets: at ≥90% | 0 | 10 |
| All 91 vector datasets, if the other 62 are unchanged | 2,269 / 2,610 (86.9%), 62 at ≥90% | 2,330 / 2,610 (89.3%), 72 at ≥90% |

Reaching 90%: Antero Reservoir NE (39/39), Jones Hill, Hells Kitchen, Lands End, Mesa Lakes, Marmot Peak, Minturn, Taylor Ranch, Fort Garland SW, Hartsel.

**Still under 90% (19):**

| Maps | Described | Why |
|---|---|---|
| OF-14-10 Center Mountain, 14-11 Rules Hill, 14-14 Cattle Creek | 19–35% | The plate is a list of names: "The complete description of map units and references are in CGS OFR 96-02" (97-01, 96-01). Those are other publications, PDF only: `woocommerce_uploads/OF-96-02.pdf`, `OF-97-01.pdf` (page `…rules-hill-quadrangle-la-plata-colorado-2/`), `OF-96-01.pdf` (record `41277`). They are scans with an old OCR layer (`deposihl`, `Obi` for `Qbf`) and box labels that are not text; the rules read 6/20, 12/37 and 14/40 from them. |
| OF-02-07 Breckenridge | 41% | The booklet is prose with no unit list; the DMU is on the scanned plate. OCR of the plate gave no units (also Monument, Hermosa, Elsmere, Fort Garland SW, Taylor Ranch: 0–3 each). |
| OF-15-08 Lazear, 15-09 North Delta | 57%, 74% | Terrace subunits (`Qag1a`…`Qg8`) are in a table in the booklet and named only on the plate. |
| Monument, Hermosa, Elsmere, Keystone, Mack | 73–81% | Codes the documents do not describe (`Qp1`–`Qp3`, `QaC_1`–`QaC_7`), `unk` / `unknown`, `water`. |
| Gowanda, Elbert, Antero Reservoir, Pikeview, Paonia, Leadville South, Rattlesnake Mesa, Cheyenne Mountain | 80–90%, one or two codes short | `water` / `wate` / `w` is one of the missing codes on five of them. Cheyenne Mountain lists `Qg1,` / `Qg1l,` / `Qg1u` down the margin; reading that list changed a Utah box-legend result, so it is not read. |

`water`, `w`, `W`, `Ice`, `unk` and `unknown` are polygons, not units, and no document describes them. `sidecars.NON_UNIT_CODES` already leaves them out when it scores a lookup table; the `unit_join_coverage` view counts them. Leaving them out of the view would put Pikeview, Paonia, Rattlesnake Mesa and Cheyenne Mountain at 90%. That changes the metric for every publisher, so it is not done here.

**Applied to the live DB, 2026-12-05.** The rules run on the 29 datasets gave the dry-run figures exactly: 2,330 / 2,610 (89.3%), 19 datasets under 90%. `--llm auto --llm-backend claude-code` was then run on 12 of those 19 and stopped there (its $5 per-run cap, then by choice). Seven have not had it. Rules Hill and Cattle Creek did not qualify for `auto`, because their name-only plates match the codes. The rest were cut off: Pikeview, Paonia, Leadville South, Rattlesnake Mesa, Cheyenne Mountain. Harmonize (rules only), the triage rollup, `group_units.py` and `canonical_units.py` were rerun for the publisher.

| | Codes described | Datasets at ≥90% |
|---|---|---|
| After the rules | 2,330 / 2,610 (89.3%) | 72 of 91 |
| After the LLM rows (`llm_extracted`) | 2,396 / 2,610 (91.8%) | 76 of 91 |

The LLM took Lazear, North Delta, Mack and Elbert past 90%, and raised Breckenridge from 30 to 41 of 73 and Center Mountain from 7 to 14 of 20. Still under 90%: Rules Hill 19%, Cattle Creek 30%, Breckenridge 56%, Center Mountain 70%, Hermosa 81%, Elsmere 83%, Keystone 84%, Monument 87%, Gowanda 87%, Pikeview 88%, and Paonia, Antero Reservoir, Leadville South, Rattlesnake Mesa and Cheyenne Mountain at 89–90%, one code short each.

**To apply** (writes `map_unit`; the 29 dataset ids are the `unit_join_coverage` rows under 0.9 for this publisher):

```sh
uv run python rocktalk/descriptions/extract_pdf_dmu.py --no-ocr \
    --dataset-id <id> [--dataset-id <id> ...]
```

then steps 7 and 8 of the runbook below. `--no-ocr` is what the dry runs used; OCR adds nothing here and takes one to seven minutes a plate.

### The DMU in another document (2026-12-11)

**Three 2014 maps take their DMU from a 1996–97 report.** Each Plate 1 is "a slightly modified color digital update of" an older open-file report and gives only a list of unit names: "The complete description of map units and references are in …". That report is a CGS publication of its own, with its own page:

| Record | Map | Its DMU | The report |
|---|---|---|---|
| 101354 | OF-14-11 Rules Hill | OF-97-01 | a 15-page booklet, "Description of Map Units, Economic Geology, and References" |
| 101352 | OF-14-14 Cattle Creek | OF-96-01 | the 1996 map sheet (also record `41277`) |
| 101353 | OF-14-10 Center Mountain | OF-96-02 | the 1996 map sheet |

- **Curated links** (`colorado_gs.csv`, anchor text "Description of map units (OF-…)") link each record to its report's page. The catalog resolver matches the record to it by place (the series differ), and the report's PDF becomes one of the dataset's files.
- **`resolve_links.py`** never went back to a catalog page that had `catalog_match` rows. The OF-96-01 page had been resolved for `41277`, so `101352` would have got no match row and no file. A catalog page now comes back when a seed linking it has no `catalog_match` row yet. No other page on the live DB was in that state.
- **`add_curated_links.py --csv colorado_gs.csv`** applies one source's file. Without `--csv` it applies every file in `curated_links/`, other sources' as well.
- **Old OCR layers.** The reports are scans with an OCR layer from the 1990s. It reads em dashes as hyphens with no spaces (`Upper Member-Light-yellow`) and `Q` as `O` (`Ols`), so the rules pair few box labels: 12, 14 and 6 units. The LLM pass reads 34 of 37, 39 of 40 and 18 of 20. The descriptions keep that layer's OCR errors ("Eagle Villley", "sillstone"). A fresh Tesseract OCR reads the text better but the labels worse (Center Mountain 14 of 20, Cattle Creek 38 of 40), so the extractor keeps the text layer.

**The LLM reads the runner-up too** (`extract_pdf_dmu.llm_runner_up`). The LLM reads the best document by the rules' score, and on Center Mountain that is the plate (7 units against OF-96-02's 6), which gives 14 with the LLM. Now, when a dataset is still under 90% after its best document, the LLM also reads the next document that is a DMU itself (`FILL_MIN_ROWS` described units), and the better of the two becomes the best document. OF-96-02 then gives 18 units, and the plate fills `Kwf`. This holds for every publisher's `--llm` runs: one request more, and only for a dataset still under 90%.

**Breckenridge** gains the most from it. Its plate is an image; OCR'd, it reads cleanly, but the rules pair only 8 units because the box labels are not read. The booklet's text (30 units by the rules, 41 with the LLM) is the best document. The plate is now the runner-up, and the LLM reads 70 of its 73 codes off it. Most of these rows (57) are under the review threshold: the model matched each code to the unit's name, as no label is printed in the text. A spot check of 20 found the pairs right (`Jm` Morrison, `Qtp1`–`Qtp3` Pinedale tills, `Qr`/`Qra` rock glaciers, `mw` mine waste).

**Applied to the live DB, 2026-12-11:**
1. `add_curated_links.py --csv colorado_gs.csv`.
2. `resolve_links.py --url-regex` for the three report pages: 101352–101354 `matched` by `place`, two new files.
3. `download_worker.py --url-regex 'woocommerce_uploads/OF-9[67]-0[12]\.pdf$'`.
4. `extract_pdf_dmu.py --no-ocr --llm auto --llm-backend claude-code` on Rules Hill, Cattle Creek and Center Mountain, then `uv run --group ocr … --llm auto --llm-backend claude-code` (OCR allowed) on Breckenridge.
5. `harmonize_units.py run --dataset-id` for each, rules and then `--llm --needs-llm --llm-backend claude-code`.
6. For the publisher: the triage rollup, `group_units`, `canonical_units` and `borrow_descriptions`.

| | Codes described | Datasets at ≥90% |
|---|---|---|
| 2026-12-05 | 2,396 / 2,610 (91.8%) | 76 of 91 |
| 2026-12-11 | 2,485 / 2,610 (95.2%) | 80 of 91 |

Rules Hill went from 7 to 34 of 37, Cattle Creek from 12 to 39 of 40, Center Mountain from 14 to 19 of 20, and Breckenridge from 41 to 70 of 73. A dry run of `--llm auto` on the five that had not had it (Pikeview, Paonia, Leadville South, Rattlesnake Mesa, Cheyenne Mountain) found no new units, so they were not rerun.

**Still under 90% (11):**

| Map | Described | Not described |
|---|---|---|
| Hermosa | 30 / 37 | `PPhm`, `Qaf`, `Qti`, `Qty`, `Unk`, `unk`, `water` |
| Elsmere | 25 / 30 | `Oay1` (an `O` for `Q` in the GIS), `Qa1`, `Qes`, `unk`, `water` |
| Keystone | 52 / 62 | `Kh`, `Qa`, `Qpc`, `T`, `Tpqm`, `Tr`, `Xfp`, `dg`, `unknown`, `water` |
| Monument | 26 / 30 | `Q`, `Qti`, `unk`, `water` |
| Gowanda | 13 / 15 | `gp`, `water` |
| Pikeview | 30 / 34 | `QesTKda2`, `Qt31`, `Qt3u`, `water` |
| Paonia | 31 / 35 | `Qan1b`, `Qan2`, `Ti_wall`, `water` |
| Rattlesnake Mesa | 25 / 28 | `Kwfc`, `Qaw`, `water` |
| Antero Reservoir | 39 / 44 | `DOu`, `MDu`, `Ttca`, `g`, `s` |
| Leadville South | 55 / 62 | `Qdfy`, `Qfp`, `Ql`, `Qoy`, `Qpbty`, `Qpf`, `Qsly` |
| Cheyenne Mountain | 35 / 39 | `Qg1l`, `Qg2l`, `Qg2u`, `water` |

None of their documents describe these codes. Hermosa, Elsmere and Monument have image plates too. OCR'd, they gave the rules 0 to 3 units on 2026-12-03, too few to be a runner-up, so the LLM has not read them. Leaving `water`, `unk`, `Unk` and `unknown` out of the `unit_join_coverage` view would put Paonia, Cheyenne Mountain, Pikeview, Rattlesnake Mesa, Monument and Gowanda at 90% or more (86 of 91). That changes the metric for every publisher, so it is left for a decision.

### Provenance

- GeMS rows: `description_source = 'gems_dmu'`, with `source_locator` set by `read_dmu` (as for every GeMS source).
- PDF rows: `pdf_text`, with the zip member and page in `source_locator`.

## Acceptance

- **Records:** 93/93 reach a downloaded file once the curated links and the catalog resolver are applied (target ≥95%). 92 are zips; 41277 is a PDF-only publication.
- **Vector datasets** (2026-11-21 dry runs; for the current figures see [Coverage follow-up](#coverage-follow-up-2026-12-05) and [The DMU in another document](#the-dmu-in-another-document-2026-12-11): 80 of 91 at ≥90%, 95.2% of codes)**:** 62 of 89 with unit codes are ≥90% described. All 39 GeMS are. 23 of the 50 tagged legacy datasets are. Pooled, 85.5% of codes are described. **The target is not met for the legacy layouts.** The gap is PDF extraction (#6) and code normalisation (#7), detailed above. OCR was not tried, and `--llm auto` was not run.
- **Provenance:** every row the pipeline writes for these datasets has `description_source` and `source_locator`.

## Applying to the live DB

Every step writes to the live DB. Scope each one to CGS rows.

1. `uv run python rocktalk/links/add_curated_links.py --csv colorado_gs.csv` adds the 14 curated links (the last three since 2026-12-11).
2. Re-resolve the CGS pages through the catalog resolver:
   ```sh
   uv run python rocktalk/links/resolve_links.py --rerun-resolver colorado_gs \
       --url-regex 'coloradogeologicalsurvey\.org/publications/|doi\.org/10\.58783/'
   ```
   This writes a `catalog_match` row for every linking record (`41277` is `unmatched` on the Rules Hill page). It gives `colorado_gs` files their `catalog_key`, resolves Montezuma and La Plata Mountains through the media library, and resolves the new curated pages. Then check:
   ```sql
   SELECT count(*) FROM filereference WHERE resolver = 'colorado_gs' AND catalog_key IS NULL;  -- 0
   SELECT status, method, count(*) FROM catalog_match WHERE resolver = 'colorado_gs' GROUP BY 1, 2;
   ```
3. Download: `uv run python rocktalk/ingest/download_worker.py --publisher 'Colorado Geological Survey'`, then `backfill_datasets.py`.
4. Ingest. Process pending datasets with `ingest_features.py --publisher 'Colorado Geological Survey'`. Then re-ingest, with `--reingest --dataset-id …`, the CGS datasets that already have features:
   - `41277`, which must lose the Rules Hill map;
   - the four personal-gdb packages;
   - the three compilations;
   - the six `<sub>` datasets (their codes normalise differently now).

   Simplest is to re-ingest every CGS dataset:
   ```sql
   SELECT d.id FROM dataset d JOIN ngmdb_item i
       ON d.source_page_id = (SELECT id FROM page WHERE url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm')
    WHERE i.publisher = 'Colorado Geological Survey' AND d.source_layer IS NULL;
   ```
5. Run `tag_unit_columns.py`, then `--review` for Leadville South (`MAP_LABEL`) and Jones Hill (`fmt`).
6. Run `extract_pdf_dmu.py --needs-descriptions --publisher 'Colorado Geological Survey'` (OCR is optional; the plates have text).
7. Run `harmonize_units.py run --dataset-id <id>` for each dataset with new rows. Then `triage_status.py rollup --publisher 'Colorado Geological Survey'` and `unit_coverage.py`.
8. Rebuild the unit groups (#220, `docs/unit_groups.md`): `group_units.py run --publisher 'Colorado Geological Survey'`, then `canonical_units.py run --publisher 'Colorado Geological Survey'` (#221).
