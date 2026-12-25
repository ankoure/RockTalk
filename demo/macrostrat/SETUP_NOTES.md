# Standing up a local Macrostrat for map ingest

Notes from an outside contributor's first setup, on 2026-12-11, against
`UW-Macrostrat/macrostrat` at `98e32b9` (2026-12-10). Ubuntu, Docker 29,
`uv`, Python 3.12. Nothing in the Macrostrat repo was edited.

**Short version:** a database can be built from scratch. `macrostrat schema
provision` on an empty database took 19 seconds, the reference tables load
from the public API, and the GeMS ingest, processing, export and package
import all ran. `local-root/README.md` ("cannot be created from scratch") is
out of date.

## Steps that worked

```sh
# 1. Code and CLI
git clone https://github.com/UW-Macrostrat/macrostrat.git
cd macrostrat
git submodule update --init --depth 1      # needed before uv sync (snag 1)
uv sync                                    # CLI at .venv/bin/macrostrat

# 2. Database: their image, run on its own (no compose stack)
docker build -t macrostrat-local-db:h3 base-images/database     # ~10 min, h3 compiles
docker run -d --name rocktalk-macrostrat-demo-db \
  -p 127.0.0.1:54391:5432 \
  -e POSTGRES_USER=macrostrat-admin -e POSTGRES_PASSWORD=<local password> \
  -e POSTGRES_DB=macrostrat \
  -v rocktalk-macrostrat-demo-db:/var/lib/postgresql/data \
  macrostrat-local-db:h3

# 3. Config: demo/macrostrat/macrostrat.toml (gitignored), from macrostrat.example.toml.
#    Only env_class = "local" environments, on localhost.
export MACROSTRAT_CONFIG=$PWD/demo/macrostrat/macrostrat.toml MACROSTRAT_ENV=local

# 4. Schema, then reference tables
macrostrat schema provision                       # 1975 changes applied, 19 s
uv run python demo/macrostrat/load_reference.py   # from /api/v2/defs/*?all

# 5. Maps (RockTalk side)
uv run python demo/macrostrat/inventory.py        # rocktalk_gems.csv
uv run python demo/macrostrat/match_coverage.py   # coverage_match.csv
uv run python demo/macrostrat/plan_ingest.py --fetch        # pilot maps; --fetch-all for the rest
uv run python demo/macrostrat/ingest_maps.py --batch pilot              # Arizona
uv run python demo/macrostrat/ingest_maps.py --batch pilot --prefix cgs # Colorado pilot
uv run python demo/macrostrat/ingest_maps.py --batch rest --prefix cgs  # the other 31
uv run python demo/macrostrat/compare.py          # counts, description_additions.csv
demo/macrostrat/roundtrip.sh                      # export, re-import, compare (Arizona)
demo/macrostrat/roundtrip.sh cgs colorado_gems    # the same for Colorado
```

The database user must be named `macrostrat-admin` and be a superuser:
`schema/core/0000-roles.sql` grants roles to that name, and
`0000-globals.sql` creates extensions.

## What the per-map ingest runs

`ingest_maps.py` calls their CLI for every step it can:

| Step | Command |
|---|---|
| Stage the GeMS database, with the DMU joined | `macrostrat maps ingest <slug> <gdb> --pipeline gems --meta-path <gdb> --merge-key mapunit` |
| Citation metadata | `macrostrat maps staging normalize add-metadata-csv metadata.csv` |
| Standard columns, geometry repair | `macrostrat maps sources normalize <slug>` |
| Omit every layer that isn't a GeMS map layer (snags 8, 12) | `macrostrat maps staging normalize --slug <slug> --layer polygons omit-source-layer --source-layer DataSourcePolys --source-layer …` |
| Copy to `maps.*`, legend, matching, lookup | `macrostrat maps process pipeline <slug>` |
| Boundaries and topology | `macrostrat bounds build`, `macrostrat topo update` |
| Package | `macrostrat maps export out.gpkg 'azgs-*'`, `macrostrat maps ingest out.gpkg` |

Two things are done in SQL from the script, because no CLI command reaches
them without object storage (snag 4): `maps.sources.scale` / `ingested_by`,
and the `maps_metadata.ingest_process` row.

## Snags, in the order they came up

1. **`uv sync` fails on a fresh clone.** `macrostrat-radosgw-admin` is an
   editable dependency in `submodules/storage-admin`, which is empty until
   `git submodule update --init`. The README's install section doesn't
   mention submodules. The error names the package, not the cause.
2. **`local-root/README.md` says the database can't be created from
   scratch.** It can: `schema provision` on an empty database works. The
   README still points to `macrostrat db restore <dump-file>`.
