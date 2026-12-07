# Long tail B: BEG, AL, WY, TN, MN DNR, NC, MO, CSU (#43)

52 NGMDB records from 9 publishers. Probed 2026-11-17.

**Result: 36 records reach free files (all but 4 with GIS data); 16 get an explicit status with a reason.**

## Findings beyond the issue
- **BEG product pages give away GeMS databases**, not just PDFs. The store's "Free download:" field (`div.field--name-field-download`) lists the plate PDF and, from OFM 297 on, a `*_begStore.zip` GeMS database. The print versions are sold beside it. The 10.23867 DOIs redirect to these pages.
- **The 8 root-linked BEG records (OFM 266-269, 275, 276, 279, 280, all 2023) aren't in the store.** `/publications/open-file-map/ofmNNNN` returns 404 for each one; the store search and DataCite have nothing; and doi.org returns 404 for `10.23867/OFM0266` and the others. The only trace is a citation of OFM 266 in OFM 307's references.
- **Alabama's JS app reads a static `/GeoJson/geo_maps.json`**: 90 quadrangles, each with plate PDFs and, for most, a GeMS geodatabase plus a shapefile zip under `/img/Geological/Quads/<PubID>/`. A missing file is shown as the placeholder `QS.txt` ("GIS ... still under construction"). The two Alabama records with no link (QS70, QS72) are in this file too.
- **Wyoming is entirely free.** The `publication-search.aspx` app reads one public Google Sheet (CSV export, no key needed) that has PDF, geodatabase and shapefile links for every publication. Each store item (`sales.wsgs.wyo.gov`, $25 print) has a "Free Download" button pointing back to its PubID. So the issue's `paywalled` plan for WY doesn't apply. The no-link record HSDM 99-1 is in the sheet too.
- **MN DNR Part B:** the atlas page lists each county's Part B plates; its "GIS files" link is an FGDC page, encoded in UTF-16, that links `cNNb_shape.zip`.
- **TGS publishes a status layer** (`TN_CellGrid_7_5minute_NAD27_Publications`, which includes NGMDB_ID). It says Friendship 429-NW's GIS is complete (GeMS Level 3 GDB), but nothing links to it.

## Code
| Resolver | Kind | Links |
|---|---|---|
| `beg_store` | resolver | BEG product pages (and 10.23867 DOIs after canonicalisation) -> free-download files; no free file -> `paywalled` |
| `beg_store_ofm` | catalog | `store.beg.utexas.edu/` root: OFM number from series -> product page; 404 -> unmatched with reason |
| `wsgs` | resolver | `publication-search.aspx?PubID=` and `sales.wsgs.wyo.gov/<slug>/` -> sheet row; GeoTIFF/KMZ skipped `raster_only` |
| `gsa_alabama_quads` | catalog | `{gsa,ogb}.state.al.us/gsa/geologic/mapping`: series number -> `QSnn` entry |
| `mn_dnr_cga` | catalog | `county-geo-atlas.html`: `C-NN [Part B]` -> plates + shapefile zip |

The Alabama page is no longer listed in `GENERIC_URL_PATTERNS`, because a catalog resolver owns it now. Curated links (`curated_links/alabama_gsa.csv`, `wyoming_sgs.csv`) cover 3 records that have no NGMDB link. The other statuses are in `triage_manual.csv`.

MN DNR Part B map units are hydrostratigraphic (#3). The ingester sets `map_unit.unit_kind` from the polygon layer's name (`detect_schema.unit_kind`: `aqsys`, `aquifer`, `hydrostrat`, added for #21); check those files' layer names when they are ingested.

## Per-record outcome
| NGMDB id | Publisher | Series | Files / status |
|---|---|---|---|
| 119173, 119174, 119175, 119176, 119180, 119182, 119184 | BEG | OFM 297-300, 305, 307, 308 | PDF + **GeMS zip** (DOI -> store) |
| 115864 | BEG | OFM 272 | PDF (DOI -> store) |
| 119687, 119718 | BEG | OFM 284, 285 | PDF (store page) |
| 115862, 115869, 115867, 115868, 115872, 115871, 115874, 115875 | BEG | OFM 266-269, 275, 276, 279, 280 | `needs_catalog_match`: "OFM N has no BEG store page (... -> HTTP 404)" |
| 81579, 81580, 93787, 93788, 94401, 95574 | GSA | QS 46, 47, 53-56 | PDF + **GeMS DB zip + shapefile zip** |
| 118881, 118922 | GSA | QS 82, 84 | PDF + **GeMS DB zip** |
| 105955, 108054 | GSA | QS 66, 69 | plate PDF only (GIS "under construction") |
| 108995, 110530 | Alabama GS | QMS 70, 72 | plate PDF(s) (curated; GIS "under construction") |
| 118605, 118606, 118197, 111459, 113139, 115031 | WSGS | MS-110, MS-111, OFR 2024-1, 2021-3, 2022-4, 2023-1 | PDF + **GDB zip** + shapefile zip |
| 119168, 119169 | WSGS | MS-75, MS-76 | PDF + shapefile zip |
| 37057 | WSGS | HSDM 99-1 | PDF + shapefile zip (curated) |
| 99231, 99236, 99232 | MN DNR | C-11, C-14, C-15 Part B | plate PDFs + shapefile zip |
| 118904, 119831, 119829 | TGS | GQM 420-NE, 420-NW, 423-NE | `no_link` (TGS: GIS "Not available") |
| 106772 | TGS | GQM 429-NW | `no_link` (TGS says GeMS GDB complete; not posted; ask TGS) |
| 119830 | TGS | Nashville 30x60 | `no_link` |
| 103206 | Missouri GS | OFM-2014-652-GS | `no_link` |
| 116126 | CSU | EDMAP unpublished | `no_link` |
| 115911 | NCGS | OFR 2024-02 | `no_files` (geodatabase on request by email) |
| 119588, 119587 | NCGS | OFR 03, 04 (2026) | `no_files` (not yet on the NCGS open-file list) |
