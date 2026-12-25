# RockTalk GeMS maps in a local Macrostrat

Status on 2026-12-12: **145 maps from 14 publishers are in a local
Macrostrat**, every missing GeMS dataset with usable terms except three set
aside (below). Everything ran against a local Macrostrat
(`env_class = "local"`), built from `UW-Macrostrat/macrostrat` at `98e32b9`
with no changes to their code. Setup and snags: [SETUP_NOTES.md](SETUP_NOTES.md).

## Update, 2026-12-15 (later): 578 maps, 318 of them not for handing over

The GeMS maps Macrostrat lacks but whose terms are restricted or unknown, and
those whose match to a Macrostrat map needs review, were ingested too, as a
local trial. **All 578 maps in the plan are in the local Macrostrat,
finalized**: 898,503 polygons, 1,977,023 lines, 369,469 points, 21,829 legend
rows (21,181 described).

| Group | Slug starts | Maps | Polygons | Lines | Points | Legend rows |
|---|---|---:|---:|---:|---:|---:|
| Open terms (next section) | publisher | 260 | 346,084 | 854,227 | 210,008 | 7,611 |
| Restricted terms | `r-` | 148 | 116,425 | 411,763 | 74,471 | 3,124 |
| Unknown terms | `u-` | 133 | 100,709 | 241,572 | 34,980 | 2,492 |
| Possible match, needs review | `v-` | 37 | 335,285 | 469,461 | 50,010 | 8,602 |

The `r-`, `u-` and `v-` maps must stay out of any package until their terms
or their match are settled. `terms_excluded.csv` lists the ten records not
ingested and why.

**Every map whose polygon count differs from RockTalk's matches its source
geodatabase.** There are eight: the five below, plus Mountain View (2,391 in
Macrostrat, 2,390 in RockTalk), Kent County (573 / 572) and Northeastern
Tanacross (348 / 346).

**Repeated legend codes multiplied polygons.** The GeMS ingest joins polygons
to the legend on the unit code alone, so a code on several legend rows copies
its polygons, with no error. Oregon's statewide compilation went in as
3,639,814 polygons instead of 119,903, and five smaller maps gained 2 to 30.
All six are corrected (SETUP_NOTES.md, snag 23). Where a code has several
legend rows, the polygon keeps the row citing its own source, else the one
with the longest description. On Rincon and Huntsville that choice is a guess.
On the three Montana maps the polygon's `Symbol` identifies the row, and the
one kept is that row or has the same description. Reported upstream as
UW-Macrostrat/macrostrat#477; Selden Canyon's empty point is #475 and the
Compressed Data Format geodatabases are #476.

## Update, 2026-12-15: 260 maps from 20 publishers

RockTalk's GeMS inventory grew from 611 to 758 datasets (147 more bedrock
maps), and nine more publisher names were added to the plan. The plan is now
260 maps, and **all 260 are in the local Macrostrat, finalized**: 346,084
polygons, 854,227 lines, 210,008 points, 7,611 legend rows (7,151
described).