3. **Provision prints errors that are harmless here but look alarming.**
   27 lines of "does not exist" in the output and "13 unsafe changes
   skipped" at the end, with exit code 0:
   - roles the operator creates in the cluster (`macrostrat-reader`,
     `rockd-reader`, `xdd-writer`, `logs-writer`, `postgres`);
   - foreign server `elevation` and its table `public.srtm1`;
   - `audit.enable(...)`, 11 times;
   - schema `temp`, 5 times;
   - `column r.source_id does not exist` in
     `map_bounds_topology.get_topological_map_layer`
     (`map_bounds.map_layer r`). This one looks like a real ordering or
     definition problem, not a missing cluster fixture.
   A short "expected on a local build" list in `schema/README.md` would
   save a newcomer the reading.
4. **`macrostrat maps staging ingest`, the maintained path, needs object
   storage.** It ends with `cmd_upload_dir`. It also derives the slug from
   `--prefix` and the folder name, and reads citation metadata from a
   `metadata.csv` beside the data. Without storage the fallback is
   `macrostrat maps ingest`, which stages the layers and stops. What
   `staging ingest` does around it is inline SQL in `cli.py` (set `scale`
   and `ingested_by`, insert the `ingest_process` row), so an outside script
   has to repeat it. A `--no-upload` flag on `staging ingest`, or the glue
   as a function taking a `db`, would close this.
5. **`add-metadata-csv` can't set `scale`.** `METADATA_FIELDS` has
   `scale_denominator` but not the `scale` enum, which `maps process`
   needs. `staging ingest` hardcodes `scale = "large"`.
6. **A slug over 41 characters crashes the ingest.** `to_postgis` names the
   staging index `idx_<prefix>_polygons_geometry`, and Postgres identifiers
   stop at 63 characters. `azgs-118810-lower-agua-fria-river-calderwood-butte`
   (50) failed with SQLAlchemy's `IdentifierError`, after the `maps.sources`
   row had been inserted. `check_slug` could refuse it up front.
7. **`macrostrat maps sources delete <slug> --all-data` can't delete a
   processed map.** It deletes the features, staging tables and
   `ingest_process` row, then fails on `legend_source_id_fkey`
   ("still referenced from table legend") and leaves the `maps.sources` row
   and its legend. The error is printed among the SQL echo and is easy to
   miss. Re-ingesting
   under the same slug recovers it.
8. **`maps ingest` reads every spatial layer of a GeMS database into one
   polygons table**: `DataSourcePolys`, cross-section `CS?MapUnitPolys`,
   and so on. Ives Peak staged 1,350 polygons for a 1,345-polygon map, Thorn
   Peak 523 for 517. `omit-source-layer` fixes it, but `maps ingest` doesn't flag it
   (there is an `extra-poly-layers` tag in `staging_normalize.py`; I didn't
   see it set on this path). `maps.sources.features` keeps the staged count
   (1,350), not the count in `maps.polygons`. Their comment in
   `commands/ingest.py` says per-dataset exclusions live in
   `Maps/Arizona/ingest.py` in `data-integration`, which is not in this repo.
9. **`topo update` nodes nothing for a new map.** "Maps 0 checked, 0
   noded". The maps aren't members of a registered layer (`carto-large`)
   in a fresh database, and I didn't find the step that places them. Bounds
   were built (`map_bounds.map_area` has a row per map). Worth five minutes
   on Monday.
10. **Unit matching is skipped**: "source does not intersect any columns".
    Expected, since `macrostrat.cols` / `units` are empty (see below).
11. **`maps process pipeline` refuses a map whose DMU has no lithology.**
    "Refusing to insert: lith is null on all 1078 polygons" on Stockton Hill
    (AZGS) and on five CGS maps (Gunnison, Park, Lake and Saguache Counties,
    Loveland); `GeoMaterial` is empty in their DMUs. `pipeline` has no flag
    to pass through, so the script falls back to
    `maps process insert <slug> --allow-unattributed` and then runs `bounds`,
    `legend`, `strat-names`, `units`, `liths`, `lookup` and `finalize`
    singly. The `liths` step then matched most legend rows from the unit
    text (25 of 29, 78 of 80), so the refusal guards against less than it
    seems to. The exported package re-imported with plain
    `maps process pipeline` in the round trip without complaint.
