# Prior source spreadsheet, matched against RockTalk

`surficial_geology_data_layer_overview.xlsx` came from an earlier attempt at
this project: 260 US rows and 4 Canadian rows of State | Layer | Link. Many
link cells show a label, with the URL in the cell's hyperlink.
`prior_source_spreadsheet.csv` keeps every row with its URL, a verdict and a
note, so the spreadsheet itself isn't needed again.

Matched on 2026-11-21 against the live DB: the records' links and their
resolved URLs, their files (catalog matches included), and
`rocktalk/links/curated_links/`. Rows were compared by:
- exact URL;
- ArcGIS service path;
- ScienceBase, DGGS, WGNHS and USGS Pubs IDs;
- file name;
- title, for rows without a URL.

Unmatched rows were probed once each: reachability, the polygon layers of
ArcGIS services, and ScienceBase titles. Statewide maps were then checked by
hand against record titles.

## Verdicts

| Verdict | Rows | Meaning |
|---|---|---|
| `in_corpus` | 52 | The row's own publication is ingested: 32 Vermont zips, 14 DGGS pages, the NYSM, Utah, Hawaii, Nebraska I-1420, South Carolina and USGS DS 425 maps |
| `in_corpus_other_link` | 14 | The same data is in through another link or record: the Washington DNR statewide sets, Florida 54101, Massachusetts 108424, the Minnesota county atlases, Southern California 115626, Washington DC 51791 |
| `downloaded_not_ingested` | 1 | Washington 1:500k (94901): ingest failed on a unit table whose column is `Map_Unit`, not `MapUnit` |
| `known_blocked`, `known_no_link` | 16 | WGNHS county maps (robots.txt, #27), and the New Jersey statewide map by title |
| `alt_source_for_blocked` | 11 | **A way around a block on records RockTalk already has** (below) |
| `new_source` | 49 | Reachable vector data with map units, and no record in RockTalk |
| `not_in_seed_list` | 7 | Publication pages (5 DGGS, a USGS OFR, a ScienceBase release) for maps not in the NGMDB seed list |
| `check` | 8 | Landing pages and indexes that need a person to look |
| `unreachable` | 21 | 404, 500, 503, timeouts, or a service that now needs a token |
| `skip_*` | 85 | Thickness or depth layers, points or lines, rasters, soils, aquifers, monitoring data, thematic extracts; blog posts; Terracon copies; no link |

## Alternative sources for blocked records

These are the most useful rows: each gives another way in to records whose
own links are blocked.

| Records blocked | Block | Spreadsheet source |
|---|---|---|
| New Jersey 112562 (DGS 10-2) | dep.nj.gov Incapsula | `nj.gov/dep/gis/digidownload/zips/OpenData/njgws/dgs10-2.zip` answers 200 with a zip (row 140): **a curated-link candidate as it stands** |
| New Jersey 46687 (DGS 96-1), 82726 (DGS 07-2) | dep.nj.gov Incapsula | AGOL `Glacial_Sediments_in_New_Jersey` (row 144); the NJDEP open-data page (row 142) |
| 13 Maine surficial quads | digitalmaine.com 403 | MGS `MGS_Surficial_24K_Map_Data` FeatureServer: statewide 24k polygons plus a units table (rows 91–94; also 250k and 500k) |
| 21 Iowa GS surficial quads | doi.org links 403 | IA DNR `Geology/SurficialGeology` MapServer: 24k and 100k polygons plus a quads-done index (row 74); `geodata.iowa.gov` downloads (row 72) |
| 5 KGS "new surficial mapping" records | uknowledge.uky.edu 403 | KGS `SurficialGeologicMapUnitPolygons` and `KGSSurficialGeologicData` MapServers (rows 83, 84) |
| 27 NHGS surficial quads | des.nh.gov | `gis.des.nh.gov` `NH_NHGS_Geology` (row 135) has 24k and 250k age and lithology polygons. It may be bedrock only: check before relying on it |

The ArcGIS services hold statewide layers. Using one for a single record
means clipping it to that record's footprint, the same follow-up as the
Washington statewide zips (`long_tail_a.md`, #4) and the KGS services
(`kansas_gs.md`).

## New sources

None of these has a record in RockTalk, so each needs a way to add records
from outside NGMDB. The ones with the most coverage:

- **Statewide maps not in the corpus:**
  - Connecticut: Quaternary geology and surficial materials (rows 41–42). RockTalk has no Connecticut statewide map.
  - Illinois: Quaternary deposits, 1979 and 1996 (rows 57, 61, 62).
  - Michigan: Quaternary geology (row 102).
  - Ohio: Quaternary geology at 1:500k (row 161).
  - Montana at 1:500k (row 122), and New Mexico at 1:500k (row 149).
  - North Carolina (row 156).
  - West Virginia: the 1968 map, revised as GeMS in 2023 (row 240).
  - Wyoming surficial geology (row 261).
  - North Dakota surface geology (row 159).
  - Louisiana: DOTD surface geology (row 87).
  - Arkansas (row 34), Puerto Rico (row 171), and the Minnesota surficial mosaic (row 112).
- **Vermont:** seven VGS zips have no NGMDB record: Bristol, Lake Carmi, Proctor, Knox Mountain, Woodbury, Bennington and Clarendon. They are on the same `anrmaps.vermont.gov/websites/geology/` index as the 32 that are in.
- **Regional:** the GESS geodatabase of the glaciated conterminous US (row 125).

## Also worth knowing

- Kansas M-118 (86375) is downloaded, but its dataset is skipped: it has no non-document file. Its GIS is KGS's `statewide_geology` service (`kansas_gs.md`). The spreadsheet's Kansas services are gone (400, 503).
- Both of UConn's CTECO services answer 500. CT DEEP's AGOL copies (rows 41–43) work.
- Several state services now need a token: three Washington DNR services, New Hampshire's Piscataqua and Greenville, the 1985 North Carolina map, and Rhode Island's glacial deposits.
