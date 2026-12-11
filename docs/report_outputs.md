# Report outputs: polygon exports and a summary page (#187)

A report job can make these files besides its JSON result: ask for them in
`POST /api/reports`'s `formats`, and download them from `GET
/api/reports/{id}`'s `files` once it's done (see [Report jobs](#report-jobs)
below). `rocktalk/api/outputs.py` writes them, and its docstring has the
details.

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

There is no PDF. A browser prints the page to one (one source map per page);
a server-side PDF would need a renderer such as WeasyPrint, with its system
libraries in the worker's image. #181 closed without asking for one.

## Report jobs

```sh
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"minx": -71.2, "miny": 42.3, "maxx": -71.0, "maxy": 42.4, "formats": ["summary", "gpkg"]}' \
  https://rocktalk.andrewkoure.com/api/reports
curl -s -H "Authorization: Bearer $TOKEN" https://rocktalk.andrewkoure.com/api/reports/<id>
# when done: "files": [{"format": "gpkg", "name": "geology.gpkg", "bytes": ..., "download_url": ...}, ...]
```

1. `POST /api/reports` validates `formats` and stores them in the report's
   parameters, in `FORMATS` order and each once, so the same files asked for
   in another order are the same report. Any format puts the box under the
   geometry cap (`REPORT_JOB_MAX_AREA_KM2`, 10,000 km²): the summary cuts and
   measures every polygon too. A report without `formats` has the parameters
   and the queue message it had before files existed.
2. The Lambda worker (`report_job.run_job`) builds the JSON result as
   before, then calls `build_outputs` on the same DuckDB connection and the
   job's data release. Each file is uploaded to
   `s3://$BUCKET_NAME/reports/<id>/<name>` and deleted as soon as it's
   written, so `/tmp` (`report_worker_tmp_mb`) holds one at a time. The
   timer that stops a job before Lambda's limit stops the files' queries
   too.
3. The status and the `report` row's `outputs` (migration 034) list each
   file's format, name, key, type and size, and the maps the polygon files
   leave out (`withheld`).
4. `GET /api/reports/{id}` signs a link to each file (`files`), and lists
   the withheld maps (`withheld_datasets`). Links save as
   `rocktalk-report-<id>-<name>`; `summary.html` opens in the browser.

The web app's *Save report* (Explore) offers the four formats, with the
summary page and GeoPackage ticked, and the report's page has a button for
each file. It no longer asks for `geometry=true`: the GeoPackage and GeoJSON
replace the polygons in the JSON.

`build_outputs` needs nothing beyond the worker image's packages: the lookup
tables go into DuckDB as one JSON parameter (`from_json`), not through
pyarrow. It drops its temp tables when it's done, since a warm worker runs
its next job on the same connection.

## Running it

Without the job queue, from a checkout with `.env`:

```sh
uv run python rocktalk/ops/report_outputs.py --bbox=-71.2,42.3,-71.0,42.4 --out /tmp/report
uv run python rocktalk/ops/report_outputs.py --bbox=... --format gpkg --format shp --format summary --out /tmp/report
```

From a workstation, the parquet row groups in the box come out of S3 as
egress. So the script refuses boxes over 2,500 km² unless you pass
`--max-area-km2`.

Calling `build_outputs` from elsewhere:

- The DuckDB connection must belong to the caller alone, since the outputs
  are built in temp tables on it. `build_outputs` turns on
  `geometry_always_xy` for it, which none of the API's other queries depend
  on.

`/report?geometry=true`, and `geometry` on report jobs, stay for API clients
that use them. The web app doesn't ask for them any more.

## Measured

Measured on 2026-11-22 on a workstation, reading S3 and Crunchy Bridge over a
home connection:

| Box | Polygons | Formats | Time | Peak RSS | Sizes |
|---|---|---|---|---|---|
| 7 km², Boston | 41 | all | 4.4 s | | gpkg 213 KB, html 77 KB |
| 183 km², Boston | 1,109 | all | 6.6 s | 600 MB | gpkg 3.2 MB, GeoJSON 4.0 MB, shp zip 1.0 MB, html 643 KB |
| 841 km², Boston | 9,444 | gpkg + summary | 10.2 s | 816 MB | gpkg 27 MB, html 2.8 MB |

On 2026-12-11, a whole job through the worker's own code (`run_job` with
`lambda_worker.State`, release 20261209-164703), the same way, writing to a
local directory instead of the bucket:

| Box | Polygons | Formats | JSON result | Files | Job | Peak RSS | Sizes |
|---|---|---|---|---|---|---|---|
| 183 km², Boston | 1,109 | all | 3.7 s | 2.1 s | 5.8 s | 691 MB | gpkg 3.5 MB, GeoJSON 4.3 MB, shp zip 1.0 MB, html 645 KB, json 39 KB |
| 93 km², Phoenix | 8 | all | 2.4 s | | 3.5 s | 477 MB | |

The 841 km² box takes in a 1:24,000 Massachusetts polygon with 965,000
vertices. Cutting it with `ST_MakeValid` first took 13 s and 1.7 GB more, so
the cut runs on the polygon as it is and makes it valid only if GEOS
refuses.