12. **Colorado geodatabases stage far more than the map.** Besides
    snag 8's layers, `maps ingest` stages: the correlation chart and cross
    sections (`CMUMapUnitPolys`, `CSAMapUnitPolys`, `CSAContactsAndFaults`,
    `CSA_Wells`, `CSADHTrace`, …), which have no real-world coordinates and
    land within 0.15° of 0° N, 0° E; annotation feature classes
    (`MapUnitPolysAnno`, `OrientationPointsAnno`, … read as polygons);
    topology error classes (`T_1_DirtyAreas`, `T_1_LineErrors`,
    `T_1_PointErrors`); and base-map layers (`River`, NHD and
    transportation classes). Across the 36 maps the polygon staging tables
    held about 51,000 rows for 40,815 map polygons; Montezuma staged 1,265
    for a 321-polygon map. A name-pattern list missed many of these, so the
    script now omits every layer not on a short list of GeMS map classes
    (`MAP_LAYERS` in `ingest_maps.py`). That also omits non-standard
    map-space layers (`Samples`, `FaultMovement`, `Line`).
13. **`maps ingest` crashes on six of 36 Colorado geodatabases.** Two causes:
    - Four maps (Valley View School, Windsor, Agate Mountain, Milton
      Reservoir): `ValueError: Cannot set a DataFrame with multiple columns
      to the single column point_type` (or `name`) in `copy_columns`,
      `gems_utils.py:66`. Layers of one geometry type have a field spelled
      `Type` in one and `TYPE` or `type` in another; `ingest.py:465`
      lowercases the concatenated columns, which makes duplicates, and
      `df[col]` then returns a frame. The duplicate check at line 458 runs
      before the lowercasing.
    - Two maps (Badger Wash, Fort Collins): `UndefinedColumn: column
      "overdispersion (%%)<sup>c</sup>"`. A field name with a percent sign
      is doubled on its way into the INSERT.
    Workaround in the script: on a failed ingest, write `clean.gpkg` with
    only the GeMS map layers, one spelling per field name, and `%` and
    markup removed from names, then ingest that with the original
    geodatabase as `--meta-path`.
14. **Re-running `maps process pipeline` keeps the old features.** "Source
    31 already has data in the maps schema. Aborting. Continuing with
    existing map data", exit code 0. After re-staging a map or changing
    `omit`, the old polygons stay. `maps process pipeline --delete-existing`
    (or `insert --delete-existing`) replaces them. I missed the flag at
    first; the trap is that the default run reports success. I lost a pass over 31 maps
    to this before reading the log.
15. **One negative dip fails the insert, part-way.** `maps.points` has
    `CHECK (dip >= 0)`. Agate Mountain has 3 `OrientationPoints` with a
    negative dip (−9 the lowest); the insert raised `dip_positive` after
    polygons and lines were already in `maps.*`, and the next `pipeline` run
    carried on with no points (snag 14). The script marks such staged points
    `omit` and inserts again.

16. **No resolvable age, no legend at all.** In `preprocess_dataframe`
    (`ingest.py`), when every `b_interval` and `t_interval` from the DMU is
    NA the function returns the bare polygons with state "failed" and the
    comment "Both b_interval and t_interval are NA". The DMU's names,
    descriptions and lithologies are dropped with the ages. `maps ingest`
    still exits 0 and the polygons stage. Three WSGS surficial maps (the
    `Age` column holds values like "3") and USGS SIM 3406 (Western Whatcom
    County) ended with one empty legend row each. The insert then refuses
    them ("lith, t_interval, b_interval are null on all"), and
    `--allow-unattributed` lets them in as geometry.
17. **`maps.points` range checks fail the whole insert.** Beyond snag 15:
    `strike_lt_360`, `dip_lt_90`, `direction_lt_360`. Six maps had 1 to 3
    such points (two Idaho maps share one point with strike 383). The script
    marks them `omit`.
