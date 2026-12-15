# Montana BMG (mbmg.mtech.edu): 60 records (#26)

Publisher: Montana Bureau of Mines and Geology. Resolver: #77 (2026-11-17). Report-PDF descriptions: #139 (2026-11-19). Report label variants: 2026-11-21. Heads set apart from their text: 2026-12-05. Ages under the wrong heading, and description borrowing re-run: 2026-12-11.

## Summary

**Archetype B.** NGMDB links MBMG catalog pages. The GIS has unit codes but no unit text: `MapUnitDesc` is empty in every `*_legacy.gdb`, and the ArcInfo `contacts` coverages have only `MBMG_CODE`. The descriptions are in the report PDF. Only the 21 GeMS bundles carry a DMU table.

| Outcome | Records |
|---|---|
| Downloaded: vector package and/or report PDF | **58 / 60** |
| `dead_link`: OF 581 (NGMDB 94169), superseded by MBMG 632/633; its zip is a soft 404 | 1 |
| `no_files`: OF 469 (NGMDB 96534), "Superseded by MBMG 648" | 1 |
| Vector datasets | 53: 21 `gems`, 13 `mbmg`, 19 `mbmg_arcinfo` |
| Report or map PDF only (no GIS) | 5: OF-497, GM 72, GM 111, GM 112, GM 113 |

Live on 2026-11-19, 1,566 of 1,861 feature codes were described (84.1%), and 33 of the 53 vector datasets were at ≥90%. The label fixes below add 78 codes in an offline run (see Results). If those carry over, the live figures become about 1,644 / 1,861 (88.3%) and 39 of 53.

## Links and files

- **Catalog pages:** `mbmgcat/public/ListCitation.asp?pub_id=<n>&`, plus one DOI under MBMG's prefix (`doi.org/10.59691/YCPK3112`, DM-2) that redirects to one. `MbmgResolver` reads the page's `FileDirector.asp?fn=<n>&` links. They have no extension, and each one 302s to the real file under `FileShare/`.
- **Link roles**, from the link text: GIS Data Bundle > ArcInfo Digital Data > ArcGIS Map Package for the vector, and report / text / pamphlet for the documents. If there's no report, map sheets are taken instead. TIFF, KMZ, appendix and web-application links are skipped.
- **MBMG quirks:**
  - Soft 404s: HTTP 200 with an HTML body.
  - `Missing.asp` redirects.
  - The retired `ftp://sun2.mtech.edu/pub/geology/`, which is rewritten to `https://mbmg.mtech.edu/FileShare/geology/`.
  - Connect timeouts on about 1 in 6 connections; the session retries them.

## Schema families

- `gems` (21, `*_DataBundle.zip`): GeMS DMU, already described.
- `mbmg` (13, `MBMG4xx_<Quad>.zip`): `<quad>_legacy.gdb` + a `Shapefile/` copy truncated to 10-character column names. The gdb is read. Codes are typed in GeoAge (`*Ma` = IPMa, `_s` = Cs, `^` = TR).
- `mbmg_arcinfo` (19, `<quad>_<scale>k.zip`): the `contacts` coverage/e00, keyed by `MBMG_CODE`. Codes use MBMG's own stand-ins: `&` Pennsylvanian, `^` **Cambrian**, `@` Triassic. `geol_regions` (mine, clinker and alteration overlays) is never the map-unit layer.

## Descriptions

`extract_pdf_dmu.py` reads the report's DMU (`pdf_text`). It matches the printed codes to the feature codes through the family's glyphs. MBMG reports print their labels in ways the GIS codes don't, and each variant below lost every unit printed that way:

