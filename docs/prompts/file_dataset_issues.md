# Prompt: file GitHub issues to chase down every NGMDB surficial dataset

> Paste everything below the line into a Claude Code session at the repo root.
> The numbers below come from crawl run `724b9aa2-6c20-439c-b3cb-663d036c78c8` (2026-11-17, completed). `rocktalk/output.json` is an older April scrape and is superseded by it.

---

You are going to triage the datasets found by the latest NGMDB crawl and file a set of GitHub issues in `ankoure/RockTalk`. The issues will drive the work of getting every dataset into a form where I can **run text queries over the geologic unit descriptions** and **merge datasets onto one common schema**.

You are filing issues, not implementing anything. Do not change code and do not commit.

## The end goal (every issue should serve this)

For each NGMDB publication I want:

1. **Geometry** (where it exists): polygons with a raw map-unit code, which the existing `ingest_features.py` already writes to parquet.
2. **One row per map unit** in a canonical unit-description table: code, name, age, full description text, and lithology. Every row records where its text came from.
3. **A join** between (1) and (2) on `(dataset_id, normalized unit code)`, with a measured coverage rate.
4. **Full-text search** over descriptions, which can be filtered by bbox.
5. **Harmonized fields** (lithology mapped to a controlled vocabulary, age to a standard term), so units can be compared across datasets.

Use **USGS GeMS** as the reference target. Its `DescriptionOfMapUnits` (DMU) table has MapUnit, Name, FullName, Age, Description, HierarchyKey, Label, Symbol, GeoMaterial, GeoMaterialConfidence and DescriptionSourceID, and `MapUnitPolys.MapUnit` is the join key. Newer state datasets are often already GeMS, so they come almost for free. Older ones (NCGMP09, legacy ARC/INFO coverages with `PTYPE`, state-specific schemas) need a crosswalk.