| Publisher (slug prefix) | Maps | Polygons | Lines | Points | Legend rows |
|---|---:|---:|---:|---:|---:|
| USGS (`usgs`) | 56 | 135,159 | 311,765 | 53,973 | 2,558 |
| Colorado GS (`cgs`) | 36 | 40,815 | 107,693 | 3,521 | 854 |
| Idaho GS (`igs`) | 22 | 9,491 | 31,442 | 10,986 | 412 |
| Wyoming SGS (`wsgs`) | 22 | 24,989 | 62,111 | 8,585 | 736 |
| Alaska DGGS (`dggs`) | 20 | 16,138 | 45,557 | 36,575 | 553 |
| Pennsylvania GS (`pags`) | 16 | 27,418 | 57,021 | 46,013 | 354 |
| Arizona GS (`azgs`) | 14 | 6,189 | 11,094 | 2,933 | 613 |
| South Carolina GS (`scgs`) | 14 | 11,515 | 21,250 | 2,651 | 176 |
| Oregon DOGAMI (`dogami`) | 11 | 14,174 | 36,224 | 18,309 | 381 |
| Oklahoma GS (`ogs`) | 10 | 7,036 | 19,443 | 1,058 | 195 |
| Virginia DGMR (`dgmr`) | 9 | 1,541 | 4,725 | 9,836 | 182 |
| New Hampshire GS (`nhgs`) | 7 | 11,281 | 27,917 | 1,716 | 121 |
| Alabama GS (`gsa`) | 6 | 1,202 | 1,421 | 1,418 | 94 |
| Michigan GS (`mgs`) | 6 | 34,909 | 78,130 | 9,613 | 124 |
| Maryland GS (`mdgs`) | 2 | 2,001 | 14,054 | 2,232 | 142 |
| Nebraska CSD (`csd`) | 1 | 613 | 1,269 | 9 | 21 |
| Delaware GS (`dgs`) | 1 | 881 | 1,840 | 23 | 36 |
| Mississippi DEQ (`mdeq`) | 3 | 501 | 1,140 | 17 | 19 |
| New York SGS (`nysgs`) | 3 | 33 | 19,371 | 471 | 33 |
| North Dakota GS (`ndgs`) | 1 | 198 | 760 | 69 | 7 |

The last 26 (South Carolina, New Hampshire, and the rest of Mississippi, New
York and North Dakota) were fetched with `ROCKTALK_S3_DAILY_GB=5`; the
script's own default of 3 GB a day was used up by one 2.6 GB Pennsylvania
archive.

**Polygon counts equal RockTalk's on 255 of the 260.** The five that differ:
Calderwood Butte and Muskogee (as before); Pennsylvania's Northern
Anthracite release (208 in Macrostrat, 40 in RockTalk: one geodatabase holds
thirteen quadrangles as `Avoca_MapUnitPolys`, `Scranton_MapUnitPolys`, ...,
and RockTalk read one of them); and Seminoe Mountains Greenstone (841 / 729)
and Seminoe Dam NE (419 / 413), not traced.

**New workarounds since 12 December** (SETUP_NOTES.md, snags 20 to 22):

- *Goat Mountain, Wyoming.* The geodatabase's feature classes are in
  Compressed Data Format, which GDAL cannot read, so `maps ingest` staged
  only annotation. It went in from the release's GeMS shapefile export,
  rebuilt as a GeoPackage. Its legend is one empty row (the ages don't
  resolve, as on the other Wyoming maps).
- *Central San Juan caldera cluster (USGS I-2799).* Shipped as an ArcGIS map
  package (`.mpk`, 7-zip); the newest copy of the geodatabase inside is used.
- *Des Moines (USGS SIM 3384).* A label layer with dip as text made the
  staged `dip` column text, and the insert into `maps.points` failed on the
  type. The column is cast to integer.
- *Northern Anthracite, Pennsylvania.* Layers named `<Quadrangle>_<layer>`
  are kept as map layers; the thirteen quadrangles are one source.

Across the 260: 26 maps had points outside the dip, strike or direction
range left out (4,243 points; 3,053 on Springfield, 644 on Keene), 18 went in
with `--allow-unattributed`, 15 from a cleaned copy, 11 with values cut to a
column width.

**Sixteen maps have no described legend row in Macrostrat.** Nine have a
single empty row (no age resolved, so the DMU join was skipped): the four
named below plus Omilak–Otter Creek, Upper Geyser Basin, Mohave Mountains,
Turtle Mountains Wilderness and Goat Mountain. Seven have legend rows with
no text, as Castle Rock does. RockTalk holds described units for 15 of the 16.

**Held, new** (`terms_excluded.csv`): two Connecticut records (NGMDB 113756
South Coventry, 113757 Stafford Springs) whose archive in RockTalk is the
Guilford quadrangle, a RockTalk-side error; and Alaska 113416, which has no
geodatabase archive.

