# Report outputs: polygon exports and a summary page (#187)

A report on a box can produce these files besides today's `/report` JSON.
`rocktalk/api/outputs.py` writes them, and its docstring has the details.

| Format | File | What it holds |
|---|---|---|
| `gpkg` (default) | `geology.gpkg` | GeoPackage, layer `geology`: every polygon in the box, cut to the box, with its unit and source map |
| `geojson` | `geology.geojson` | The same layer as RFC 7946 GeoJSON |
| `shp` | `geology_shp.zip` | The same layer as a shapefile, with a README.txt that lists the fields |
| `summary` (default) | `summary.html`, `summary.json` | A page for people, and the data behind it |

## The polygon layer

One row per polygon, in EPSG:4326 longitude/latitude, as MultiPolygons. A
polygon that crosses the box's edge is cut to it. Lines in the parquets,
such as contacts, are left out.

| Column | Shapefile | Holds |
|---|---|---|
| `dataset_id` | `dataset_id` | The source map (`/report`'s dataset `id`) |
| `unit_code` | `unit_code` | The unit code as the source polygon carries it |
| `unit_id`, `unit_name`, `full_name` | `unit_id`, `unit_name`, `full_name` | The map unit that code belongs to, by `/report`'s rules; empty when no unit has the code |
| `age`, `age_min_ma`, `age_max_ma` | same | The source's age text, and the harmonised interval in Ma (#12) |
| `lithology`, `geomaterial` | `lithology`, `geomateria` | The source's lithology, and the GeMS GeoMaterial it was harmonised to |
| `description`, `description_source` | `descr`, `descr_src` | The unit's description, in full, and where it came from |
| `unit_group` | `unit_group` | For a unit its publisher mapped on several neighbouring maps (#222), a number those maps' polygons share, so the unit can be dissolved across sheet edges. Ids hold within one data release; empty for a unit on one map |
| `canonical_description` | `canon_desc` | For such a unit, the cleanest copy of its text (#221), which can be another map's; empty otherwise |
| `map_title`, `map_authors`, `map_publisher`, `map_series`, `map_date`, `map_scale`, `map_classification`, `map_url` | `map_title`, `map_author`, `map_publ`, `map_series`, `map_date`, `map_scale`, `map_class`, `map_url` | The source map's citation fields |
| `source_layer`, `source_attrs` | `src_layer`, `src_attrs` | The polygon's layer and attributes in the source data (JSON) |
| `area_km2` | `area_km2` | The polygon's area inside the box, on the WGS84 ellipsoid |

A shapefile limits field names to 10 characters and text to 254
characters (#1), so in `geology_shp.zip` long descriptions and attributes
are cut. GeoPackage is the default for that reason.

## Which maps the exports include

The GeoPackage, GeoJSON and shapefile redistribute the data, and RockTalk
being free and sponsor-funded (#181) doesn't change what a publisher's
copyright allows. So they hold only the maps whose terms allow it, as
`catalog.exportable_ids` reads them from #182's `dataset_terms` and
`publisher_terms` (`docs/data_terms.md`):

- `public_domain` and `attribution` maps;
- `restricted` maps whose publisher has given permission (`decision` =
  `permitted` in `rocktalk/publish/publisher_terms.csv`).

Maps whose terms are `unknown`, or restricted without permission, are left
out. On 2026-11-22 that was about 44% of polygons, mostly AZGS, UGS, MGS and
CGS, until their publishers answer. The summary still covers them, as the
map does, and marks each one *not in the exports*; `Outputs.withheld` lists
their ids for the job record. A catalog without the #182 tables (migration
025) allows no map in the exports: they fail closed.

## The summary

`summary.html` stands alone: no scripts and no external files, and it prints
one source map per page. It has one section per map that has polygons in the
box, most detailed (largest scale) first. Each section has:

- the map's citation: authors, year, title, publisher, series, scale and URL;
- what share of the box it covers;
- an SVG image of its polygons in the box, coloured by GeoMaterial as on
  the web app's map, labelled with unit codes where they fit, with a scale bar;
- its units, ordered by share of the box, with age, lithology and area;
- their descriptions, with where each came from. Descriptions read by OCR or
  a language model are marked "machine-read";
- under a description that has a record (#236, `docs/nlp/models.md`), the
  unit's thickness range, depositional environment and hazards, each with
  the sentence it came from, and whether a person labelled it or a model
  read it (and which model). `summary.json`'s units carry it as `record`.

Overlapping maps are summarised separately, so no ground is counted twice
within a section. `summary.json` holds the same data. Its units also carry
the raw codes that make them up (`Qal` and `Qal?` count as unit `Qal`),
`share_of_map` and `group_id`.

Before the sections, *Units on several maps* lists each unit that its
publisher mapped on two or more of the maps in the box (a unit group, #222),
once: its maps, and its area and polygons summed over them
(`summary.json`'s `unit_groups`). Where those maps overlap, the overlap
counts under each.

There is no PDF. A browser prints the page to one; a server-side PDF would
need a renderer such as WeasyPrint, along with its system libraries in the
image. #181 decides whether that's needed.

## Running it

Without the job queue, from a checkout with `.env`:

```sh
uv run python rocktalk/ops/report_outputs.py --bbox=-71.2,42.3,-71.0,42.4 --out /tmp/report
uv run python rocktalk/ops/report_outputs.py --bbox=... --format gpkg --format shp --format summary --out /tmp/report
```

From a workstation, the parquet row groups in the box come out of S3 as
egress. So the script refuses boxes over 2,500 km² unless you pass
`--max-area-km2`.

## For the report worker (#185)

```python
from rocktalk.api.outputs import build_outputs

result = build_outputs(engine, duck_cursor, box, out_dir,
                       feature_url=lambda key: f"s3://{BUCKET}/{key}",
                       formats=params.get("formats"),
                       classification=params.get("classification"))
for f in result.files:   # f.name, f.content_type, f.bytes
    s3.upload_file(out_dir / f.name, BUCKET, f"reports/{report_id}/{f.name}",
                   ExtraArgs={"ContentType": f.content_type})
# result.features and result.datasets_read go into the report's metrics.
```

- The DuckDB connection must belong to the job alone, since the outputs are
  built in temp tables on it. A cursor of the API's shared connection works.
  `build_outputs` turns on `geometry_always_xy` for it, which none of the
  API's other queries depend on.
- `parse_formats` (which `build_outputs` also runs) raises `ValueError` on a
  format it doesn't know. Call it at submit time, so a bad format is a 400.
- Once `GET /reports/{id}` serves these files, `/report?geometry=true` can
  go: the GeoPackage replaces it. Until then it stays.

## Measured

Measured on 2026-11-22 on a workstation, reading S3 and Crunchy Bridge over a
home connection:

| Box | Polygons | Formats | Time | Peak RSS | Sizes |
|---|---|---|---|---|---|
| 7 km², Boston | 41 | all | 4.4 s | | gpkg 213 KB, html 77 KB |
| 183 km², Boston | 1,109 | all | 6.6 s | 600 MB | gpkg 3.2 MB, GeoJSON 4.0 MB, shp zip 1.0 MB, html 643 KB |
| 841 km², Boston | 9,444 | gpkg + summary | 10.2 s | 816 MB | gpkg 27 MB, html 2.8 MB |

The 841 km² box takes in a 1:24,000 Massachusetts polygon with 965,000
vertices. Cutting it with `ST_MakeValid` first took 13 s and 1.7 GB more, so
the cut runs on the polygon as it is and makes it valid only if GEOS
refuses.
