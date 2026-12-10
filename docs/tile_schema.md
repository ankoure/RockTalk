# The map's unit schema (schema version 2)

The map shows a unit without asking the API. Everything it needs comes
from one schema, written by `rocktalk/publish/build_tiles.py` into the tile archive
and three kinds of static file beside it. All of them are public, like the
tiles. Signing in is for reporting and for what the static files can't carry.

- **Code:**
  - `rocktalk/publish/tile_schema.py` defines what goes where.
  - `rocktalk/publish/geo_keywords.py` holds the keyword vocabularies and the parser.
  - `web/src/explore/unitFiles.ts` reads the files, and `MapPopup.tsx` shows them.
- **Started from:** the "Geologic Unit Keyword Schema" (2026-11-29). [Changes from it](#changes-from-the-keyword-schema-v1) lists what moved and why.

## Four places

| Where | Key in the bucket | Holds | Read |
|---|---|---|---|
| Polygons | `tiles/<release>/features.pmtiles`, `geology` layer | What the map draws and filters: ids, colour keys, one value per field | With the tiles |
| Units file | `tiles/<release>/units/<dataset_id>.json` | Each unit of one map, by the polygons' `unit_code`: name, description, every value its text mentions, thickness and clast statements, borrowed-from, unit group | On a click, once per map |
| `datasets.json` | `tiles/<release>/datasets.json` | Every map, by `dataset_id` | Once, after the tiles |
| `vocab.json` | `tiles/<release>/vocab.json` | Every field, its values and synonyms, the GeMS GeoMaterial names | Once |

**Why the polygons carry so little:** a vector tile keeps its own copy of every key and every distinct value it holds.
- The statewide and national maps cover millions of z12 tiles, so a long string on their polygons is repeated millions of times.
- In a test build (eastern Nebraska, with two continent-wide maps), tile bytes grew:
  - 21% at z10 for one value per keyword field;
  - 67% for the map's citation, URL and quadrangle on each polygon;
  - 6% more for descriptions.
- Text therefore lives in the files, and the polygons hold short values.

**Serving the files:**
- They're gzipped in the bucket (`Content-Encoding: gzip`), because CloudFront doesn't compress `/tiles/*` (the tiles are gzipped already).
- Locally, `build_tiles.py --out features.pmtiles` writes them to `features.files/`.
- `--upload` puts them beside the archive's key (`api.releases.files_key`).
- `publish_release.py --tiles-from` copies them along with the archive.
- The API answers the same paths for development, from the bucket or from `TILES_PATH`'s `features.files/`.
- An archive built before the files has none. The web app then asks `/features/at`, as before.

## Polygon fields

Existing fields, unchanged:
- `dataset_id`, `unit_code`, `classification`;
- `geomaterial_key` (GeMS GeoMaterial hierarchy key, the lithology colours);
- `age_min_ma`, `age_max_ma` (the age colours);
- `unit_group`, `minzoom`.

Added:

| Field | Type | Meaning |
|---|---|---|
| `age` | text | The harmonised age interval by name, oldest first: "Illinoian to Holocene". Same source as `age_min_ma`/`age_max_ma` (`harmonize/age.py`, ICS chart plus North American stages) |
| `unit_kind` | `surficial` / `bedrock` / `mixed` | From `geomaterial_key`: 01.01 sediment and 06.03 made land are surficial; 01.02, 03, 04, 05 and 06.02 rock are bedrock; 02 and 06.01 are mixed. Without a GeoMaterial: the map's classification, if surficial or bedrock |
| `genesis` … `thickness_desc` | text | The primary value of each keyword field (below) |
| `formation` | text | The stratigraphic name in the unit's name: "Peoria Loess", "Kaibab Formation" |
| `thickness_min_ft`, `thickness_max_ft` | number | The first thickness statement in the description, in feet. A minimum with no maximum ("more than 50 ft") has only `thickness_min_ft` |
| `clast_max_ft` | number | The largest clast size the description states |
| `fields_source` | text | Where the values came from: `rules-v2` now, `hand` for units you've labelled (#241) |

A field with no value is left out. The numbers can be filtered on, for example `[">=", ["get", "thickness_max_ft"], 20]`. Each text field holds one value, so `==` filters are exact.

## Keyword fields

Each field is a list of groups. The first term of a group is the canonical value, and the rest are synonyms (`geo_keywords.KEYWORDS`; `vocab.json` lists them all). A term belongs to one field only: "Landslide" is a genesis and never a landform, and a test checks this.

| Field | What it says | Applies to |
|---|---|---|
| `genesis` | How the unit formed: Alluvium, Till, Glaciofluvial, Glaciolacustrine, Eolian, Lacustrine, Landslide, Colluvium, Coastal, Marine, Wetland, Residual, Volcanic, Artificial, Bedrock, … | All |
| `landform` | Its shape: Moraine, Esker, Kame, Drumlin, Terrace, Floodplain, Fan, Dune, Plain, Karst, … | All |
| `material` | Texture or material name, with grain size: Silty Clay, Fine Sand, Gravel, Diamicton, Peat, Marl, … | All |
| `gradation` | Sorting. Well Graded (= poorly sorted, unsorted), Poorly Graded (= well sorted), Moderately Sorted. The inversion is intentional | All |
| `structure` | Bedded, Cross-bedded, Laminated, Massive, Stratified, Varved, Fractured, … | All |
| `consolidation` | Unconsolidated, Semi-consolidated, Consolidated, Cemented, Indurated; Compact and Not Compact for sands only | All |
| `density` | Very Loose … Very Dense | Sand and gravel |
| `consistency` | Very Soft … Very Hard | Clay |
| `plasticity` | Low Plasticity (Lean), High Plasticity (Fat) | Clay |
| `chemistry` | Calcareous, Noncalcareous, Gypsiferous, Saline, Ferruginous, Siliceous, … | All |
| `drainage` | Well Drained … Very Poorly Drained, Not Drained | All |
| `topography` | Flat, Gentle/Moderate/Steep Slope, Undulating, Subdued | All |
| `uscs` | Unified Soil Classification code | All, see the USCS rule below |
| `hazard` | Expansive, Collapsible, Liquefaction, Slope Instability, Subsidence, Flooding, Erosion | All |
| `thickness_desc` | Thin Cover, Thick Cover, Variable Thickness | All |
| `lithology` | Rock and mineral names the text mentions | Units file only |
| `rock_descriptor` | Rock texture and fossil terms: Aphanitic, Cherty, Exogyra, … | Units file only |

"Applies to" is enforced. A value outside its materials is dropped: "dense black basalt" has no density, and "stiff sand" no consistency. The test is the unit's materials and USCS codes.

### Primary value and mentions

A unit's **primary** value of a field comes first, from these columns in this order:
1. its name, then its full name;
2. its stated age, then its stated lithology;
3. the first sentence of its description.

That value is what the unit *is*, and it goes on the polygon.

Its **mentions** are every value in all of its text, in order. They go in the units file. A description says what lies under and beside a unit too ("overlies till", "derived from bedrock"), so mentions are context, not facts about the unit.

**Measured** against 3,714 GeMS units whose GeoMaterial the publisher supplied (`geomaterial_method = 'source'`):

| Genesis taken from | Has one | Agrees when it has one |
|---|---|---|
| Primary (name and first sentence) | 79% | **91%** |
| First value anywhere in the text (schema v1) | 87% | 86% |
| Values found only in later sentences | | about 36% |

Mentions average 0.65 values per unit that disagree with the publisher's GeoMaterial. Many of the remaining disagreements are the reference's own (outwash the publisher labelled till).

### Text rules

- **Hyphens (rule 20240315):** every dash, colon and pipe becomes a space, in the text and in the terms alike. "Semi-consolidated" matches "semi consolidated", and "10-30 ft" reads as "10 30 ft". Accents are stripped, curly quotes straightened and ligatures spelt out. Matches still point into the original text.
- **Whole words only:** "Sand" never fires inside "Sandstone".
- **Longest phrase first:** each stretch of text is claimed by one term per field. "Very dense silty sand" is Very Dense and Silty Sand, not also Dense, Silt or Sand.
- **USCS:** codes (CL, SP-SM, GP/GC) count only in capitals, and only in a text that names the Unified Soil Classification ("Unified", "USCS", "ASTM"). Without that, "SW" is a direction and "SC-33B" a sample. The engineering names ("lean clay", "poorly graded sand with silt") count anywhere. Geologic texture words ("silty clay") imply no USCS code.
- **Thickness:** a measurement counts only with a thickness word in its clause ("thick", "thickness", "thins", "depth").
  - Next to "diameter", "across", "clasts", "boulders" and the like, it's a clast size.
  - Next to "above", "below", "altitude", "high", "long" and the like, it's dropped.
  - A conversion in parentheses ("3 m (10 ft)") is the same measurement and is dropped.
  - "m.y." isn't metres, and "2 in places" isn't inches.
  - Feet: 1 m = 3.28084 ft, rounded to 0.1 ft.
- **Formation:** a capitalised name followed by a rank or lithology word ("Formation", "Member", "Loess", "Sandstone", …) in the unit's name. Leading age and descriptive words are dropped ("Upper Kaibab Formation" gives "Kaibab Formation").
- **Stored descriptions:** colons and pipes become " - " (`clean_description`).

## The units file

```json
{"dataset_id": "22b4a773-…", "units": {
  "Qal": {
    "name": "Flood-plain and stream-channel alluvium (Holocene to Illinoian?)",
    "geomaterial": "Alluvial sediment, mostly coarse-grained",
    "description": "Alluvial deposits adjacent to the Missouri River …",
    "description_source": "pdf_text",
    "mentions": {"genesis": ["Alluvium", "Bedrock", "Artificial"],
                 "landform": ["Floodplain", "Channel", "Valley"], "lithology": ["Lignite"]},
    "thickness": [{"text": "8-34 m", "min_ft": 26.2, "max_ft": 111.5}],
    "clasts": [{"text": "0.3-3 m.", "min_ft": 1.0, "max_ft": 9.8}],
    "group": {"id": 7, "datasets": ["22b4a773-…", "92a9918f-…"]},
    "fields_source": "rules-v2"}}}
```

- **Other keys a unit can have:**
  - `full_name`, `age_text` and `lithology_text`, as the source states them;
  - `description_from` (`dataset_id`, `label`, `unit_code_norm`) when the description is borrowed from a neighbouring map (#224).
- **Which unit a code gets:** the one `/features/at` gives. That's its best row, a described unit before an undescribed one in a composite label, and a neighbouring map's description where it has none of its own.

## datasets.json

```json
{"built_at": "…", "schema_version": 2, "datasets": {"22b4a773-…": {
  "title": "…", "authors": "…", "publisher": "…", "series": "…", "publication_date": "2002",
  "classification": "mixed", "minzoom": 8, "feature_count": 768,
  "source_map_scale": "1:100,000", "scale_denominator": 100000, "map_scale": "1:100K",
  "quadname": "Ashland East, Nebraska", "website_url": "https://ngmdb.usgs.gov/…",
  "citation": "Authors, 2002, Title: Publisher, Series, scale 1:100,000.",
  "extent": [-96.5, 41.0, -95.75, 41.5],
  "text_public": true}}}
```

- `extent` is the map's bounding box (west, south, east, north): "Go to a place" zooms to it when a map's title is chosen.

- `quadname` is read from the title: it names a quadrangle in 1,058 of 1,518 titles.
- `text_public` says whether the map's units file carries descriptions.

## places.json

The names the map's "Go to a place" field matches in the browser, so nothing typed is sent anywhere. `build_places.py` writes it, and `build_tiles.py --places` puts it beside the tiles (`publish_release.py publish --places` for a release's). It changes only when a source does, so it is built now and then, not with each tile build.

```json
{"built_at": "…", "schema_version": 1, "sources": ["…"],
 "state_codes": ["AK", "AL", "…"],
 "states":   [["Vermont", 49, -73.375, 42.75, -71.5, 45.125]],
 "counties": [["Addison County", 49, 44.031, -73.141, 8]],
 "towns":    [["Montpelier", 49, 44.266, -72.572, 12]],
 "quads":    [["Montpelier", 49, 44.313, -72.563]]}
```

- The second value of each row is an index into `state_codes`.
- A state has its extent (west, south, east, north); a county and a town have a point (latitude, longitude) and the zoom that shows them, from their land area; a quadrangle has its cell's centre.
- Towns are the Census Bureau's incorporated places and census-designated places, without their legal description ("Abbeville city" is "Abbeville"); where two in a state share a name, the larger is kept.
- Quadrangles are the USGS 7.5-minute cells, Alaska's included.
- About 100,000 names: 3.5 MB, 0.9 MB gzipped. The app fetches it when the field is first used.
- A build without `--places` has no file. The field then knows map titles (from `datasets.json`) and coordinates, and says so.

## Terms: what stays out

Anyone can download the tiles and their files. So text a source's terms don't let us redistribute stays out of all of them:
- the description;
- the quoted text of thickness statements.

`api.catalog.exportable_ids` decides, the rule exports use (#182, `docs/data_terms.md`): public-domain and attribution sources, and restricted ones whose publisher gave permission.

Values the parser read from that text (a genesis, a thickness in feet) do go in, as facts about the unit. A signed-in user still gets the description from `/features/at`, behind the popup's "Show the description" button.

Still open (decisions for the owner):
- whether derived values for restricted maps should be public;
- whether restricted and unknown maps' polygons, already in the public tiles, should be outlines only;
- whether signed-in users should see restricted text.

## Public explore, sign-in for the rest

Public, with no API call:
- the tiles and the three files;
- the whole popup, apart from the raw source attributes.

Behind the sign-in (`/api/*`):
- `/report`, exports, saved reports;
- `/units` search;
- the raw source attributes and restricted descriptions (`/features/at`).

Also public: `GET /api/release`, which says where the current release's tiles and files are.

The web app asks `/features/at` only when a user opens "Source attributes", or asks for a description the files can't carry. Explore is open to everyone: signed out, it asks no `/api/*` endpoint but `/release`, and where a feature needs an account (a box's report, search, source attributes, a restricted description) it offers the sign-in instead.

## Hand labels (#241)

The fields are meant as the targets of the hand-labelling scheme. A unit you've labelled replaces the rule values field by field, and its `fields_source` becomes `hand`.

| #241 label | Field |
|---|---|
| AGE | `age` |
| THICKNESS | `thickness_min_ft`, `thickness_max_ft` |
| DEPOSITION | `genesis` |
| LITHOLOGY | `material` and `lithology` |
| CONSOLIDATION | `consolidation` |
| CLAST | `clasts` / `clast_max_ft` |
| HAZARD | `hazard` |
| PART | no field yet ("the upper part is …"). It's what would tell a unit's own thickness from a part's |

The label scheme has no landform, chemistry, drainage or engineering labels.

## Changes from the keyword schema (v1)

| v1 field | Now |
|---|---|
| `age`, `bedrock_age` | `age`: the harmonised interval by name, one vocabulary (the ICS chart plus North American stages) |
| `deposition_method_env` | `genesis` |
| `deposition_description` | `structure` (Cemented and Consolidated moved to `consolidation`; Organic, Marl and Cobbles to `material`) |
| `relative_density_sg_desc` | `density` (now enforced: sand and gravel only) |
| `consistency_sc_desc` | `consistency` |
| `plasticity_sc_desc` | `plasticity` |
| `gradation_sg_desc` | `gradation`, sorting only (grain size is in `material`; bare Fine/Medium/Coarse dropped) |
| `compaction_all_desc` | `consolidation` |
| `chemical_desc` | `chemistry` (Karst moved to `landform`, Lime dropped, Noncalcareous added) |
| `uscs_classification` | `uscs`: codes only where the text names USCS; no codes inferred from texture words; R and WR dropped |
| `material` | `material` (Loess moved to `genesis`; Silty Sand, Clayey Sand and Sandy Silt added) |
| `material_depth_ft` | `thickness_min_ft`, `thickness_max_ft` (numbers); every statement is in the units file |
| `material_depth_desc` | `thickness_desc` (Deep, Thicker, Thinner and Thickness dropped) |
| `landform_type` | `landform`, shapes only (Landslide, Beach, Bedrock, Wetland, Volcanic and Talus are genesis; Water/River/Lake dropped) |
| `landform_topography_description` | `topography` |
| `drainage_description` | `drainage` (soil drainage classes added; Ponds dropped) |
| `formation` | `formation`, from the unit's name |
| `bedrock_type` | `lithology` (units file) |
| `bedrock_descriptor` | `rock_descriptor` (units file) |
| `bedrock_origin` | `unit_kind` and the GeoMaterial hierarchy |
| `unit_description` | `description` in the units file |
| `unit_description_1` | none (no source) |
| `unit_label` | `unit_code` |
| `map_scale`, `quadname`, `website_url`, `citation` | `datasets.json` |
| none | `unit_kind`, `hazard`, `clast_max_ft`, `fields_source` |

The open questions of v1, as answered here:

| v1 question | Answer |
|---|---|
| Outwash and Meltwater | Glaciofluvial |
| Glaciolacustrine | Its own value |
| Fan | A landform only (alluvial fan deposits are Alluvium) |
| Unsorted | Well Graded |
| "up to 10 or 20 ft" | Stays 10–20 |
| "more than 50 ft" | Only `thickness_min_ft` |
| Generic words (Medium, Fine, Wind, Water, Waste, Lime, Basic) | Gone |
| Hard | Clay only |
| "1 in 10" | Not inches |
