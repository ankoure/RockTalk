# Source: Oklahoma Geological Survey (issue #24)

81 NGMDB records, all Oklahoma Geologic Quadrangle (OGQ) maps. 76 link the OGS home page (`ou.edu/ogs`) or the shared OGQ catalog page (`ou.edu/ogs/maps/ogq`); 5 link a single PDF.

## Downloads (#9)

`www.ou.edu/ogs/maps/ogq` lists every OGQ number with its files: `OGQ-NN GIS` (a zip), `OGQ-NN Color` (the map sheet) and, for older maps, `BW` scans. `rocktalk/rocktalk/parsers/ogs.py` reads it; `rocktalk/rocktalk/resolvers/ogs.py` has two resolvers:

- `OgsOgqCatalogResolver` (both the home page and the catalog URL): matches each record to its entry by series number (`ngmdb_item.series`), checked against the quad name and size in the title. When the two disagree it goes by the title: NGMDB swaps OGQ-61 and OGQ-62. It emits the GIS zip and the colour PDF; BW scans only when there is no colour PDF.
- `OgsOgqFileResolver` (a direct OGQ file link): keeps the linked file and adds the entry's GIS zip (OGQ-98, 104, 105).

Migration 005 joins catalog files to records on `(resolver, catalog_key)`, so both catalog URLs reach every matched record.

**Result:** 81 of 81 records downloaded. The live catalog page was unchanged on 2026-11-21 (byte-identical to `tests/fixtures/ogs_ogq.html`).

## Geometry (#4)

78 datasets are ingested. OGQ-72, 99 and 100 publish only a PDF and are `skipped`.