18. **Text longer than the `maps.*` column fails the insert.**
    `maps.lines.type` is varchar(100). DOGAMI line types are sentences
    ("Normal fault- Identity and existence certain, location approximate.
    Ball and bar on downthrown block"); seven Oregon maps and two USGS maps
    failed with `StringDataRightTruncation` (2,879 values on the southern
    Santa Rosa Mountains). The script cuts staged `type`, `name`,
    `direction`, `point_type`, `certainty` and polygon `age` to the column
    width.
19. **`add-metadata-csv` fails the file on one long value.**
    `maps.sources.authors` is varchar(255). One Alaska author list of 289
    characters failed the command, and with it the metadata for all 13
    Alaska maps ingested after it. The script cuts each field to its column
    width before writing the CSV, so that record's author list is
    incomplete in `maps.sources`.

Also met on the RockTalk side: 16 Alaska DGGS archives and one USGS archive
hold the geodatabase in a zip inside the zip. Two DOGAMI releases (Dufur,
Mill Creek) hold three quadrangle geodatabases that RockTalk merged into
one dataset; they were not ingested. Virginia's two Earth MRI placer
records share one archive. And: three CGS 30x60 releases (Grand Junction,
Delta, Montrose) hold two GeMS geodatabases, surficial and bedrock, and the
archive for Barnesville holds base-map and "external data" geodatabases
beside the GeMS one. `plan_ingest.py` picks the geodatabase with
`MapUnitPolys` and `DescriptionOfMapUnits`, and the surficial one where
there are two.

20. **A text `dip` in one point layer fails the insert.** USGS SIM 3384
    has `OrientationPointLabels` with dip as text beside `OrientationPoints`
    with dip as a number; the staged `dip` column comes out text, and
    `INSERT INTO maps.points` stops with "column dip is of type integer but
    expression is of type text", even with the label layer omitted. The
    script casts the staged column.

21. **A geodatabase in Compressed Data Format stages only its annotation.**
    WSGS Goat Mountain: GDAL's OpenFileGDB driver warns and lists no
    `MapUnitPolys`; `maps ingest` exits 0 with `MapUnitPolysAnno` as the
    polygons. The script uses the release's shapefile export instead.

22. **Layers named `<Quadrangle>_MapUnitPolys`.** Pennsylvania OFR 26-01
    holds thirteen quadrangles in one geodatabase under one DMU. A fixed
    list of GeMS layer names omits all of them ("no polygons for source").

23. **A repeated legend code multiplies polygons, and nothing reports it.**
    `merge_metadata_polygons` left-joins polygons to the DMU on `mapunit`
    alone. A code on n legend rows stages each of its polygons n times, and
    the ingest, insert and finalize all exit 0. Oregon's statewide
    compilation (NGMDB 118650) repeats codes once per source map (`Qal` 211
    times): 119,903 polygons became 3,639,814. Five smaller maps gained 2 to
    30. `drop_legend_copies` keeps one copy per polygon, the one whose
    legend row cites the polygon's own `DataSourceID` where there is one,
    and requires the geodatabase's own polygon count at the end. A check in
    `maps ingest` that the merge adds no rows would catch it.

24. **A station with no coordinates fails the ingest.** New Mexico's Selden
    Canyon has a point at (nan, nan, nan), which reads as 3D: "Geometry has
    Z dimension but column does not". The cleaned copy drops such features.

## Reference tables

Loaded from the public API with Macrostrat's ids kept
(`load_reference.py`): `refs` 1,512, `intervals` 1,717, `timescales` 37,
`timescales_intervals` 2,194, `liths` 214, `lith_atts` 180, `minerals`
6,363, `strat_names_meta` 43,281, `strat_names` 51,225,
`lookup_strat_names` 51,225.

That was enough for the GeMS ingest's age reader, the strat-name guesser
and lithology matching. What the API doesn't give:

- **Columns the API doesn't publish**, filled with 0 or NULL:
  `liths.lith_equiv`, `comp_coef`, `initial_porosity`, `bulk_density`;
  `lith_atts.equiv`, `lith_att_fill`; `intervals.rank`;
  `refs.compilation_code`; `minerals.min_type`;
  `lookup_strat_names.parent`, `tree`, `name_no_lith`.
- **`strat_names_meta.b_int` / `t_int` = 0.** Production holds 0 for "no
  interval". The foreign keys to `intervals` are `NOT VALID`, so old rows
  pass but a fresh insert of 0 fails. The loader turns FK triggers off for
  that one table.
- **Columns and units** (`cols`, `units`, `unit_strat_names`,
  `lookup_unit_intervals`, …) were not loaded, so `maps process units`
  has nothing to match against.

A published reference-tables dump (or a `macrostrat db seed-reference`
command reading the API) would replace `load_reference.py`.

## Local-only safeguards used here

- `macrostrat.toml` holds only `env_class = "local"` environments on
  `localhost:54391`, and is gitignored. `ingest_maps.py` and
  `load_reference.py` refuse to run if any environment is not local.
- The container's port is bound to `127.0.0.1`.
- Macrostrat's public sites were only read: `GET` on
  `macrostrat.org/api/v2/defs/*`, `.../geologic_units/map/legend`, and
  `dev.macrostrat.org/api/pg/sources_metadata`.
- RockTalk's database was read in sessions with
  `default_transaction_read_only = on`. From S3, about 13 MB was read (GET)
  through the shared cache, with `ROCKTALK_S3_DAILY_GB=3`.

## Teardown

```sh
docker rm -f rocktalk-macrostrat-demo-db
docker volume rm rocktalk-macrostrat-demo-db
docker rmi macrostrat-local-db:h3
```