| Report prints | GIS code | Reports | Fix |
|---|---|---|---|
| `Єh`, `pЄgg`, `OЄs`: Cyrillic Ukrainian Ie (U+0404) for the Cambrian symbol | `^h` (ArcInfo), `_h` (gdb) | OF 450, 480, 524, 537, 543, 579, 587 | `unit_codes`: `Є` → C |
| `€s`, `€sm`: the euro sign for the Cambrian symbol | `_s`, `_sm` | OF 483 | `unit_codes`: `€` → C |
| `^rl`: a plain-font caret for the Cambrian (MBMG's ArcInfo convention) | `_rl` | OF 593 | Read as Cambrian when only that reading is a feature code. OF 490's `^td` stays Triassic |
| `Tmva*`, `Tcar**`: footnote marks ("brought in from an adjacent quadrangle", "age from fossils") | `Tmva`, `Tcar` | OF 529, 537 | Marks stripped from labels |
| `Qat 1 Alluvial terrace deposit, youngest - ...`: the subscript set off by a space | `Qat1` | OF 271, 506, 509 | Joined when the result is a feature code |
| `P IP Ms`, `JTR s`: kerning splits a label into three parts | `P&Ms`, `J@s` | OF 524, 537, 543, 561 | Up to three parts when there is a code list |
| `Js  Jurassic sedimentary rocks, undivided—Includes Morrison, Swift, Rierdon, and Sawtooth Formations.` | `Js` | OF 524, 537, 543, 561 | Short text under a head labelled by a feature code. It must close like a sentence or start "Includes". A group heading under a name-only head ("Cretaceous igneous rocks") is not text |
| `SEDIMENTARY ROCKS OF ... FORMATIONS,` / `UNDIVIDED (CAMBRIAN)`: a caps name over two rows | | OF 483 | The name runs on to its age |

Two more guards came out of reading every new row:
- A name and its age with no text ("Andesite and basalt (Oligocene and Eocene)") is never a description.
- A 7-word fragment cut at a page break (OF 537 `Tdc`) stays out.

## Heads set apart from their text (2026-12-05)

Some MBMG reports set a unit's head on rows of its own and its text in a paragraph below. Three layouts lost units that way:

| Report prints | Was read as | Now |
|---|---|---|
| OF 529: `Kmdt  Muddy Sandstone and Thermopolis Formation, undivided ...`, then a paragraph per member: `Muddy Sandstone: Thin-to medium-bedded ...`, `Thermopolis Formation: ...` | The head's name ran on to the first member's separator (`... 2000) Muddy Sandstone`). `Kmdt` took that paragraph, and the member got no row | The name stops at the paragraph gap. The first member is a row of its own (`member_name`) when the GIS names one unit so: `Kmd`, `IPq`, `MDt`, `Cw`. The composite keeps the paragraph, with the member's name in front |
| OF 271: `Qgo1  Glacial outwash gravel` / `Qat4  Alluvial terrace deposit` / `Qaf5  Alluvial fan deposit, oldest`, then one paragraph for all three | Only the last head got the text, and its name ran on into the first sentence | Heads stacked one line apart over a paragraph share it (`stacked`): `Qat1`-`Qat4`, `Qgo1`-`Qgo3`. A head that carries its own text is a member of the head above, not its equal (OF 586 `Tca` over `Tcau`), and takes nothing |
| OF 481: `Amt  Archean metamorphic rocks, undivided` / `For more detailed mapping of these units, refer to Vuke and others (2002).` | The pointer was `Amt`'s description | One sentence that only cites another report is not a description. OF 490 `Obg` ("See Skipp (1984).") was already out |

Also: OF 543 `Tfet` no longer takes the sentence "Landslide deposits labeled Qls (Tfet) ... are composed of ...". A bracket after another unit's label qualifies that label.

Offline, the same way as the 2026-11-21 run (report PDFs from mbmg.mtech.edu, codes from the live `feature_unit_codes`, `--no-ocr`), against `main` at 470c19d:

| | Before | After |
|---|---|---|
| Codes described, 32 non-GeMS datasets | 1,111 / 1,344 | **1,120 / 1,344 (83.3%)** |
| OF 271 Deer Lodge 48k | 41 / 52 | **48 / 52**, now over 90% |
| OF 529 Ennis | 97 / 122 | 101 / 122 |
| OF 481 W Gallatin | 16 / 20 | 15 / 20 (`Amt`'s pointer) |
| OF 543 Central Madison | 38 / 51 | 37 / 51 (`Tfet`) |

11 codes gained and 2 wrong rows removed. Six composites in OF 529 and OF 593 and six fans in OF 271 keep their code but get a cleaner name and text. No other dataset changes.

Live, 2026-12-05. All 32 non-GeMS datasets were re-extracted (`--no-ocr`) and harmonised; all came back `done`.

| 53 vector datasets | Before | After |
|---|---|---|
| Codes described | 1,634 / 1,874 (87.2%) | **1,653 / 1,874 (88.2%)** |
| Datasets at ≥90% | 38 | **40** |

- OF 271: 41 → 48 / 52, and OF 529: +`Kmd`, `IPq`, `MDt`, `Cw` (104 / 122).
- OF 506 Upper Clark Fork: 41 → 52 / 55. Its `pdf_text` rows predated the #133 re-ingest, which added 11 codes.
- OF 481 `Amt` and OF 543 `Tfet` lost their wrong rows.
- The "before" count of datasets at ≥90% is 38, not the 39 reported on 2026-11-21: the #133 re-ingest had dropped OF 506 below 90%.

Looked at and left:
- OF 585: the report drops the age glyph from its labels (`d` for `@d`, `Msr` for `&Msr`, `Mqs` for `&Mqs`, `D   mr` for `D^mr`). Reading them would give 73 / 85, still under 90%.
- OF 480: `Kco`, `Kf`, `Km` and `Ktf` are run-in members of `Kcf`/`Kmfr` ("Cody Shale: ... Frontier Formation: ..."). The ArcInfo GIS has no unit names, so only the code's letters tie `Kco` to "Cody Shale".
- OF 529 `Mm`: a group head whose two members are on either side of a page break.
- OF 271 `Qal`: the report prints it `Qa1`.
- OF 511: its name-only composites have no member paragraphs, and the report's Sedan members (`Kseu`, `Ksel`) are not the GIS's (`Ksle`, `Ksls`, `Ksms`, `Ksmu`).

## Ages under the wrong heading (2026-12-11)

A unit whose head prints no age took the nearest age heading above it, and in MBMG reports that is often not the unit's section. The harmoniser trusts the age field over the code, so the served age was wrong:

| Report | Unit | Age it took |
|---|---|---|
| OF 537 Lower Jefferson | `Js`, `Ks`, `MDs`, `Єs`, ... (bedrock) | "Oligocene: Arikareean; North of Jefferson River--Late Eocene" |
| Melstone 30x60 | `Kbf` Belle Fourche, `Kca` Carlile, `Kgr` Greenhorn | "Fort Union Formation (Paleocene)" |
| OF 561 Radersburg | `Js`, `Ks`, `MDs`, `Ms` | "Proterozoic" |
| Belt 30x60 | `Je`, `Jsw`, `Kac`, `Ket` | "Precambrian" |
| Ennis 30x60 | `Qaf`, `Qc`, `Qfp`, `Qrg`, `Qta` | "TERTIARY" |
| Lower Seymour Lake 7.5' (GeMS, but its DMU rows are the PDF's) | every Q and T unit | "PROTEROZOIC" |

`extract_pdf_dmu.py` now settles every row's age last:
- The head's own age wins, past notes that close the head. "Alluvial fan deposits (Holocene and upper Pleistocene) (Qf of Kellogg and Williams, 2000)*" (OF 529) is Holocene and upper Pleistocene. Only the closing parenthetical was read before.
- A heading age is dropped when the unit's name names another period or epoch ("Mississippian sedimentary rock" under "Proterozoic"). It is also dropped when the printed code's symbols reliably give another age: one of Q, T, K, J, TR, Z, IP/PP and the like, or adjacent periods youngest first (`MDs`, `PIPm`). The harmoniser then reads the name or the code.

The guards came from replaying the rule on all 20,350 stored PDF rows, corpus-wide (read-only):
- MBMG's `^s` and `Єs` give no prior: the caret is Cambrian here.
- NPS `PNm` is Pennsylvanian, not Permian + Neogene.
- Vermont's surficial `T` and `KT` are symbols alone.
- "where no till is present" (ISGS) is not an age.

On a re-extract, 2,626 of the 20,350 rows would change: 2,072 take their head's own age (573 of them move interval), and 554 drop a heading. The 554 drops were read through by hand. One wrong case is known: KGS `No` "Ogallala Formation and undifferentiated overlying [Quaternary] deposits" loses "Neogene System". Counting touching intervals as agreeing would keep it, but would lose about 15 right drops.

Live, 2026-12-11:
- The 32 non-GeMS datasets and Lower Seymour Lake were re-extracted (`--no-ocr`) and harmonised (`--redo`); all came back `done`.
- A dry run against the live rows first showed that only ages would change.
- 105 `pdf_text` rows changed `age_text`. No name, description or GeoMaterial changed, and no code gained or lost a description.
- PDF rows whose harmonised age contradicts their code went from 57 to 6:
  - OF 585 `Ym1`-`Ym4` under "(Cambrian)": a single Y is not a reliable symbol.
  - Belt `Je`: the harmoniser takes "(Pennsylvanian and Mississippian)" from inside its description.
  - Ramsay `M` "Modified (Holocene)", which is right.

**Upkeep the 12-05 run skipped.** A re-extract deletes and rewrites a dataset's PDF rows. That sets `unit_group.canonical_map_unit_id` to NULL (115 of the 234 groups with an MBMG member were NULL) and drops any borrow that pointed at them. `group_units`, `canonical_units` and `borrow_descriptions` were rerun for the publisher:
- 0 groups with a NULL canonical row;
- borrowed codes 5 → **20** (16 by group, 4 across a seam). All 20 were read: each is the same unit (Taft Hill Member, Coberly Formation, Sixmile Creek Formation, Dunbar Creek Formation, ...).

| 53 vector datasets | Before | After |
|---|---|---|
| Codes described on their own sheet | 1,653 / 1,874 (88.2%) | 1,653 / 1,874 (88.2%) |
| With borrowed descriptions | 1,658 (88.5%) | **1,673 (89.3%)** |
| Datasets at ≥90% (either count) | 40 | 40 |

## Results (offline, 2026-11-21)

The live DB was not reachable from the session. Instead, every file of the 32 non-GeMS vector datasets was fetched from mbmg.mtech.edu (407 MB, no S3 egress). Each dataset was run the way `run_dataset` runs it:
- the ingester's `detect_schema` selection, with the family's unit column, gives the codes;
- every report PDF and zip-member PDF is tried with `--no-ocr`;
- the best document is kept by `_score`.

The baseline is `main` at 862e2cc.

| | Before | After |
|---|---|---|
| Codes described, 32 non-GeMS datasets | 1,033 / 1,344 (76.9%) | **1,111 / 1,344 (82.7%)** |
| Non-GeMS datasets at ≥90% | 11 | **18** |
| Codes lost | | 0 |

The offline baseline is 16 codes below the live non-GeMS count (1,049). The live run picked documents and OCR its own way.

**What is left: 233 codes.**
- **143 are in no MBMG text at all.** Examples: the bedrock of basin maps (OF 505, 561), units brought in from adjacent quadrangles (OF 483, 529, 593), and water/`blank`/`sg`.
- **3 are in the correlation chart only.**
- **87 are printed in the DMU, but:**
  - Most are name-only heads: OF 503 lists names only (18); there are 13 caps heads with no text on OF 537 and 10 on OF 543; and name-only composites on OF 511.
  - OF 271 gives several codes one shared paragraph (`Qgo1`, `Qat4` and `Qaf5` under one text).
  - OF 480 describes `Kco`, `Kf`, `Km` and `Ktf` only inside `Kcf`/`Kmfr`.
  - OF 585 sets its age symbols in a `Helvgeo` font that extracts as spaces (`D   mr` for `D^mr`).

Even if all 87 were read, the non-GeMS ceiling is 1,198 / 1,344 (89.1%). That makes the #26 target of ≥90% overall about 92% at best. An LLM pass (`--llm auto`) could add the shared paragraphs and the sub-units, but not text that doesn't exist.

## Per dataset (non-GeMS vector, offline)

| NGMDB id | Series | Family | Described before → after / codes | What is left |
|---|---|---|---|---|
| 96529 | OF 271 Deer Lodge 48k | arcinfo | 39 → 41 / 52 | Qat1-4, Qgo1-3 share paragraphs; Kb, Qal, Tmii not in the report |
| 96533, 113045, 113046 | OF 441A/B/C Bitterroot | arcinfo | 21 → 21 / 21 (each) | |
| 52113 | OF 450 Belt | mbmg | 75 → 75 / 81 | Ke, Ktcm, Qab, Qg, Tqmp not in the report; Tg chart only |
| 59549 | OF 477 Terry | mbmg | 9 → 9 / 9 | |
| 59551 | OF 480 Paradise Valley | arcinfo | 62 → 63 / 69 | Kco, Kf, Km, Ktf only inside Kcf/Kmfr; &Mqa name only; &Mpa printed PMpa |
| 59552 | OF 481 W Gallatin | arcinfo | 16 → 16 / 20 | Mzs, Pzs, Ybe name only |
| 59554 | OF 483 Philipsburg | mbmg | 66 → 72 / 94 | 21 codes not in the report |
| 76983 | OF 485 Angela | mbmg | 15 → 15 / 16 | Qac not in the report |
| 76984 | OF 486 Hysham | mbmg | 13 → 13 / 13 | |
| 76987 | OF 490 Dubois | mbmg | 34 → 35 / 40 | Obg "See Skipp (1984)."; XAg name only; 3 not in the report |
| 76992 | OF 498 Fort Peck Lake E | mbmg | 14 → 14 / 16 | W, af |
| 76993 | OF 499 Fort Peck Lake W | mbmg | 12 → 12 / 13 | W |
| 76997 | OF 503 Ringling East | arcinfo | 3 → 3 / 21 | DMU lists names only |
| 76998 | OF 505 Jefferson Valley | arcinfo | 20 → 20 / 56 | 36 bedrock codes not in the report |
| 76999 | OF 506 Upper Clark Fork | arcinfo | 46 → 52 / 55 | m (Mazama ash), sg, ^s |
| 77000 | OF 509 Grant-Kohrs | arcinfo | 24 → 29 / 30 | sg |
| 77001 | OF 511 Ringling | mbmg | 68 → 68 / 81 | 7 composites name only; 6 not in the report |
| 77002 | OF 513 Melstone | mbmg | 18 → 18 / 19 | Qab not in the report |
| 77003 | OF 514 Jordan | mbmg | 9 → 9 / 10 | QTgr not in the report |
| 77010 | OF 524 Red Lodge | arcinfo | 24 → 26 / 28 | &Ma only inside PMpa; `blank` |
| 77012 | OF 529 Ennis | mbmg | 89 → 97 / 122 | 18 not in the report; J^md, Kbel, Mm, ... name only |
| 81637 | OF 537 Lower Jefferson | arcinfo | 28 → 50 / 67 | 13 caps heads name only; 4 not in the report |
| 81642 | OF 543 Central Madison | arcinfo | 30 → 38 / 51 | 8 name only (Amt, Kdap, Kit, TKjb, TKrda, Tanb, Tba, Tr); Qaf, Qbls, Qd, Qmd, W not described. Tfet counts as described only through `member_mention`, with a sentence about Qls |
| 81649 | OF 561 Radersburg | arcinfo | 21 → 23 / 32 | Bedrock in the chart or name only |
| 94162 | OF 579 Iris Point | arcinfo | 13 → 16 / 16 | |
| 94176 | OF 585 Silver Bow | arcinfo | 69 → 69 / 85 | `Helvgeo` age glyphs extract as spaces; ML, SG, W |
| 94177 | OF 586 Townsend basin | arcinfo | 42 → 44 / 47 | Jme, Tca name only; W |
| 94178 | OF 587 Black Mountain | arcinfo | 27 → 33 / 33 | |
| 94499 | OF 593 Missoula East | mbmg | 55 → 59 / 76 | 15 not in the report; MDs, Ts, Crlh, Crhs, Cshf name only |
| 95316 | OF 603 Austin | arcinfo | 29 → 29 / 29 | |

## Running it

See "Montana BMG (#26)" in `docs/next_steps.md` for the live steps. They re-extract only MBMG's datasets.