- **10 GeMS releases** (OGQ-91 and later): `MapUnitPolys` and the GeMS DMU, fully described.
- **49 releases with one shapefile per map unit** (`Qal.shp`, `Qtg1.shp`, `Pgr_polygon.shp`, `Water.shp`; the same inside OGQ-83's `.mdb`): `detect_schema.unit_layers()` reads the group as one layer, with the layer name as `MapUnit` (#128).
- **The other 19** have a unit column of their own (`MUAbbv`, `Abbv`, `Symbol`, `FM_SYMBOL`, `UnitSymbol`, `Unit_Abbreviation`), tagged by `tag_unit_columns.py` (#114, #155).

OGQ-88's `MUAbbv` holds one value typed on two lines, `Xbr\r\nXbr`. `unit_codes` now reads it as `Xbr`.

## Descriptions (#6)

Except for the GeMS releases and OGQ-74 (FGDC metadata), the descriptions exist only in the colour map sheet. `extract_pdf_dmu.py` reads them; most sheets are box legends. OGS-specific layouts, and how the extractor reads them:

| Layout | Example | Handling |
|---|---|---|
| Box labels drawn as glyph outlines, no text | OGQ-54 `Qal`, `Qtg₄` | OCR of the label's paths alone; subscripts read separately (#162) |
| All-caps run-in heads, `NAME (Age)–text`, the dash a block of its own | most sheets | `_caps_head`; names may join units with `&` (`SYLVAN SHALE & VIOLA GROUP`), be misspelt (`ARBUCKLE GROUP, undifferentated`), have a kerning gap (`Mc LISH`) or a map label before the dash (`… UNDIFFERENTIATED (IPaw)—`) |
| Pennsylvanian glyph printed `IP`, typed `P` in the GIS | `IPnb` → `Pnb`, `IPMsg` → `PMsg` | `penn_p` |
| Triassic glyph printed `TR` (a T with a small R), typed `T` in the GIS | OGQ-36 `TRtr` → `Ttr` | `triassic_t`, only when the GIS types no `TR` code itself |
| Cambrian bar typed as `_` over the C, a text piece of its own | OGQ-63 `Ꞓgc` | dropped from the box label |
| Label in two text blocks on one baseline, the second a hair higher | OGQ-70 `IP` + `og` | box label pieces read left to right |
| Label printed twice (a shadow) | OGQ-56 `af` | one label |
| Numbered informal units in a formation's entry | OGQ-76 `Unit 2 (IPcv2):` | `_numbered_units` (#162) |
| Members described in a formation's entry, code in brackets | OGQ-57/64/67/68 `Chelsea Sandstone (IPsnc; c; c,t): …`; OGQ-81 `The Purcell Sandstone Member (Phyp) consists of …`; OGQ-88 `The Atoka Formation (IPat) … The Wapanucka Formation (IPw) …` | `_mentioned_members`: a run-in head takes its paragraph, a sentence mention its sentence, units described in turn the sentences up to the next |
| An informal unit named mid-sentence, its age glyph lost from the text layer, its own text later in the entry | OGQ-75/87 Nowata Formation: `… interval termed the Nowata flagstones (IPnwf).` reads `( nwf)`; the unit's text starts at `The Nowata flagstone interval is …` | `_TERMED_MEMBER_RE`: a bracket opening with a space before a lower-case label names the one feature code with that tail (`Pnwf`). `_termed_text` takes the sentences from the first one opening with the unit's name up to one about the whole formation (`Further to the south, the shales of the Nowata Formation …`) |
| Composite boxes: a formation's box with an inset for a member | OGQ-60 `Pbl` with `Pbv`/`Pbe`; OGQ-77A `Pm` with `Pv` | the box's own label is the one outside the inset; the members' own caps heads (named in the formation's text as `Elm Fork Member (Pbe)`), or `VERDEN SANDSTONE lentil (mapped as Pv)—…`, describe them |
| Units with entries but no boxes after the last box: subsurface-only formations, then References | OGQ-80, 83, 84, 85 | a box's text stops at a flush caps head that is not a member, bed, etc. of its unit, and at a References heading |
| Boxes the GIS doesn't map run text-pass entries together | OGQ-88: `Qal` took every Cretaceous entry, `Kan` the Stillwater Formation | on a tie, the box legend wins when a text-pass description runs into another entry's head (`_runs_on`) |
| Correlation-chart stage names stacked over a box | OGQ-63 `Blackriverian`, OGQ-88 `Llandeilo-Ashgillian` | not names; the entry's caps head is |

### Results (local run, 2026-11-21)

These figures come from a local run, not the live DB. Every GIS zip and colour PDF was downloaded from the catalog. Each zip went through `ingest_local`, with `tag_unit_columns.choose_unit_column` for datasets without a family. Each sheet went through `extract_file`, using the codes from the features. Coverage was computed with `unit_coverage.compute_coverage`. The run covers the 67 non-GeMS datasets apart from OGQ-74, which fails the local CRS check but is fully described live (FGDC metadata).

| | Before this change | After |
|---|---|---|
| Codes described | 655 / 714 (91.7%) | **678 / 714 (95.0%)** |
| Excluding Water | 655 / 684 (95.8%) | **678 / 684 (99.1%)** |
| Datasets ≥ 90% | 38 / 67 | **47 / 67** |
| Datasets ≥ 90%, excluding Water | 54 / 67 | **64 / 67** |

Before this change, the live DB had 862 of 920 codes described across the 78 ingested datasets, and 50 datasets at ≥ 90%. Re-running the extractor there should add about the same 23 codes, and `unit_coverage.py --refresh` merges OGQ-88's `Xbr Xbr` into `Xbr` (see `docs/next_steps.md`).

Beyond coverage, the descriptions are cleaner. 25 units' texts no longer run into the next entry, the subsurface-only units or the References. Composite-box members no longer carry their formation's text: OGQ-44/59/60 `Pbv`, OGQ-77A `Pv`. OGQ-58's `Qcs` no longer has the terrace gravel's text. And the run-in heads now land in the name and age fields, out of the description.

### Live DB (2026-12-07)

The 68 non-GeMS datasets were re-extracted from main on 2026-12-03 (#172). On 2026-12-07 these five were re-extracted again, from the Nowata flagstones change, with `extract_pdf_dmu.py --llm off --dataset-id …`:
- Tulsa (OGQ-87) and Bixby (OGQ-75), which gain `Pnwf`;
- the three PDF-only sheets, Leonard (OGQ-72), Oklahoma City North (OGQ-99) and South (OGQ-100). Their rows dated from the rules-only `--all` gap run of 2026-11-19/20, before #162. Leonard's names had been `CORRELATION OF MAP UNITS`, `PLEISTOCENE` and `DESMOINESIAN`, with the caps heads left in the descriptions.

After the extraction:
- each dataset was harmonised (`harmonize_units.py run --redo --dataset-id`, rules only, one id per run);
- `group_units.py`, `canonical_units.py` and `borrow_descriptions.py` were rerun with `--publisher 'Oklahoma Geological Survey'`.

The rows the run replaced are backed up in `review/backups/ogs_map_unit_2026-12-07.json` (gitignored).

A local run of the 67 non-GeMS sheets, main against the change, differs only in OGQ-75's and OGQ-87's `Pnwf`. Across the live corpus, the two `Nowata flagstones` rows are the only stored descriptions where the new rule names an undescribed code (468 candidate rows in 245 datasets checked).

**Coverage** (`feature_unit_match`, all 78 ingested OGS datasets)

| | 2026-12-03 | 2026-12-07 |
|---|---|---|
| Codes described | 884 / 920 | **886 / 920 (96.3%)** |
| Not counting water (`Water`, `Wa`) | 878 / 884 | **880 / 884 (99.5%)** |
| Datasets ≥ 90% | 58 | **59** |
| Datasets ≥ 90%, not counting water | 75 | **76** |

Two more codes show a neighbour's text through #224's seam borrowing: OGQ-85 `Pnwf` from Tulsa's, and OGQ-87 `Qtg` from Keystone Lake's. Borrowed text does not count toward these figures. The map tiles were not rebuilt, and no data release was published.

### Still undescribed

- **Water** (30 codes: 28 `Water`, 2 `Wa`; one per dataset that maps water). None of the OGQ legends describes water. 17 of the 19 datasets under 90% would be at ≥ 90% without it. Alva is one of them (14/16, or 14/15 not counting water); the others are 7.5′ quads with 4 to 9 codes, so one undescribed code puts them under 90%. The coverage metric counts water as a unit code, as it does for every source (Nebraska CSD and GRI misses are mostly water too); `sidecars.NON_UNIT_CODES` already treats water as a non-unit for sidecar coverage.
- **OGQ-85 `Pnwf`** (Jenks): the sheet names the Nowata flagstones (`termed the Nowata flagstones.`) with no code, so nothing on the sheet ties the text to `Pnwf`. Its polygons meet Tulsa's `Pnwf` along 1.7 km of the shared edge, and the API shows Tulsa's text for it, labelled as a neighbour's.
- **OGQ-87 `Pstm`, `Qtg`** (Tulsa): GIS codes with no legend entry. Nothing on the sheet is `Pstm`; its three labels sit on the map face at the north edge. The legend's terrace unit is `Qtgo`, and the GIS types it `Qtg`: the seam match pairs Tulsa's `Qtg` with Jenks's `Qtgo`. A rule pairing a GIS code with a legend label one letter longer would also pair `Qa` with `Qao` (alluvium and older alluvium), so it is not made.
- **OGQ-42 `af`** (Alva): in the correlation chart only. The Description of Map Units has no artificial-fill entry.
- **Leonard (OGQ-72)**, PDF-only: `IPlb/IPwt` keeps its head `LABETTE / WETUMKA FORMATION (…) —` in the description, because `_caps_head` does not read a name with ` / `. The text of `IPsn` starts mid-entry.

So 2 datasets stay under 90% for reasons other than water: OGQ-87 Tulsa (9/11) and OGQ-85 Jenks (8/9, with `Pnwf` borrowed).