**Not redone:** the packages in `packages/` and the round trip are from
12 December and hold the first 145 maps only. The sections below describe
that state and its numbers.

## What was compared

RockTalk's 611 ingested GeMS datasets (`rocktalk_gems.csv`) against
Macrostrat's public source lists: 876 sources on `macrostrat.org` and 1,894
on `dev.macrostrat.org` (`coverage_match.csv`). Matching is by shared
identifier (handle, DOI, NGMDB id, AZGS collection id), then URL, then title
with year and publisher. A bbox-only overlap is `review`, never a match.

**Arizona is mostly already there.** Macrostrat has run its own bulk AZGS
ingest:

| RockTalk's 124 Arizona GeMS datasets | |
|---|---:|
| On macrostrat.org | 76 |
| On dev only, in progress (not finalized) | 39 |
| On dev only, finalized | 1 |
| Review: Stockton Hill v. 1.1 (2026); dev holds the 2022 release, no features yet. Ingested as a new map | 1 |
| **Missing from both** | **7** |

113 of the 116 matches are by identifier. The 40 dev-only maps are the
side-by-side comparisons, not gaps.

The 7 missing are mostly 2026 releases that postdate their ingest:

| NGMDB | Map | Outcome |
|---|---|---|
| 119794 | Arrastra Mountain NE (2026) | ingested |
| 119796 | Ives Peak (2026) | ingested |
| 119795 | Thorn Peak (2026) | ingested |
| 119313 | Imperial Reservoir v. 2.0 (2026) | ingested |
| 118810 | Lower Agua Fria River: Calderwood Butte (2024) | ingested, from the GeoPackage (see below) |
| 119031 | Potential Aggregate Resources, Tucson–Nogales (2025) | held: rights conflict (`terms_excluded.csv`) |
| 118349 | Horseshoe Dam v. 2.0 (2024) | not packaged: terms class `unknown` |

**The gaps are in other states.** Across all publishers, 440 of the 611
are missing from Macrostrat, and 150 of those have a `public_domain` or
`attribution` terms class (246,915 polygons): Colorado 36, Idaho 22, USGS
21, Alaska 16, Oregon 13, Oklahoma 10, Pennsylvania 7, Michigan 6,
Wyoming 5, and six more. Only Arizona's matches have been checked by hand.

**Colorado is the clearest gap.** Neither Macrostrat site lists any Colorado
Geological Survey source. RockTalk has 39 CGS GeMS datasets: 36
`public_domain`, 3 `unknown` (`terms_excluded.csv`). All 36 are ingested:
40,815 polygons, 107,693 lines, 3,521 points, 854 legend rows.

## What was ingested