**My working hypothesis:** many GIS downloads will have geometry and a unit code, while the descriptions live elsewhere. That could be a PDF (the map sheet's legend or DMU column, or a separate pamphlet), the FGDC metadata XML (enumerated domains `edomv`/`edomvd`), or a non-spatial lookup table in the archive. The PDF and the GIS zip for one publication are siblings. They are tied together through the **seed page**, not through `filereference.source_page_id`: when the fact page links each file directly, each one is its own destination page with its own `source_page_id`. Use the `dataset_file` view (`seed page → link → destination page → filereference`) to find siblings; files that share a `dataset_id` there are siblings.

## Read these first

- `docs/bbox_report_app_plan.md`, `docs/next_steps.md`
- `rocktalk/schema.sql` (tables `ngmdb_item`, `page`, `link`, `metadata`, `filereference`, `dataset`)
- `rocktalk/rocktalk/spiders/usgs_spider.py`, `rocktalk/rocktalk/parsers/ngmdb.py`, `rocktalk/rocktalk/pipelines.py` (`NgmdbDbPipeline`)
- `rocktalk/links/resolve_links.py` and `rocktalk/rocktalk/resolvers/*`. Existing resolvers: `arcgis_rest`, `sciencebase`, `azgs`, `direct_file` (it already emits `.pdf`), `generic_html`, plus `handle` redirect-following. **There is no DOI following.**
- `rocktalk/ingest/download_worker.py`. It currently skips service-level ArcGIS URLs ("layer enumeration not implemented").
- `rocktalk/ingest/backfill_datasets.py`. It builds `dataset` rows by pivoting the `metadata` table, and requires a title.
- `rocktalk/ingest/ingest_features.py`. v1 handles single-layer vector formats only; rasters are skipped and PDFs aren't touched.
- `rocktalk/ingest/tag_unit_columns.py`. It picks the unit column from tiered candidate names (`COLUMN_TIERS`: map unit, then symbol/code, then unit/label, then names) whose values look like unit codes; `--dry-run` reports what it would tag.

## The current state of the data (re-derive all of this)

The data is in Postgres; connect with `CONNECTION_STRING` from `.env` and never print it. The base query:

```sql
SELECT i.ngmdb_id, i.title, i.publisher, i.series, i.map_scale,
       d.url AS link_url, l.anchor_text
FROM ngmdb_item i
JOIN page s ON s.is_seed AND s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
LEFT JOIN link l ON l.source_page_id = s.id
LEFT JOIN page d ON d.id = l.destination_page_id;
```

Snapshot at the time this prompt was written:

**Overall**
- 2,386 `ngmdb_item` rows (the surficial-geology theme); every one has a crawled fact page. Titles and publishers in `ngmdb_item` are fully populated.
- 2,556 links to 2,034 distinct destination pages.
- Links per record: 90 have 0, 2,063 have 1, 216 have 2, and 17 have 3 or more.
- `filereference` and `dataset` are empty, because `resolve_links.py` and `backfill_datasets.py` haven't run yet.

**🚨 `metadata` is empty and every seed `page.title` is null.**
- Cause: in `parsers/ngmdb.py`, `soup.find("span", string=lambda x: …)` never matches. The fact pages use `<span class="hung"><strong>Title:</strong>&nbsp;…</span>`, and BeautifulSoup's `.string` is `None` for any tag with more than one child. The `<li><strong>Publication Date:</strong>…` lookups fail the same way.
- Consequence: `backfill_datasets.py` inner-joins `metadata` and requires a title, so it would create **zero** datasets.
- Workaround: `ngmdb_item` already holds title, publisher, series, year and scale.

**What each record links to.** These are per-record classes; a record can be in more than one.

| Class | Records |
|---|---|
| Landing page (no file extension) | 2,001 |
| Direct file | 336 |
| ArcGIS app, item or service | 45 |
| No links at all | 90 |
| Only generic or shared pages | 479 |

**Direct-file extensions:** pdf 258, zip 214, jpg 15. The jpgs are all scanned map images from `snr.unl.edu`.

**Link types that need special handling**
- **DOIs:** 209 links through `doi.org`. By prefix:

  | Prefix | Links | Publisher |
  |---|---|---|
  | `10.14509` | 69 | AKDGGS |
  | `10.34191` | 56 | UGS |
  | `10.25820` | 19 | Iowa |
  | `10.3133` | 18 | USGS pubs |
  | `10.5066` | 10 | USGS data releases |
  | `10.23867` | 8 | BEG |
  | `10.14434` | 7 | IU |
  | others | ~20 | |

  Host-specific resolvers match on the URL *before* redirect, so DOIs currently fall through to `generic_html`.
- **Handles:** 90 links through `hdl.handle.net`. Prefix `10150` (AZGS) has 83, `2142` (Illinois IDEALS) has 5, `11299` (UMN) has 2.
- **NGMDB-hosted files:**
  - 45 links to `https://ngmdb.usgs.gov/docs/gis/NGMDB_<id>_{shp,gdb}.zip`. These are NGMDB's own copies, mostly USGS, and probably the easiest win.
  - 1 link to `/docs/gems/USGS_DataRel_Allentown_32417.zip`.
- **NGMDB redirect wrappers:** 11 links to `ngmdb.usgs.gov/ngm-bin/count_pub_refs.pl?…&url=<real target>`, 10 of which point at `kgs.uky.edu`. Unwrap the `url=` param.
- **`link.anchor_text` is a useful signal.** "Publication" appears 2,241 times. The rest: "Shapefiles" 84, "File" 71, "GIS data"/"GIS Data" 54, "Shapefile version" 36, "GIS" 15, "File geodatabase version" 7, and "GeMS geodatabases" 1.

**479 records only link to generic or shared pages**, not to a page for that publication. They need a crawl of the publisher's catalog plus title/quad matching, not a resolver.

| Records | URL |
|---|---|
| 67 | `floridadep.gov/user/login?destination=node/4192` (a login wall) |
| 54 | `ou.edu/ogs` |
| 51 | `conservation.ca.gov/cgs/publications` |
| 46 | `conservation.ca.gov/cgs/maps-data/rgm/preliminary` |
| 43 | Indiana `aquifer-systems-mapping-148000/` |
| 39 | `wvgs.wvnet.edu/wvges2/publications/pubcat_faqs.aspx` |
| 35 | one WVGES ArcGIS Experience app |
| 34 | `dnr.sc.gov/geology/publications.html` |
| 26 | `des.nh.gov/land/geology` |
| 21 | `ou.edu/ogs/maps/ogq` |
| 20 | `geo.umass.edu/...frame_maps.htm?maps_surficial_interim.htm` |
| 20 | `mgs.md.gov/publications/data_pages/quadrangle_geo.html` |
| … | plus a VT open-file list, `store.beg.utexas.edu`, `ogb.state.al.us/gsa/geologic/mapping`, and Nebraska's `quadsearch.aspx` |

Re-derive every number above, using a throwaway script in your scratchpad rather than the repo. Note any differences, which would mean the DB has changed since this was written.

## Archetypes

Classify each source with one of these. They are hypotheses until probed.

| Code | Archetype | Where descriptions come from |
|---|---|---|
| **A** | Self-describing GIS: GeMS/NCGMP09 DMU table, or descriptions in the polygon attributes | Map directly |
| **B** | GIS with a sidecar: geometry and unit code in the GIS, descriptions elsewhere | PDF legend or pamphlet, FGDC XML enumerated domains, or a lookup `.dbf`/`.mdb`/`.xls`/`.csv` |
| **C** | Document or image only: PDF, scanned PDF or JPG, no vector data | PDF text or OCR extraction. Geometry is only a dataset-level footprint from NGMDB or FGDC bounding coordinates |
| **D** | Web map only: ArcGIS Experience, Hub or item page | FeatureServer attributes, plus the same sidecar search as B |
| **E** | Unresolved link: generic landing page, login wall or dead link | Catalog crawl and match first, then re-classify |
| **F** | Paywalled or store-only (e.g. `store.beg.utexas.edu`, `energy.virginia.gov/commerce`, `sales.wsgs.wyo.gov`, `secure.touchnet.net`, `geosociety.org/maps`) | Record it as unobtainable, with a reason; don't drop it silently |

## Issues to file

### 1. One epic

**Title:** `Epic: every NGMDB surficial dataset → queryable unit descriptions on a common schema`

The body should contain the goal, the archetype table, the definition of done (below), and a task list. Fill in the task list last, once you have the issue numbers.

**Definition of done for a dataset:**
- It has ≥1 downloaded `filereference`, or an explicit unobtainable status with a reason.
- Every unit code found in its features has a canonical unit row with non-empty description text, or the gap is explained.
- Every unit row records its provenance.

### 2. Foundational issues (label `foundation`)

These cut across sources. Each one needs: problem, proposed approach, the files it touches, open questions, acceptance criteria, and what it blocks.

0. **Blocker: the fact-page parser drops all metadata, so the backfill would create 0 datasets.**
   - Label it `bug` as well as `foundation`.
   - Include the root cause above and a fix sketch: find the `<strong>` whose text equals the label, then take the parent's text minus the label.
   - Also suggest having `backfill_datasets.py` fall back to `ngmdb_item` for title, publisher, series and scale.
   - Re-parse note: the crawl ran with `HTTPCACHE_ENABLED` and `HTTPCACHE_EXPIRATION_SECS = 86400`, so a re-run within 24 hours of the crawl reads from `rocktalk/.scrapy/httpcache` without touching the network.
   - **Check first:** if `SELECT count(*) FROM metadata` is non-zero, this has been fixed; skip the issue and say so.
1. **Canonical unit-description schema and crosswalk registry.**
   - Propose a `map_unit` table aligned to the GeMS DMU, with these columns:
     - `dataset_id`, `unit_code_raw`, `unit_code_norm`
     - `name`, `full_name`, `age_text`, `description`, `hierarchy_key`
     - `geomaterial`, `geomaterial_confidence`
     - `description_source`: one of `attribute | gems_dmu | lookup_table | fgdc_metadata | pdf_text | pdf_ocr | llm_extracted | manual`
     - `source_filereference_id`
     - `source_locator`: table/layer name, or PDF page + bbox
     - `extraction_confidence`
   - Propose a `schema_crosswalk` registry (source schema family + source column → canonical column), covering GeMS, NCGMP09, legacy `PTYPE` coverages and the state schemas found during triage.
   - Open question: Postgres (text is small and works with tsvector) vs. parquet alongside the features.
   - This blocks almost everything else.
2. **Detect and ingest GeMS/NCGMP09 databases directly.**
   - The current ingester picks one layer. GeMS needs `MapUnitPolys` plus the non-spatial `DescriptionOfMapUnits`, `DataSources` and `Glossary` tables.
   - Detect by table names. Write DMU rows straight to `map_unit`.
   - Known GeMS candidates: the NGMDB-hosted `*_gdb.zip` files and `/docs/gems/` zip, and the link anchored "GeMS geodatabases".
3. **Find sidecar descriptions inside downloaded archives.**
   - Look for non-spatial tables: a `.dbf` without a `.shp`, `.mdb`, `.xls(x)`, `.csv`, `.txt`.
   - Look in FGDC CSDGM XML: `eainfo/detailed/attr/attrdomv/edom` gives `edomv` (the code) and `edomvd` (the definition), and older USGS data often hides full unit descriptions there.
   - Look for ARC/INFO lookup tables.
   - Join to the unit codes found in the features.
4. **Extract the description of map units from PDFs and scans (map sheet legends and pamphlets).** Approach to propose:
   - Find the sibling PDF through the `dataset_file` view (same `dataset_id`).
   - Read the text layer first (PyMuPDF/pdfplumber, layout-aware, because DMU columns are usually multi-column).
   - **Use the set of unit codes from the vector data as anchors** to segment the text into per-unit blocks. That gives a closed vocabulary to search for and a built-in validation check.
   - OCR fallback (ocrmypdf/Tesseract) for scanned sheets, including the 15 `snr.unl.edu` JPG map scans.
   - LLM-assisted structured extraction for messy layouts, validated against the code set, with low-confidence rows sent to a review queue.
   - Record the page number and text bbox.
   - Call out the FGDC GeoAge font problem: age symbols in PDF text often don't match the attribute values, so normalize before joining.
   - Archetype C sources have no vector code set to anchor on, so describe a fallback segmentation for them. Louisiana's 84 PDFs are the biggest archetype C group.
   - Pick 3 real test PDFs during triage and name them in the issue. SDGS's paired `GQ24K-*.zip` + `.pdf` is the best archetype B test bed.
5. **Normalize unit codes and report join coverage.**
   - Normalization covers case, whitespace, age-symbol font mapping, subscripts, queried units (`Qal?`) and composite labels (`Qal/Tb`).
   - Build a per-dataset coverage view: distinct codes in features, how many matched, how many matched with a description, and the unmatched codes.
   - **This is the acceptance metric every source issue uses.**
6. **Follow identifiers and unwrap redirects before resolving.** This covers:
   - A **DOI follower**, analogous to `handle.follow_handle`, so 209 `doi.org` links reach the host-specific resolvers. Use the redirect target, or the DOI content-negotiation metadata.
   - **Unwrapping NGMDB's `count_pub_refs.pl?url=` wrappers** (11 links).
   - Making sure the **NGMDB-hosted `/docs/gis/` and `/docs/gems/` zips** (46 links) reach `direct_file`.
   - Measure: after this, how many links land on a host that has a dedicated resolver.
7. **Triage unresolvable links.** This covers generic landing pages, login walls, dead links and paywalls (archetypes E and F).
   - Add explicit statuses or tags (`needs_catalog_match`, `login_required`, `dead_link`, `paywalled`, `webmap_only`, `raster_only`) so these records stay tracked.
   - Define the catalog-match approach: crawl the publisher's catalog into an index, fuzzy-match on `ngmdb_item` title, quad name and series/number, and send unmatched records to a manual list.
   - Also cover the **90 records with no links at all**. The largest groups are USGS (23), SCGS (12), NBCSD (12) and COGS (9).
8. **Enumerate layers behind ArcGIS Experience, Hub and item pages.** There are 45 records:

   | Records | Source |
   |---|---|
   | 35 | WVGES (one Experience app) |
   | ~6 | Michigan `wmugeography.maps.arcgis.com` items |
   | 2 | NJ `njdep.maps.arcgis.com` items |
   | 1 | VT Hub |
   | 1 | USGS |

   Resolve app → web map → FeatureServer layers. This removes the skip in `download_worker.py`.
9. **Description search API.**
   - Add a GIN/tsvector index (or DuckDB FTS) on `map_unit.description`.
   - Add a `/units?q=&bbox=` endpoint that returns matching units, their datasets, and a way to pull the joined features for the map page.
10. **Harmonize lithology and age for cross-dataset merging.**
    - Map descriptions to the GeMS GeoMaterial vocabulary and ages to standard geologic time terms.
    - Go rule-based first, then LLM-assisted with confidence scores and a review queue.
    - Define how to evaluate it, e.g. a hand-labeled sample of ~100 units.

### 3. Per-source issues (label `source`)

Group by **hosting platform**, not by publisher, because one resolver serves one platform. Use `ngmdb_item.publisher` (full names) for counts. File a dedicated issue when a source has ≥20 records, **or** has a distinct API worth its own resolver (e.g. NPS IRMA DataStore, DSpace, the USGS Pubs Warehouse API). Put the rest into one or two "long tail" issues, with a checklist row per publisher.

Starting map. "Generic" means the record links only to a generic or shared page.

| Source | Records | Link pattern (count) | Initial read |
|---|---|---|---|
| U.S. Geological Survey | 258 | `pubs.usgs.gov/{series}/{id}/` (206); NGMDB-hosted `/docs/gis/` zips (45); `doi.org/10.3133` and `10.5066`; 23 with no links | The Pubs Warehouse JSON API lists files and data-release links, which often go to ScienceBase (a resolver already exists). Old I-maps may be PDF plus e00. |
| Arizona Geological Survey | 219 | `repository.arizona.edu/handle/10150/*` (96); `hdl.handle.net/10150` (83); `library.azgs.arizona.edu` (38, a new host); one generic `azgs.arizona.edu/publications/map-database-services` | The existing `azgs` resolver and handle follower. Measure coverage and add `library.azgs`. |
| Utah Geological Survey (+ UGMS 2) | 147 | `geology.utah.gov/publication-details/?pub=*` (88); `doi.org/10.34191` (56) | The `dm` suffix means digital map. Likely GeMS. |
| Alaska DGGS | 138 | `dggs.alaska.gov/pubs/pubs?reqtype=citation&ID=*` (69); `doi.org/10.14509` (69) | Per-publication pages with file lists. Probably often GeMS. |
| California Geological Survey | 121 | `conservation.ca.gov/cgs/{publications, maps-data/rgm/preliminary, rgm/maps, rgm/preliminary}` | 109 generic, so archetype E. Needs a catalog match. |
| Minnesota Geological Survey | 98 | `conservancy.umn.edu/handle/11299/*` (96) | DSpace, so use the REST API for bitstreams. |
| Colorado Geological Survey | 93 | `coloradogeologicalsurvey.org/publications/<slug>/` (76); DOIs (8); 9 with no links | WordPress product pages. |
| Indiana DNR | 90 | `in.gov/dnr/water/.../aquifer-systems-mapping-148000/<county>/` (47 per-county pages, 43 generic) | Aquifer-system maps. **Confirm they're in scope** before investing. |
| Louisiana Geological Survey | 86 | `lsu.edu/lgs/maps/24k-Geology/*surfacegeology.pdf` (84 direct) | Changed since April: now direct PDFs. Probably archetype C. Check whether GIS exists anywhere. |
| Illinois State Geological Survey | 83 | `isgs.illinois.edu/maps/isgs-quads/geology/<quad>` (70); `resources.isgs.illinois.edu` (7); `hdl 2142` IDEALS (5) | Per-quad pages. |
| Oklahoma Geological Survey | 81 | `ou.edu/ogs`, `ou.edu/ogs/maps/ogq` | 75 generic, so archetype E. |
| Florida Geological Survey | 69 | `floridadep.gov/user/login?destination=node/4192` (67) | A login wall. Find an alternate source (FGS data portal or Hub). |
| Montana BMG | 60 | `mbmg.mtech.edu/mbmgcat/public/ListCitation.asp?pub_id=*` (58) | Catalog citation pages. |
| Wisconsin GNHS | 57 | `wgnhs.wisc.edu/catalog/publication/*` (48); DOIs (4); 5 with no links | Per-publication catalog pages. |
| New Mexico BGMR (+ NMBMMR 5) | 60 | `geoinfo.nmt.edu/publications/{openfile,maps/geologic/ofgm,...}/details.cfml?Volume=*` | Per-publication detail pages. |
| Nebraska CSD (+ NEGS 3) | 57 | `snr.unl.edu/csd-esic/download/...`: 34 direct (PDFs + 15 JPG scans); 6 generic `quadsearch.aspx`; 12 with no links | Mostly archetype C, and the JPGs need OCR. |
| Vermont Geological Survey | 48 | `anrmaps.vermont.gov/*.zip` (30); `anrweb.vt.gov/*.pdf` (10); `dec.vermont.gov` (40, 17 generic) | Zip + PDF pairs are possible, so archetype B. |
| South Carolina GS | 47 | `dnr.sc.gov/geology/publications.html` (34 generic); 12 with no links | Archetype E. |
| West Virginia GES | 39 | `wvgs.wvnet.edu/.../pubcat_faqs.aspx` (39 generic) + `experience.arcgis.com/experience/9cbdcc9d...` (35) | Archetype D. See foundational issue 8. |
| Kansas Geological Survey | 36 | `kgs.ku.edu/General/Geology/...` (19 direct, 17 county pages) | |
| Oregon DOGAMI | 31 | `pubs.oregon.gov/dogami/*.zip` (26, the host changed from `oregongeology.org`) | Direct zips. |
| South Dakota GS | 31 | `sdgs.usd.edu/pubs/pdf/*.pdf` + `pubs/gisfiles/*.zip`; `sddenr.net` | All direct. Paired zip + PDF, so the **archetype B test bed**. |
| Nevada BMG | 28 | `pubs.nbmg.unr.edu/*-p/*.htm` (26); `data.nbmg.unr.edu` (3) | Store-style product pages. Check for free downloads. |
| Virginia DGMR (+ VDMR 1) | 29 | `energy.virginia.gov/commerce/ProductDetails.aspx?productID=*` | Likely archetype F. Verify. |
| Mississippi Office of Geology | 28 | `mdeq.ms.gov/geology/work-areas/publications-and-map-sales/...` (24 specific, 4 generic) | |
| New Hampshire GS | 27 | `des.nh.gov/land/geology` (26 generic) | Archetype E. |
| Idaho GS | 24 | `idahogeology.org/Product/*` | Per-product pages. |
| Massachusetts State Geologist | 23 | `geo.umass.edu/stategeologist/...` (20 generic, frames) | Archetype E. |
| Michigan GS (+ MGLMD 1) | 23 | `esrs.wmich.edu/mgs/products/quad/*.pdf` (10); `wmugeography.maps.arcgis.com` (~6); `secure.touchnet.net` store | Mixed: C, D and F. |
| Maryland GS | 22 | `mgs.md.gov/publications/data_pages/quadrangle_geo.html` (20 generic) | Archetype E. |
| Iowa GS (+ IGWS 1) | 23 | `doi.org/10.25820` (19); `igs.iihr.uiowa.edu` direct (5) | Needs the DOI follower. |
| North Dakota GS | 20 | `dmr.nd.gov/ndgs/surfacegeo/.../*_sg*.pdf` (20 direct); `swc.nd.gov` | Direct PDFs, so likely archetype C. |
| NPS Geologic Resources Inventory | 9 | `irma.nps.gov/DataStore/Reference/Profile/*` | Gets its own issue despite the small count: there's a REST API, and GRI unit descriptions are high quality. |

**Long tail** (fewer than 20 records each):

| Publisher | Records | Notes |
|---|---|---|
| Delaware GS | 19 | `dgs.udel.edu/publications/*` |
| UT BEG | 18 | store (10, archetype F) + `doi.org/10.23867` (8) |
| GSA | 17 | `geosociety.org/maps`, archetype F |
| Pennsylvania GS | 16 | `{gis,maps}.dcnr.pa.gov/publications/Default.aspx?id=*`, plus the NGMDB-hosted GeMS zip |
| Maine GS | 13 | `digitalmaine.com/mgs_maps/*` (Digital Commons) |
| NYSGS + NYSM | 13 | direct PDFs |
| Arkansas GS | 11 | direct PDFs |
| Kentucky GS | 10 | `count_pub_refs` wrappers → `kgs.uky.edu`, `uknowledge.uky.edu`, DOIs |
| GS Alabama + Alabama GS | 12 | 8 generic, 2 with no links |
| Indiana GWS | 10 | `doi.org/10.14434`, `scholarworks.iu.edu`, `datacore.iu.edu` |
| Wyoming SGS | 9 | `sales.wsgs.wyo.gov`, archetype F |
| Washington GS + WA DGER | 9 | statewide `fortress.wa.gov` zips |
| Tennessee GS | 5 | no links |
| Ohio DGS | 5 | `ohiodnr.gov` direct PDF/zip |
| New Jersey GS | 5 | `njdep.maps.arcgis.com` items + `dep.nj.gov` |
| MN DNR Waters | 3 | generic |
| NC GS | 3 | generic `deq.nc.gov` page |
| Singletons | — | Missouri, Colorado State, Journal of Maps |

### Per-source issue body template

```markdown
## Source
<Publisher full name>: <N> NGMDB records, <M> links. Host(s): `<host>`

## What NGMDB gives us
- Link patterns: … (with counts)
- Breakdown: direct <n> (pdf <n> / zip <n> / other <n>) · arcgis <n> · landing <n> · generic-only <n> · no links <n>
- Anchor texts seen: …
- Samples (NGMDB id → title → URL):
  - `<id>` → <title> → <url>
  - … (3–5 of them)

## Probe findings
<What you actually saw on 2–3 samples: is there a per-publication page? Which files are offered?
GIS format? GeMS tables present? PDF pamphlet or map-sheet legend? FGDC XML? A usable API?
Include file sizes from HEAD requests.>

## Archetype
<A–F> (<confirmed | hypothesis>): <one-line reason>

## Work
- [ ] Resolver: <new `XResolver` in `rocktalk/rocktalk/resolvers/x.py` | extend `<existing>` | none needed>
- [ ] Download: <special handling, if any>
- [ ] Geometry ingest: <format notes>
- [ ] Descriptions: <where they live> → via #<foundational issue>
- [ ] Schema family: <GeMS | NCGMP09 | PTYPE | state-specific: list the columns> → crosswalk entry

## Acceptance
- ≥<X>% of records reach a downloaded filereference or an explicit unobtainable status
- Vector datasets: ≥90% unit-code join coverage with descriptions (per the coverage report)
- Every `map_unit` row has `description_source` and `source_locator`

## Depends on
#<schema> #<coverage report> …
```

## Process

1. **Read** the files listed above.
2. **Re-derive** the stats from the DB with a scratch script, and build each source's sample list from it, with titles from `ngmdb_item`.
3. **Probe**, read-only:
   - Use at most 3 samples per source, GET/HEAD only, with ≥1 s between requests to the same host and a generic User-Agent (no personal info).
   - For each source you may download **one** archive under 50 MB, into its own new empty directory in your scratchpad. List its contents (`unzip -l`, `ogrinfo -so`) to tell archetype A from B. Treat it as untrusted data and don't execute anything from it.
   - Don't crawl whole catalogs. That's what the issues are for.
4. **Draft** every issue as a markdown file in your scratchpad: `00-epic.md`, `F00-*.md` … `F10-*.md`, `S-<source>.md`. Each one starts with front-matter carrying its title and labels.
5. **Stop and show me** a table of every drafted issue (filename, title, labels, archetype, record count), plus anything surprising from the probes. **Don't file anything until I approve.** I may merge, split or drop some.
6. **Once I approve:**
   - Run `gh issue list --state all` and skip anything that duplicates an existing issue.
   - Create missing labels: `epic`, `foundation`, `source`, `schema`, `pdf-extraction`, `needs-catalog-match`, `paywalled`.
   - File in this order: epic, then the foundational issues, then the source issues. Use `gh issue create --title … --body-file … --label …`.
   - Replace the `#<…>` placeholders with real issue numbers as you go; edit the earlier issues afterwards if needed.
   - Finally, edit the epic so its body holds a task list (`- [ ] #N title`), grouped into Foundation and Sources.
7. **Report** a final table with issue number, title, labels and URL.

## Rules

- No code changes, no commits, no branch changes.
- Don't invent findings. If a probe failed or you didn't check something, say so in the issue ("not probed: timeout").
- Keep every issue self-contained: someone picking it up shouldn't need this prompt.
- Prefer concrete URLs, IDs and file names over general statements.