Each map went through Macrostrat's own GeMS route (`macrostrat maps ingest
--pipeline gems`, `maps sources normalize`, `maps process pipeline`), with
`maps.sources` metadata filled from RockTalk. Counts in the local database
(`ingested_counts.csv`):

| Slug | Polygons (RockTalk) | Lines | Points | Legend | Described | With age | With lithology |
|---|---:|---:|---:|---:|---:|---:|---:|
| `azgs-119794-arrastra-mountain-ne` | 411 (411) | 702 | 407 | 38 | 38 | 38 | 37 |
| `azgs-119796-ives-peak` | 1,345 (1,345) | 2,520 | 347 | 39 | 39 | 39 | 29 |
| `azgs-119795-thorn-peak` | 517 (517) | 1,035 | 271 | 40 | 40 | 40 | 31 |
| `azgs-119313-imperial-reservoir` | 644 (644) | 950 | 251 | 27 | 26 | 27 | 27 |
| `azgs-118810-calderwood-butte` | 254 (471) | 305 | 0 | 15 | 10 | 15 | 12 |
| `azgs-119797-stockton-hill` | 1,078 (1,078) | 2,009 | 556 | 29 | 28 | 29 | 25 |
| `cgs-106265-berthoud` | 267 (267) | 639 | 67 | 15 | 15 | 15 | 14 |
| `cgs-109145-frederick` | 99 (99) | 361 | 57 | 8 | 8 | 8 | 8 |
| `cgs-106267-longmont` | 322 (322) | 911 | 18 | 17 | 17 | 17 | 16 |
| `cgs-46593-gunnison-county` | 754 (754) | 2,298 | 64 | 47 | 47 | 44 | 41 |
| `cgs-117231-walden-30x60-surficial` | 3,184 (3,184) | 6,303 | 0 | 22 | 21 | 21 | 20 |
| 31 more Colorado maps (`ingested_counts.csv`) | 36,189 (36,189) | 97,181 | 3,315 | 745 | 728 | 728 | 691 |

**Polygon counts equal RockTalk's on all 36 Colorado maps** and on the
Arizona maps except Calderwood Butte (below). Legend counts equal RockTalk's
unit counts in Arizona. In Colorado the legend is often shorter than
RockTalk's unit list (Berthoud 15 of 25, Frederick 8 of 18): RockTalk reads
every DMU row, and Macrostrat's legend holds only units that have a map
polygon, so units drawn only in a cross section or the correlation chart
drop out. I checked that on the pilot maps, not on all 36.

**Their ingest took 30 of the 36 Colorado geodatabases as they are.** Six
crashed `maps ingest` (field names differing only in case on four, a
percent sign in a field name on two; SETUP_NOTES.md, snag 13) and went in
from a cleaned copy holding only the GeMS map layers. No map was left out.

What their pipeline did differently from RockTalk's:

- **It keeps lines and points.** RockTalk ingests polygons only.
- **It stages every spatial layer.** `DataSourcePolys` came in as map
  polygons (5 on Ives Peak, 6 on Thorn Peak) until marked with
  `omit-source-layer`. Colorado carries far more of these: correlation
  charts and cross sections (`CMUMapUnitPolys`, `CSAMapUnitPolys`, which
  stage at 0° N, 0° E), annotation classes (`MapUnitPolysAnno`, staged as
  polygons), topology error classes (`T_1_DirtyAreas`) and base-map
  layers. Montezuma staged 1,265 polygons for a 321-polygon map. The demo
  script keeps only the GeMS-standard map layers (`MapUnitPolys`,
  `ContactsAndFaults`, `GeologicLines`, `OrientationPoints`,
  `GenericPoints`, `GeochronPoints` and five more) and omits everything
  else, which also leaves out non-standard map-space layers such as
  `Samples` and `FaultMovement`.
- **It refuses a map with no lithology in the DMU.** `maps process
  pipeline` stopped on Stockton Hill and on five Colorado maps (Gunnison,
  Park, Lake and Saguache Counties, Loveland): "lith is null on all
  polygons", because `GeoMaterial` is empty. They went in with
  `maps process insert --allow-unattributed` and the remaining steps run one
  by one. The legend step then matched lithologies from the unit text for
  most rows (Stockton Hill 25 of 29, Park County 78 of 80).
- **One bad point fails a map.** Agate Mountain has 3 orientation points
  with a negative dip; `maps.points` requires `dip >= 0`, and the insert
  failed after polygons and lines were in. The 3 points are left out.
- **Two-map releases.** Grand Junction, Delta and Montrose each ship a
  surficial and a bedrock geodatabase. RockTalk holds the surficial one, and
  that is what was ingested; the three bedrock maps (362, 249 and 999
  polygons) are in neither system.
- **Ages become interval ids.** Every legend row got a `b_interval` /
  `t_interval`, and `age` is rewritten ("Miocene" → "Miocene-Miocene").
- **Strat-name guesses are noisy.** Arrastra Mountain NE got "Forms Dikes",
  "Typical Bed" and "Intrudes Metamorphic"; Imperial Reservoir's
  "Conglomerate" got "Tapeats Quartzite; McCoy Mountains Formation; Harding
  Formation", names its description lists as clast sources.
- **No unit matching locally**: `macrostrat.cols` and `units` are empty.

**Calderwood Butte is a RockTalk bug and an AZGS packaging error.** The
AZGS release ships `LowerAguaFriaRiverBaldyMtn.gdb`, the quadrangle to the
north (217 polygons, already Macrostrat source 783). Calderwood Butte itself
(254 polygons) is only in the release's GeoPackage. RockTalk's dataset
merged both files into 471 polygons. The demo ingests the GeoPackage, which
their `--pipeline gems` accepts.

## All fourteen publishers

After Arizona and Colorado, the same script ran on the other twelve
publishers' missing maps. Totals: 234,633 polygons, 556,352 lines, 87,350
points, 4,082 legend rows.

| Publisher (slug prefix) | Maps | Polygons | Lines | Points | Legend rows | Package |
|---|---:|---:|---:|---:|---:|---|
| Arizona GS (`azgs`) | 6 | 4,249 | 7,521 | 1,832 | 188 | `arizona_gems.gpkg` |
| Colorado GS (`cgs`) | 36 | 40,815 | 107,693 | 3,521 | 854 | `colorado_gems.gpkg` |
| Idaho GS (`igs`) | 22 | 9,491 | 31,442 | 10,986 | 412 | `idaho_gems.gpkg` |
| USGS (`usgs`) | 21 | 77,089 | 171,163 | 16,936 | 1,133 | `usgs_gems.gpkg` |
| Alaska DGGS (`dggs`) | 16 | 13,037 | 35,749 | 20,466 | 467 | `alaska_gems.gpkg` |
| Oregon DOGAMI (`dogami`) | 11 | 14,174 | 36,224 | 18,309 | 381 | `oregon_gems.gpkg` |
| Oklahoma GS (`ogs`) | 10 | 7,036 | 19,443 | 1,058 | 195 | `oklahoma_gems.gpkg` |
| Pennsylvania GS (`pags`) | 7 | 26,262 | 48,699 | 2,995 | 180 | `pennsylvania_gems.gpkg` |
| Michigan GS (`mgs`) | 6 | 34,909 | 78,130 | 9,613 | 124 | `michigan_gems.gpkg` |
| Wyoming SGS (`wsgs`) | 5 | 5,467 | 13,652 | 121 | 56 | `wyoming_gems.gpkg` |
| Alabama GS (`gsa`) | 2 | 574 | 640 | 350 | 19 | `alabama_gems.gpkg` |
| Virginia DGMR (`dgmr`) | 1 | 597 | 1,667 | 407 | 30 | `virginia_gems.gpkg` |
| Maryland GS (`mdgs`) | 1 | 320 | 3,060 | 747 | 22 | `maryland_gems.gpkg` |
| Nebraska CSD (`csd`) | 1 | 613 | 1,269 | 9 | 21 | `nebraska_gems.gpkg` |

**Polygon counts equal RockTalk's on 143 of the 145.** The two that differ
are Calderwood Butte (below) and Muskogee, Oklahoma (615 in Macrostrat, 612
in RockTalk; not traced).

**Only Arizona's "missing" status was checked by hand.** For the other
thirteen publishers it rests on the automatic match by identifier, URL and
title. Some of these maps may be in Macrostrat under another title.

**Four maps are in with geometry only.** Western Whatcom County (USGS) and
three Wyoming surficial maps (Jackson Lake west and east halves, Ramshorn
west half) have one empty legend row each. Their DMU ages don't resolve to
Macrostrat intervals (Wyoming's `Age` column holds values like "3"), and
when no age resolves, `maps ingest` skips the whole DMU join, so unit names
and descriptions are lost too (SETUP_NOTES.md, snag 16). RockTalk holds 160
described units for these four. They are in the packages as they came out.

**What the script had to work around**, per map in
`cache/logs/results-*.json` and in SETUP_NOTES.md:

| Problem in their pipeline | Maps | Workaround |
|---|---:|---|
| `maps ingest` crashes on the geodatabase (duplicate or odd field names) | 17 | cleaned copy of the GeMS map layers |
| insert refuses: no lithology, or no lithology and no age | 12 | `insert --allow-unattributed` |
| a text value longer than its `maps.*` column (mostly line `type` over 100 characters) | 9 | value cut to the column width |
| an orientation point outside the dip, strike or direction range fails the map | 6 | those points left out (11 in all) |
| an author list over 255 characters fails `add-metadata-csv` for every map in the file | 13 | metadata cut to the column width |

**Set aside** (`terms_excluded.csv`): Dufur and Mill Creek, Oregon, where
one release holds three quadrangle geodatabases that RockTalk merged into
one dataset; and Virginia's second Earth MRI placer record, which points at
the same archive as the first. Both are RockTalk-side problems.

**Castle Rock (USGS SIM 3411) shows what RockTalk adds.** Its DMU has no
descriptions, so all 66 legend rows are undescribed in Macrostrat. RockTalk
read 65 of them from the pamphlet (`description_additions.csv`).

## Round trip

`roundtrip.sh` exports a package with `macrostrat maps export`, provisions
a second empty database, runs `macrostrat maps ingest` on the package, then
`maps process pipeline`, `bounds build` and `topo update`, and compares the
two databases.

| Package | Maps | Size | Polygons | Lines | Points | Legend rows |
|---|---:|---:|---:|---:|---:|---:|
| `packages/arizona_gems.gpkg` (`'azgs-*'`) | 6 | 41 MB | 4,249 | 7,521 | 1,832 | 188 |
| `packages/colorado_gems.gpkg` (`'cgs-*'`) | 36 | 706 MB | 40,815 | 107,693 | 3,521 | 854 |

The other twelve packages (table above, 4.0 GB in all) went through the
same round trip, one publisher at a time. For all fourteen, the two databases agree for every map on polygon, line, point and
legend counts, on described, aged and lithology-matched legend rows, on
polygon area, and on every `maps.sources` citation field. `ogrinfo` reads
every layer of the Arizona and Colorado files; I didn't run it on the
other twelve. The Colorado file is large because the export
includes each map's staging tables, omitted layers and all.

For Daven: `macrostrat maps ingest packages/colorado_gems.gpkg`, then
`macrostrat maps process pipeline 'cgs-*'` and `macrostrat topo update`
(the same with `arizona_gems.gpkg` and `'azgs-*'`).

## What RockTalk adds beyond the raw geodatabases

- **Descriptions from the pamphlets** (`description_additions.csv`): 180
  map units. 65 are on Castle Rock, ingested here. 115 are on 9 Arizona
  maps Macrostrat already holds, where its legend
  row has no description and RockTalk read one from the PDF. Tin Mountain NW
  (source 869) has 8 of 78 legend rows described; RockTalk adds 41. Gunsight
  Canyon (dev 4917) has 0 of 30; RockTalk adds 21. Wikieup (dev 4944) gets
  42. Text is included for 46 units from `public_domain` datasets; the other
  69 rows give the unit, page and length only. The Arizona and Colorado
  maps ingested here needed none: their DMUs are complete. Rows for served maps are joined on unit
  name, because the legend API has no unit code.
- **Fixes.** None of the three known Arizona problems is in the missing set
  (Vulture Mountains Plate 2, Casa Grande and the Mohave County quads are
  all in Macrostrat already), so their pipeline wasn't tested on them. The
  pilot found a new one, the Calderwood Butte geodatabase.
- **Terms.** `maps.sources.license` carries RockTalk's class and evidence
  plus the AZGS library licence, for example
  `public_domain (FGDC Use_Constraints: None); AZGS library: CC BY-SA 4.0`.
  For Colorado the class rests on the FGDC statement alone: the CGS
  publication pages I checked carry no licence wording.
- **Provenance.** Each `ingest_process` row records the NGMDB id and the
  sha256 of the archive in RockTalk's bucket.

## Open questions for Monday

1. **Which publisher next?** Macrostrat holds 116 of Arizona's 124, and no
   Colorado Geological Survey maps. Is Colorado absent on purpose (terms,
   or an ingest in progress elsewhere)? Idaho (22) and Oregon (13) are the
   next largest gaps.
2. **AZGS terms: three statements disagree.** The FGDC metadata in the
   package says "Use_Constraints: None" (RockTalk: `public_domain`). The
   AZGS library record says CC BY-SA 4.0. The UA Campus Repository says
   "All rights reserved" on older deposits and CC BY-NC-SA 4.0 on 2026
   ones, and Macrostrat dev records CC BY-NC-SA 4.0 for 235 Arizona sources.
   Which does Macrostrat rely on, and has AZGS confirmed it?
3. **Reference data.** The public API was enough for intervals, lithologies
   and strat names. Is there a dump with columns and units, so unit matching
   runs locally?
4. **Bulk ingest vs. compilations.** Should a batch like this arrive as
   single maps, or as members of a compilation (`maps export --compilation`)?
   New maps aren't placed in a layer locally, and `topo update` noded nothing.
5. **A home for provenance and terms detail.** `license` is one short
   string. Where should the evidence sentence, the archive checksum and the
   NGMDB id live?
6. **`macrostrat_kg` for extraction output.** The schema has
   `macrostrat_kg.source_text` keyed to `maps.legend`. Is that where
   pamphlet-read descriptions (with page and source file) should go, instead
   of `legend.descrip`?
7. **Newer versions.** Stockton Hill v. 1.1 (2026) supersedes a release dev
   already lists. The demo ingests it under a new slug. New slug with
   `superseded_by`, or overwrite?
8. **Maps with no `GeoMaterial`.** Is `--allow-unattributed` the intended
   route for a DMU without lithology, given the legend step fills most of it
   from the text afterwards?
9. **Which layers are the map?** Is there a rule in `data-integration`
   for which GeMS feature classes to keep, or is it per publisher? The demo
   keeps a fixed list of standard classes.
10. **Maps whose ages don't resolve.** Should a DMU with unreadable ages
    still give its names and descriptions to the legend? Today it gives
    nothing (four maps here).
11. **Constraints that fail a whole map.** One strike over 360 or one
    101-character line type stops the insert. Reject the row, or the map?
12. **Colorado terms.** FGDC "Use_Constraints: None" is the only statement
   found. Is that enough for Macrostrat, or does CGS need to confirm?

## Files

| File | What |
|---|---|
| `rocktalk_gems.csv` | 611 RockTalk GeMS datasets: citation, bbox, counts, terms, archive key |
| `coverage_match.csv` | Each one's status in Macrostrat (`missing` / `present` / `review`), basis, and where |
| `ingest_plan.csv`, `terms_excluded.csv` | The 145 maps ingested; the ones left out and why |
| `ingested_counts.csv` | Local Macrostrat counts beside RockTalk's |
| `description_additions.csv` | Units RockTalk can describe that Macrostrat has empty |
| `packages/<publisher>_gems.gpkg` | Fourteen map packages, 4.0 GB. Not in git (`.gitignore`); regenerate with `roundtrip.sh <prefix> <name>` |
| `triage.csv` | Every RockTalk map Macrostrat probably lacks, GeMS or not: effort, terms, source, S3 and NGMDB links. One row per NGMDB record; columns and rules in `triage.py` |
| `SETUP_NOTES.md` | Setup steps and 24 snags, for Macrostrat's contributor docs |
| `*.py`, `roundtrip.sh` | The scripts; each file's docstring says how to run it |

Not done yet: the three set-aside maps, a hand check of the non-Arizona matches, and RockTalk's non-GeMS datasets.
