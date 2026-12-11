"""Report outputs (#187): the polygons in a box as GeoPackage, GeoJSON or a
zipped shapefile, and a formatted summary of the map units there.

``build_outputs`` is what a report job runs when its ``formats`` ask for
files (report_job.run_job, on the Lambda worker). It writes them into a
directory, handing each to ``on_file`` as it's done, and the job uploads
them next to its JSON result:

1. Postgres: the ingested datasets whose extent overlaps the box (as for
   ``/report``).
2. DuckDB: one pass over their parquets cuts every polygon that intersects
   the box to the box, measures it, and keeps it in a temp table
   (``report_feature``). The parquets are read once, whatever the formats.
3. Postgres: the map unit of each unit code found, by the rules ``/report``
   uses (``search.units_of_code``), and its unit group, where one publisher
   mapped it on several neighbouring maps (#222, ``unit_groups``).
4. Each format is written from the temp table.

Exports redistribute the data, so the GeoPackage, GeoJSON and shapefile hold
only the maps whose terms allow it (``catalog.exportable_ids``, from #182's
``dataset_terms`` and ``publisher_terms``): public-domain and attribution
sources, and restricted ones whose publisher has given permission. The
summary covers every map, as the map does, and says which ones the exports
leave out.

Formats:

- ``gpkg``: the default export, a GeoPackage with one layer, ``geology``.
  Each polygon is cut to the box and carries its unit (code, name, age,
  lithology, description), its source map and its area in the box
  (``EXPORT_COLUMNS``). A unit on several maps also carries its group
  (``unit_group``) and the canonical copy of its text
  (``canonical_description``), so it can be dissolved across sheet edges.
- ``geojson``: the same layer as RFC 7946 GeoJSON.
- ``shp``: the same layer as a zipped shapefile. A shapefile cuts field names
  to 10 characters and text to 254 (a finding in #1). So the columns get
  short names and long descriptions are cut, and the zip's README.txt lists
  the fields and points to the GeoPackage.
- ``summary``: ``summary.html``, a page for people, and ``summary.json``,
  the data behind it. For each source map, most detailed first, it gives
  the citation, a map image of its units in the box, and the units ordered
  by share of the box, with their descriptions, ages and lithology. A unit
  whose description has a record (#236) also lists its thickness range,
  deposition and hazards, each with the sentence it was read from. Maps
  that overlap are summarised separately, so no area is counted twice.
  Then each unit that is on several of those maps, once, with its area
  and polygons summed over them (``unit_groups``).

Polygons, not lines: parquets can hold a map's contacts too, and those are
dropped. Areas are geodesic (``ST_Area_Spheroid``, WGS84). That needs the
spatial extension's ``geometry_always_xy``: without it, DuckDB 2.0 reads
EPSG:4326 coordinates as latitude, longitude, and GDAL refuses to write an
SRS. ``build_outputs`` turns it on for the connection it's given.

Like features.py, this module does no env, DB or S3 setup of its own.
Callers pass a SQLAlchemy engine (or anything whose ``connect()`` opens a
connection: the worker's opens one into the job's data release), a DuckDB
connection with spatial loaded (and S3 credentials, for ``s3://``
parquets), and a function that turns an ``s3_feature_key`` into a URL. It
needs nothing the worker's image lacks: the lookup tables go into DuckDB as
JSON, not through pyarrow.
"""

from __future__ import annotations

import html
import json
import math
import re
import tempfile
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, get_args

from sqlalchemy import text

from .catalog import (
    DATASET_INFO_KEYS,
    borrowed_descriptions,
    catalog,
    citation,
    code_units,
    exportable_ids,
    scale_denominator,
    scale_text,
    sheet_label,
    unit_info,
    with_borrowed,
)
from .features import (
    Box,
    CoveringCache,
    FeatureFile,
    intersects_sql,
    query_feature_files,
    union_all,
    unit_code_sql,
)
from .models import OutputFormat
from .search import units_of_code
from .unit_groups import canonical_descriptions, group_tables, lookup_groups

FORMATS: tuple[str, ...] = get_args(OutputFormat)  # gpkg, geojson, shp, summary
DEFAULT_FORMATS = ("gpkg", "summary")
LAYER = "geology"

# The map_unit_best columns the outputs read, added to UNIT_INFO_SQL's.
UNIT_COLUMNS = (
    ", full_name, age_text, age_min_ma, age_max_ma, geomaterial, geomaterial_std,"
    " geomaterial_std_hkey, description, description_source"
)


# ------------------------------------------------------------ the inputs


@dataclass(frozen=True)
class SourceMap:
    """One ingested dataset whose extent overlaps the box."""

    url: str  # its feature parquet
    id: str
    title: str | None = None
    authors: str | None = None
    publisher: str | None = None
    series: str | None = None
    publication_date: str | None = None
    map_scale: str | None = None
    classification: str | None = None
    source_url: str | None = None
    unit_column: str | None = None
    exportable: bool = False  # its terms allow exports to redistribute it (#182)


@dataclass(frozen=True)
class MapUnit:
    """The map unit that one unit code of one map belongs to."""

    url: str
    unit_code: str  # the code as the map's polygons carry it
    unit_id: str | None = None  # None: no map unit has this code
    unit_code_norm: str | None = None
    name: str | None = None
    full_name: str | None = None
    age: str | None = None
    age_min_ma: float | None = None
    age_max_ma: float | None = None
    lithology: str | None = None  # the source's own term
    geomaterial: str | None = None  # harmonised: GeMS GeoMaterial (#12)
    geomaterial_key: str | None = None  # its hierarchy key
    description: str | None = None
    description_source: str | None = None
    # The map a borrowed description is from (#224): this map has none for
    # the unit, so it shows the same unit's from a neighboring map.
    description_from: str | None = None
    group_id: int | None = None  # its unit group (#222): the unit on several maps
    group_code: str | None = None  # the group's label, when one was chosen (#221)
    group_name: str | None = None
    canonical_description: str | None = None  # its text's canonical copy (#221)
    # What its own description says, read into fields (#236): report_record()
    record: dict | None = None


# The lookup tables' columns and DuckDB types (load_lookups).
REPORT_MAP_COLUMNS: tuple[tuple[str, str], ...] = (
    ("url", "VARCHAR"),
    ("dataset_id", "VARCHAR"),
    ("title", "VARCHAR"),
    ("authors", "VARCHAR"),
    ("publisher", "VARCHAR"),
    ("series", "VARCHAR"),
    ("publication_date", "VARCHAR"),
    ("map_scale", "VARCHAR"),
    ("classification", "VARCHAR"),
    ("source_url", "VARCHAR"),
    ("exportable", "BOOLEAN"),
)
REPORT_UNIT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("url", "VARCHAR"),
    ("unit_code", "VARCHAR"),
    ("unit_id", "VARCHAR"),
    ("unit_code_norm", "VARCHAR"),
    ("name", "VARCHAR"),
    ("full_name", "VARCHAR"),
    ("age", "VARCHAR"),
    ("age_min_ma", "DOUBLE"),
    ("age_max_ma", "DOUBLE"),
    ("lithology", "VARCHAR"),
    ("geomaterial", "VARCHAR"),
    ("geomaterial_key", "VARCHAR"),
    ("description", "VARCHAR"),
    ("description_source", "VARCHAR"),
    ("description_from", "VARCHAR"),
    ("group_id", "INTEGER"),
    ("canonical_description", "VARCHAR"),
)


# ------------------------------------------------------- the features

FEATURE_TABLE_SQL = """
CREATE OR REPLACE TEMP TABLE report_feature (
    url VARCHAR, unit_code VARCHAR, source_layer VARCHAR, attrs VARCHAR,
    geom GEOMETRY, area_km2 DOUBLE)"""


def build_clipped_features_sql(
    files: Sequence[FeatureFile], box: Box
) -> tuple[str, list]:
    """Rows ``(url, unit_code, source_layer, attrs, geom, area_km2)``: the
    polygons of each file that overlap ``box``, cut to it, as
    MultiPolygons.

    A polygon wholly inside the box is kept as it is. One that crosses an
    edge is cut. If GEOS refuses to cut it, as it does for some invalid
    polygons (a self-crossing ring), it is made valid first. ST_MakeValid
    isn't run on every polygon: on a 1:24,000 Massachusetts map whose
    largest polygon has 965,000 vertices, it took 13 s and 1.7 GB, where
    the cut alone took 0.8 s and gave the same result.

    Lines and points, such as a map's contacts, have no polygonal part, so
    they drop out, along with polygons that only touch the box along an
    edge or at a corner."""
    branches = []
    for f in files:
        code, code_params = unit_code_sql(f.unit_column)
        where, where_params = intersects_sql(box, f.has_covering)
        branches.append(
            (
                f"""
SELECT ? AS url, {code} AS unit_code, source_layer, attrs,
       CASE WHEN ST_XMin(geom) >= ? AND ST_YMin(geom) >= ? AND ST_XMax(geom) <= ?
                 AND ST_YMax(geom) <= ? THEN geom
            ELSE coalesce(TRY(ST_Intersection(geom, ST_MakeEnvelope(?, ?, ?, ?))),
                          ST_Intersection(ST_MakeValid(geom), ST_MakeEnvelope(?, ?, ?, ?)))
             END AS geom
  FROM read_parquet(?)
 WHERE {where}""",
                [f.url, *code_params, *box, *box, *box, f.url, *where_params],
            )
        )
    sql, params = union_all(branches)
    return (
        f"""
SELECT url, unit_code, source_layer, attrs, ST_Multi(geom) AS geom,
       ST_Area_Spheroid(geom) / 1e6 AS area_km2
  FROM (SELECT url, unit_code, source_layer, attrs, ST_CollectionExtract(geom, 3) AS geom
          FROM ({sql}))
 WHERE NOT ST_IsEmpty(geom)""",
        params,
    )


def load_features(
    con, files: Sequence[FeatureFile], box: Box, cache: CoveringCache | None = None
) -> None:
    """Fill ``report_feature`` with the polygons of ``files`` in the box."""
    con.execute(FEATURE_TABLE_SQL)

    def query(sql: str, params: list) -> list[tuple]:
        return con.execute(sql, params).fetchall()

    def build(fs: list[FeatureFile]) -> tuple[str, list]:
        sql, params = build_clipped_features_sql(fs, box)
        return "INSERT INTO report_feature" + sql, params

    query_feature_files(files, build, query, cache or CoveringCache())


def code_stats(con) -> list[tuple[str, str | None, int, float]]:
    """``(url, unit_code, polygons, area_km2)`` for each code in
    ``report_feature``."""
    return con.execute("""
SELECT url, unit_code, count(*), sum(area_km2)
  FROM report_feature GROUP BY url, unit_code ORDER BY url, unit_code""").fetchall()


def box_area_km2(con, box: Box) -> float:
    """The box's area, measured as the polygons are, so a map that covers
    the whole box covers 100% of it."""
    return con.execute(
        "SELECT ST_Area_Spheroid(ST_MakeEnvelope(?, ?, ?, ?)) / 1e6", list(box)
    ).fetchone()[0]


def _temp_table(con, name: str, columns: Sequence[tuple[str, str]], rows: list[dict]):
    """A temp table of ``rows``, passed to DuckDB as one JSON parameter and
    typed by ``columns``."""
    con.execute(
        f"CREATE OR REPLACE TEMP TABLE {name} ("
        + ", ".join(f"{c} {t}" for c, t in columns)
        + ")"
    )
    structure = json.dumps([dict(columns)])
    con.execute(
        f"INSERT INTO {name} BY NAME "
        f"SELECT unnest(from_json(?, {_lit(structure)}), recursive := true)",
        [json.dumps(rows, ensure_ascii=False)],
    )


def load_lookups(con, maps: Iterable[SourceMap], units: Iterable[MapUnit]) -> None:
    """``report_map`` and ``report_unit``: what the exports join each
    polygon to."""
    map_rows = [
        {
            "dataset_id": m.id,
            **{k: getattr(m, k) for k, _ in REPORT_MAP_COLUMNS if k != "dataset_id"},
        }
        for m in maps
    ]
    unit_rows = [{k: getattr(u, k) for k, _ in REPORT_UNIT_COLUMNS} for u in units]
    _temp_table(con, "report_map", REPORT_MAP_COLUMNS, map_rows)
    _temp_table(con, "report_unit", REPORT_UNIT_COLUMNS, unit_rows)


TEMP_TABLES = ("report_feature", "report_map", "report_unit")


def drop_temp_tables(con) -> None:
    """Free what build_outputs kept on the connection: a warm worker runs
    its next job on the same one."""
    for name in TEMP_TABLES:
        con.execute(f"DROP TABLE IF EXISTS {name}")


# ----------------------------------------------------------- exports

# (column, shapefile column, SQL). Shapefile names are 10 characters at most.
EXPORT_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("dataset_id", "dataset_id", "m.dataset_id"),
    ("unit_code", "unit_code", "f.unit_code"),
    ("unit_id", "unit_id", "u.unit_id"),
    ("unit_name", "unit_name", "u.name"),
    ("full_name", "full_name", "u.full_name"),
    ("age", "age", "u.age"),
    ("age_min_ma", "age_min_ma", "u.age_min_ma"),
    ("age_max_ma", "age_max_ma", "u.age_max_ma"),
    ("lithology", "lithology", "u.lithology"),
    ("geomaterial", "geomateria", "u.geomaterial"),
    ("description", "descr", "u.description"),
    ("description_source", "descr_src", "u.description_source"),
    ("description_from", "descr_from", "u.description_from"),
    ("unit_group", "unit_group", "u.group_id"),
    ("canonical_description", "canon_desc", "u.canonical_description"),
    ("map_title", "map_title", "m.title"),
    ("map_authors", "map_author", "m.authors"),
    ("map_publisher", "map_publ", "m.publisher"),
    ("map_series", "map_series", "m.series"),
    ("map_date", "map_date", "m.publication_date"),
    ("map_scale", "map_scale", "m.map_scale"),
    ("map_classification", "map_class", "m.classification"),
    ("map_url", "map_url", "m.source_url"),
    ("source_layer", "src_layer", "f.source_layer"),
    ("source_attrs", "src_attrs", "f.attrs"),
    ("area_km2", "area_km2", "round(f.area_km2, 6)"),
)

EXPORT_COLUMN_NOTES = {
    "unit_code": "the unit code as the source map's polygon carries it",
    "unit_id": "RockTalk's id for the map unit (GET /units/{id}/features)",
    "age_min_ma": "youngest age of the unit, millions of years (harmonised)",
    "age_max_ma": "oldest age of the unit, millions of years (harmonised)",
    "lithology": "the source's own lithology term",
    "geomaterial": "lithology harmonised to the GeMS GeoMaterial vocabulary",
    "description_source": "where the description came from (see summary.html)",
    "description_from": "set when this map has no description for the unit: the neighboring "
    "map by the same publisher whose description of the same unit is "
    "shown instead",
    "unit_group": "the same unit on neighbouring maps share this number (in this release)",
    "canonical_description": "for a unit on several maps, the cleanest copy of its text",
    "source_attrs": "the polygon's attributes in the source data, as JSON",
    "area_km2": "area of the polygon inside the box, km² (WGS84 ellipsoid)",
}


def export_sql(short_names: bool = False) -> str:
    cols = ",\n       ".join(
        f'{sql} AS "{short if short_names else name}"'
        for name, short, sql in EXPORT_COLUMNS
    )
    return f"""
SELECT {cols},
       f.geom
  FROM report_feature f
  JOIN report_map m ON m.url = f.url
  LEFT JOIN report_unit u ON u.url = f.url AND u.unit_code = f.unit_code
 WHERE m.exportable
 ORDER BY m.dataset_id, f.unit_code NULLS LAST"""


def _lit(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _copy_gdal(
    con, path: Path, driver: str, options: str = "", short_names: bool = False
) -> None:
    if path.exists():
        path.unlink()
    con.execute(
        f"COPY ({export_sql(short_names)}) TO {_lit(path)} "
        f"(FORMAT GDAL, DRIVER {_lit(driver)}, SRS 'EPSG:4326'{options})"
    )


def write_gpkg(con, path: Path) -> None:
    _copy_gdal(
        con, path, "GPKG", f", LAYER_NAME {_lit(LAYER)}, GEOMETRY_TYPE 'MULTIPOLYGON'"
    )


def write_geojson(con, path: Path) -> None:
    # RFC 7946: WGS84 longitude, latitude, no crs member, 7 decimals (~1 cm).
    _copy_gdal(
        con,
        path,
        "GeoJSON",
        ", LAYER_CREATION_OPTIONS ('RFC7946=YES', 'WRITE_NAME=NO')",
    )


def shapefile_readme() -> str:
    lines = [
        f"{LAYER}.shp holds the polygons of a RockTalk report, cut to the report's box,",
        "in WGS84 longitude/latitude (EPSG:4326).",
        "",
        "A shapefile limits field names to 10 characters and text to 254 characters,",
        "so longer descriptions and source attributes are cut here. The GeoPackage",
        f"export ({LAYER}.gpkg) holds them in full.",
        "",
        "Only maps whose publishers allow redistributing their data are included;",
        "summary.html covers every map in the box and marks the ones left out.",
        "",
        f"{'Field':<12}{'Full name':<20}Notes",
    ]
    for name, short, _ in EXPORT_COLUMNS:
        lines.append(
            f"{short:<12}{name:<20}{EXPORT_COLUMN_NOTES.get(name, '')}".rstrip()
        )
    return "\n".join(lines) + "\n"


def write_shapefile_zip(con, path: Path) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        shp = Path(tmp) / f"{LAYER}.shp"
        _copy_gdal(
            con,
            shp,
            "ESRI Shapefile",
            ", LAYER_CREATION_OPTIONS ('ENCODING=UTF-8')",
            short_names=True,
        )
        if path.exists():
            path.unlink()
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(Path(tmp).iterdir()):
                z.write(p, p.name)
            z.writestr("README.txt", shapefile_readme())


# ----------------------------------------------------------- colours

# The map's lithology colours (web/src/explore/style.ts, LITHOLOGY),
# by GeMS GeoMaterial hierarchy key prefix, most specific first.
# tests/test_report_outputs.py checks the two lists agree.
NO_DATA = "#c4c9cf"
LITHOLOGY: tuple[tuple[str, str, str], ...] = (
    ("01.01.01.01", "#ffe08a", "Sand and gravel"),
    ("01.01.01.02", "#e8d9a5", "Silt and clay"),
    ("01.01.01.03", "#fff4a6", "Alluvium"),
    ("01.01.01.04", "#b9dd98", "Glacial till"),
    ("01.01.01.05", "#f4bb72", "Ice-contact and outwash"),
    ("01.01.01.06", "#f1e3bd", "Eolian"),
    ("01.01.01.07", "#a7d2e6", "Lacustrine"),
    ("01.01.01.08", "#ece4d4", "Playa"),
    ("01.01.01.09", "#f2d9a6", "Coastal"),
    ("01.01.01.10", "#b9dbe4", "Marine"),
    ("01.01.01.11", "#d6b18a", "Mass movement"),
    ("01.01.04", "#8f7a5a", "Peat and muck"),
    ("01.01", "#f6edc6", "Other sediment"),
    ("01.02.02", "#8cc2e8", "Carbonate rock"),
    ("01.02.03", "#8cc2e8", "Carbonate rock"),
    ("01.02.01", "#d8ae84", "Clastic sedimentary rock"),
    ("01.02.07", "#5b5b5b", "Coal and lignite"),
    ("01", "#cdbb98", "Other sedimentary"),
    ("02", "#e5a6c7", "Sedimentary and volcanic"),
    ("03.01", "#ee8c8c", "Volcanic"),
    ("03.02", "#d9534f", "Intrusive"),
    ("03", "#e07272", "Igneous"),
    ("04", "#b58fc8", "Igneous and metamorphic"),
    ("05.02", "#b3a3d9", "Metasedimentary"),
    ("05.03", "#8d6db3", "Metaigneous"),
    ("05", "#9f86c0", "Metamorphic"),
    ("06.03", "#9a9a9a", "Made land"),
    ("06.04", "#9cc6ea", "Water or ice"),
    ("06", "#d7d7d7", "Other"),
)


def lithology_colour(key: str | None) -> str:
    for prefix, colour, _ in LITHOLOGY:
        if key and key.startswith(prefix):
            return colour
    return NO_DATA


# ----------------------------------------------------------- summary

MACHINE_SOURCES = {"pdf_ocr", "llm_extracted"}
SOURCE_LABELS = {
    "gems_dmu": "the map's GeMS Description of Map Units",
    "lookup_table": "the map's unit lookup table",
    "attribute": "the polygons' attributes",
    "fgdc_metadata": "the map's FGDC metadata",
    "pdf_text": "the text of the map's PDF",
    "doc_text": "the map's report or pamphlet",
    "pdf_ocr": "OCR of the map's PDF (machine-read)",
    "llm_extracted": "the map's text, read by a language model",
    "manual": "entered by hand",
}


@dataclass
class UnitSummary:
    unit_code: str | None  # the unit's code, else the polygons' code
    unit_id: str | None = None
    codes: list[str] = field(default_factory=list)  # the polygons' codes
    name: str | None = None
    full_name: str | None = None
    age: str | None = None
    age_min_ma: float | None = None
    age_max_ma: float | None = None
    lithology: str | None = None
    geomaterial: str | None = None
    geomaterial_key: str | None = None
    description: str | None = None
    description_source: str | None = None
    description_from: str | None = None  # a neighboring map's, borrowed (#224)
    record: dict | None = None  # thickness, deposition, hazards (#236)
    area_km2: float = 0.0
    feature_count: int = 0
    share_of_area: float = 0.0  # of the box
    share_of_map: float = 0.0  # of what this map maps in the box
    colour: str = NO_DATA
    group_id: int | None = None  # its unit group (#222)


def summarize(
    box: Box,
    area_km2: float,
    maps: Sequence[SourceMap],
    units: Iterable[MapUnit],
    stats: Iterable[tuple[str, str | None, int, float]],
    *,
    classification: str | None = None,
    generated_at: datetime | None = None,
) -> dict:
    """The summary's data (``summary.json``): each map that has polygons in
    the box, most detailed first, with its units, largest first. Codes
    that belong to one unit (``Qal`` and ``Qal?``) count as that unit;
    a code no unit has, and polygons with no code, stand on their own."""
    unit_by = {(u.url, u.unit_code): u for u in units}
    by_url: dict[str, list[tuple]] = defaultdict(list)
    for row in stats:
        by_url[row[0]].append(row)

    out = []
    for m in maps:
        rows = by_url.get(m.url)
        if not rows:
            continue
        groups: dict[tuple, UnitSummary] = {}
        for _, code, n, area in rows:
            u = unit_by.get((m.url, code)) if code is not None else None
            if u is not None and (u.unit_id or u.description_from):
                # A code with no row here can still borrow a description (#224).
                key: tuple = (
                    ("unit", u.unit_id) if u.unit_id else ("borrowed", u.unit_code_norm)
                )
                if key not in groups:
                    groups[key] = UnitSummary(
                        unit_code=u.unit_code_norm or code,
                        unit_id=u.unit_id,
                        name=u.name,
                        full_name=u.full_name,
                        age=u.age,
                        age_min_ma=u.age_min_ma,
                        age_max_ma=u.age_max_ma,
                        lithology=u.lithology,
                        geomaterial=u.geomaterial,
                        geomaterial_key=u.geomaterial_key,
                        description=u.description,
                        description_source=u.description_source,
                        description_from=u.description_from,
                        record=u.record,
                        colour=lithology_colour(u.geomaterial_key),
                        group_id=u.group_id,
                    )
            else:
                key = ("code", code)
                groups.setdefault(key, UnitSummary(unit_code=code))
            g = groups[key]
            if code is not None:
                g.codes.append(code)
            g.area_km2 += area or 0.0
            g.feature_count += n
        mapped = sum(g.area_km2 for g in groups.values())
        ordered = sorted(
            groups.values(),
            key=lambda g: (-g.area_km2, g.unit_code is None, g.unit_code or ""),
        )
        for g in ordered:
            g.share_of_area = g.area_km2 / area_km2 if area_km2 else 0.0
            g.share_of_map = g.area_km2 / mapped if mapped else 0.0
        out.append(
            {
                "dataset_id": m.id,
                **{k: getattr(m, k) for k in DATASET_INFO_KEYS if k != "id"},
                "citation": citation(m),
                "scale_denominator": scale_denominator(m.map_scale, m.title),
                "area_km2": round(mapped, 6),
                "share_of_area": round(
                    min(mapped / area_km2, 1.0) if area_km2 else 0.0, 6
                ),
                "feature_count": sum(g.feature_count for g in ordered),
                "in_exports": m.exportable,
                "units": [_rounded(asdict(g)) for g in ordered],
            }
        )
    # Most detailed first; maps of no known scale last. Then the most of the box.
    out.sort(
        key=lambda d: (
            d["scale_denominator"] or math.inf,
            -d["area_km2"],
            d["title"] or "",
        )
    )
    labels = {
        u.group_id: (u.group_code, u.group_name)
        for u in unit_by.values()
        if u.group_id is not None and u.group_code
    }
    return {
        "bbox": list(box),
        "area_km2": round(area_km2, 6),
        "classification": classification,
        "generated_at": (generated_at or datetime.now(timezone.utc)).isoformat(
            timespec="seconds"
        ),
        "maps": out,
        "unit_groups": summarize_groups(out, area_km2, labels),
    }


def summarize_groups(
    maps: list[dict], area_km2: float, labels: dict[int, tuple[str | None, str | None]]
) -> list[dict]:
    """Each unit group among the maps' units, once: its maps in the box, and
    its area and polygons summed over them, largest first. Named by its
    chosen label (``labels``: group id -> code, name), else by the map where
    it covers the most. Groups on one map in the box are left out: that map
    already lists them."""
    by_group: dict[int, list[tuple[dict, dict]]] = defaultdict(list)
    for m in maps:
        for u in m["units"]:
            if u.get("group_id") is not None:
                by_group[u["group_id"]].append((m, u))
    out = []
    for gid, rows in by_group.items():
        if len({m["dataset_id"] for m, _ in rows}) < 2:
            continue
        rows.sort(key=lambda mu: -mu[1]["area_km2"])
        top = rows[0][1]
        code, name = labels.get(gid) or (
            top["unit_code"],
            top.get("name") or top.get("full_name"),
        )
        area = sum(u["area_km2"] for _, u in rows)
        out.append(
            {
                "group_id": gid,
                "unit_code": code,
                "name": name,
                "colour": top["colour"],
                "area_km2": round(area, 6),
                "share_of_area": round(area / area_km2, 6) if area_km2 else 0.0,
                "feature_count": sum(u["feature_count"] for _, u in rows),
                "maps": [
                    {
                        "dataset_id": m["dataset_id"],
                        "title": m["title"],
                        "unit_code": u["unit_code"],
                        "area_km2": u["area_km2"],
                        "feature_count": u["feature_count"],
                    }
                    for m, u in rows
                ],
            }
        )
    out.sort(key=lambda g: (-g["area_km2"], g["unit_code"] or ""))
    return out


def _rounded(d: dict) -> dict:
    for k in ("area_km2", "share_of_area", "share_of_map"):
        d[k] = round(d[k], 6)
    return d


# ------------------------------------------------------- map images

MAP_MAX_PX = 760
SIMPLIFY_PX = 0.5  # simplify each polygon to half a pixel
MIN_POLYGON_PX2 = 0.5  # and leave out polygons smaller than that
LABEL_MIN_PX2 = 900  # label polygons of about 30 x 30 px and up
MAX_LABELS = 400

MAP_SVG_SQL = """
SELECT unit_code, path, px_area, lx, ly FROM (
    SELECT unit_code, ST_AsSVG(g, false, 1) AS path, ST_Area(g) AS px_area,
           ST_X(ST_PointOnSurface(g)) AS lx, -ST_Y(ST_PointOnSurface(g)) AS ly
      FROM (SELECT unit_code,
                   ST_SimplifyPreserveTopology(ST_Affine(geom, ?, 0, 0, ?, ?, ?), ?) AS g
              FROM report_feature WHERE url = ?)
     WHERE NOT ST_IsEmpty(g))
 WHERE px_area >= ?
 ORDER BY px_area DESC"""


@dataclass(frozen=True)
class Frame:
    """How the box maps to the image: equirectangular, with longitude
    scaled by the cosine of the middle latitude so shapes keep their
    proportions. ``px_per_deg`` is per degree of latitude."""

    box: Box
    width: int
    height: int
    px_per_deg: float
    cos_lat: float

    @classmethod
    def fit(cls, box: Box, max_px: int = MAP_MAX_PX) -> Frame:
        minx, miny, maxx, maxy = box
        cos_lat = max(math.cos(math.radians((miny + maxy) / 2)), 0.01)
        s = min(max_px / ((maxx - minx) * cos_lat), max_px / (maxy - miny))
        return cls(
            box,
            max(1, round((maxx - minx) * cos_lat * s)),
            max(1, round((maxy - miny) * s)),
            s,
            cos_lat,
        )

    def affine(self) -> list[float]:
        """ST_Affine's a, e, xoff, yoff: x' = kx (lon - minx) and
        y' = ky (lat - maxy). ST_AsSVG writes -y', the image's y."""
        minx, _, _, maxy = self.box
        kx, ky = self.px_per_deg * self.cos_lat, self.px_per_deg
        return [kx, ky, -kx * minx, -ky * maxy]

    def km_per_px(self) -> float:
        return 111.32 / self.px_per_deg


def scale_bar(frame: Frame) -> tuple[float, str]:
    """A round length near a quarter of the image's width: (pixels, label)."""
    target = frame.width / 4 * frame.km_per_px()
    exp = math.floor(math.log10(target))
    km = max(m * 10**exp for m in (1, 2, 5) if m * 10**exp <= target)
    label = f"{km:g} km" if km >= 1 else f"{km * 1000:g} m"
    return km / frame.km_per_px(), label


def map_svg(con, m: dict, url: str, frame: Frame) -> str:
    """An SVG of one map's polygons in the box, coloured as its units are
    in the summary table, and labelled with their codes where there's
    room."""
    colour_of: dict[str | None, tuple[str, str, str]] = {}
    for u in m["units"]:
        label = u["unit_code"] or ""
        title = (
            " · ".join(p for p in (u["unit_code"], u["name"]) if p) or "No unit code"
        )
        for c in u["codes"] or [None]:
            colour_of[c] = (u["colour"], label, title)

    rows = con.execute(
        MAP_SVG_SQL, [*frame.affine(), SIMPLIFY_PX, url, MIN_POLYGON_PX2]
    ).fetchall()
    paths: dict[tuple[str, str], list[str]] = defaultdict(list)
    labels = []
    placed: list[tuple[float, float, float, float]] = []
    for code, path, px_area, lx, ly in rows:
        colour, label, title = colour_of.get(
            code, (NO_DATA, code or "", code or "No unit code")
        )
        paths[(colour, title)].append(path)
        if label and px_area >= LABEL_MIN_PX2 and len(labels) < MAX_LABELS:
            w, h = 5.6 * len(label) + 2, 11
            r = (lx - w / 2, ly - h / 2, lx + w / 2, ly + h / 2)
            if all(
                r[2] < p[0] or r[0] > p[2] or r[3] < p[1] or r[1] > p[3] for p in placed
            ):
                placed.append(r)
                labels.append(
                    f'<text x="{lx:.1f}" y="{ly:.1f}">{html.escape(label)}</text>'
                )

    bar_px, bar_label = scale_bar(frame)
    w, h = frame.width, frame.height
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" '
        f'height="{h}" role="img" aria-label="{html.escape(_svg_label(m))}">',
        f'<rect class="bg" width="{w}" height="{h}"/>',
        '<g class="polys">',
    ]
    for (colour, title), ds in paths.items():
        parts.append(
            f'<g fill="{colour}"><title>{html.escape(title)}</title>'
            + "".join(f'<path d="{d}"/>' for d in ds)
            + "</g>"
        )
    parts.append("</g>")
    if labels:
        parts.append('<g class="labels">' + "".join(labels) + "</g>")
    y = h - 10
    parts.append(
        f'<g class="scale"><rect x="8" y="{y - 12}" width="{bar_px + 8:.1f}" height="18"/>'
        f'<path d="M12 {y} h{bar_px:.1f}"/>'
        f'<text x="12" y="{y - 3}">{html.escape(bar_label)}</text></g>'
    )
    parts.append(f'<rect class="frame" width="{w}" height="{h}"/></svg>')
    return "".join(parts)


def _svg_label(m: dict) -> str:
    return f"Map units of {m.get('title') or 'the source map'} in the report's box"


# ------------------------------------------------------------ page

PAGE_CSS = """
:root { color-scheme: light; }
body { font: 15px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; color: #1d232a;
       max-width: 980px; margin: 0 auto; padding: 24px 20px 48px; }
h1 { font-size: 26px; margin: 0 0 4px; }
h2 { font-size: 20px; margin: 36px 0 6px; }
h3 { font-size: 15px; margin: 18px 0 2px; }
.meta, .cite, .note { color: #4d5864; font-size: 13px; }
table { border-collapse: collapse; width: 100%; font-size: 13px; margin: 10px 0; }
th, td { text-align: left; padding: 4px 8px 4px 0; border-bottom: 1px solid #dde2e7;
         vertical-align: top; }
th { font-weight: 600; color: #4d5864; }
td.num, th.num { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
.sw { display: inline-block; width: 14px; height: 14px; border: 1px solid #0003;
      vertical-align: -2px; }
code { font: 12px ui-monospace, SFMono-Regular, Menlo, monospace; }
svg { display: block; max-width: 100%; height: auto; margin: 10px 0; }
svg .bg { fill: #f3f4f6; }
svg .frame { fill: none; stroke: #4d5864; stroke-width: 1; }
svg .polys { stroke: #2b2b2b; stroke-width: 0.3; stroke-linejoin: round; fill-rule: evenodd; }
svg .labels text { font: 10px ui-monospace, monospace; fill: #1d232a; text-anchor: middle;
                   dominant-baseline: middle; paint-order: stroke; stroke: #fff;
                   stroke-width: 2.5px; stroke-opacity: .85; }
svg .scale rect { fill: #fff; fill-opacity: .8; }
svg .scale path { stroke: #1d232a; stroke-width: 2; }
svg .scale text { font: 10px system-ui, sans-serif; fill: #1d232a; }
.unit { margin: 0 0 14px; break-inside: avoid; }
.unit .desc { white-space: pre-line; margin: 4px 0 0; }
.record { margin: 6px 0 0; padding: 0; list-style: none; font-size: 13px; }
.record li { margin: 2px 0; }
.record q { color: #4d5864; }
.badge { display: inline-block; font-size: 11px; padding: 0 6px; border-radius: 8px;
         background: #fff3cd; color: #6b4e00; border: 1px solid #e9d48f; }
footer { margin-top: 40px; border-top: 1px solid #dde2e7; padding-top: 10px; }
@media print {
  body { max-width: none; padding: 0; font-size: 11pt; }
  section.map { break-before: page; }
  a { color: inherit; }
}
"""


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _href(url: str | None) -> str | None:
    """Only http(s) links: the URLs come from scraped pages."""
    if url and re.match(r"https?://", url.strip(), re.I):
        return html.escape(url.strip(), quote=True)
    return None


def fmt_area(km2: float) -> str:
    if km2 >= 100:
        return f"{km2:,.0f}"
    if km2 >= 1:
        return f"{km2:,.1f}"
    if km2 >= 0.001:
        return f"{km2:.3f}"
    return "<0.001"


def fmt_share(share: float) -> str:
    pct = share * 100
    if pct >= 10:
        return f"{pct:.0f}%"
    if pct >= 0.1:
        return f"{pct:.1f}%"
    return "<0.1%" if pct > 0 else "0%"


def _age_text(u: dict) -> str:
    if u.get("age"):
        return u["age"]
    lo, hi = u.get("age_min_ma"), u.get("age_max_ma")
    if lo is None and hi is None:
        return ""
    if lo is None or hi is None or lo == hi:
        return f"{lo if lo is not None else hi:g} Ma"
    return f"{lo:g}–{hi:g} Ma"


def _unit_heading(u: dict) -> str:
    name = u.get("full_name") or u.get("name")
    code = (
        f"<code>{_esc(u['unit_code'])}</code>" if u.get("unit_code") else "No unit code"
    )
    return code + (f" {_esc(name)}" if name else "")


def render_summary_html(summary: dict, svgs: dict[str, str] | None = None) -> str:
    """``summary.html``: a page that stands alone (no scripts, no external
    files) and prints one source map to a page. ``svgs`` holds each map's
    image by dataset id."""
    svgs = svgs or {}
    minx, miny, maxx, maxy = summary["bbox"]
    box_text = f"{minx:.5f}, {miny:.5f} to {maxx:.5f}, {maxy:.5f}"
    maps = summary["maps"]
    when = summary["generated_at"]
    out = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>Geologic map units in {_esc(box_text)}: RockTalk report</title>",
        f"<style>{PAGE_CSS}</style></head><body>",
        "<header><h1>Geologic map units in the area</h1>",
        f'<p class="meta">Box (longitude, latitude): {_esc(box_text)} · '
        f"{fmt_area(summary['area_km2'])} km²"
        + (
            f" · {_esc(summary['classification'])} maps only"
            if summary.get("classification")
            else ""
        )
        + f" · generated {_esc(when)}</p></header>",
    ]
    if not maps:
        out.append("<p>No ingested geologic map has polygons in this box.</p>")
    else:
        out += [
            f"<h2>Source maps ({len(maps)})</h2>",
            '<p class="note">Each map is summarised on its own. Where maps overlap, '
            "the same ground appears under each.</p>",
            "<table><thead><tr><th>#</th><th>Map</th><th>Scale</th><th>Kind</th>"
            '<th class="num">Covers</th><th class="num">Units</th></tr></thead><tbody>',
        ]
        for i, m in enumerate(maps, 1):
            out.append(
                f'<tr><td>{i}</td><td><a href="#map-{i}">{_esc(m["title"] or "Untitled map")}</a>'
                f"</td><td>{_esc(scale_text(m['map_scale']) or '')}</td>"
                f"<td>{_esc(m['classification'] or '')}</td>"
                f'<td class="num">{fmt_share(m["share_of_area"])}</td>'
                f'<td class="num">{len(m["units"])}</td></tr>'
            )
        out.append("</tbody></table>")
        out += _groups_section(
            summary.get("unit_groups") or [],
            {m["dataset_id"]: i for i, m in enumerate(maps, 1)},
        )
    for i, m in enumerate(maps, 1):
        out.append(_map_section(i, m, svgs.get(m["dataset_id"])))
    out += [
        '<footer class="note">',
        "<p>Unit names, ages, lithology and descriptions are the source maps' own, as "
        "RockTalk extracted them; <em>geomaterial</em> is the lithology harmonised to the "
        "GeMS GeoMaterial vocabulary, and sets the colours. Descriptions marked "
        '<span class="badge">machine-read</span> were extracted by OCR or a language model '
        "and may contain errors: check them against the source map. Areas are of the "
        "polygons cut to the box, on the WGS84 ellipsoid.</p>",
        "<p>The polygons themselves come with this report as a GeoPackage, GeoJSON or "
        "shapefile."
        + (
            " Maps marked <em>not in the exports</em> are left out of those: "
            "their publishers haven't allowed RockTalk to redistribute their "
            "data, or haven't said whether it may."
            if any(not m.get("in_exports", True) for m in maps)
            else ""
        )
        + "</p>",
        "</footer></body></html>",
    ]
    return "\n".join(out) + "\n"


def _groups_section(groups: list[dict], number: dict[str, int]) -> list[str]:
    """The units on several of the maps, each once (``summarize_groups``)."""
    if not groups:
        return []
    out = [
        f"<h2>Units on several maps ({len(groups)})</h2>",
        '<p class="note">Each is one unit that its publisher mapped on neighbouring maps, '
        "with its area summed over them. Where those maps overlap, the overlap counts under "
        "each.</p>",
        "<table><thead><tr><th></th><th>Code</th><th>Unit</th><th>Maps</th>"
        '<th class="num">km²</th><th class="num">Of box</th></tr></thead><tbody>',
    ]
    for g in groups:
        on = ", ".join(
            f'<a href="#map-{number[m["dataset_id"]]}">{number[m["dataset_id"]]}</a>'
            for m in g["maps"]
            if m["dataset_id"] in number
        )
        out.append(
            f'<tr><td><span class="sw" style="background:{g["colour"]}"></span></td>'
            f"<td><code>{_esc(g['unit_code'] or '–')}</code></td><td>{_esc(g['name'] or '')}</td>"
            f"<td>{on}</td>"
            f'<td class="num">{fmt_area(g["area_km2"])}</td>'
            f'<td class="num">{fmt_share(g["share_of_area"])}</td></tr>'
        )
    out.append("</tbody></table>")
    return out


def fmt_thickness(lo: float | None, hi: float | None) -> str:
    def m(v: float) -> str:
        return f"{v:.3g}" if v < 100 else f"{v:,.0f}"

    if lo is not None and hi is not None:
        return f"{m(lo)} m" if lo == hi else f"{m(lo)}–{m(hi)} m"
    if hi is not None:
        return f"up to {m(hi)} m"
    return f"at least {m(lo)} m" if lo is not None else ""


def _record_html(rec: dict | None) -> str:
    """A unit's thickness, deposition and hazards (#236), each with the
    sentence of the description it was read from."""
    if not rec:
        return ""
    items = []

    def said(sentence: str) -> str:
        return f" <q>{_esc(sentence)}</q>"

    if rec["thickness"]:
        rng = fmt_thickness(rec["thickness_min_m"], rec["thickness_max_m"])
        first = rec["thickness"][0]
        items.append(
            f"<li><strong>Thickness</strong>{': ' + _esc(rng) if rng else ''}"
            f"{said(first['sentence'])}</li>"
        )
    for d in rec["deposition"]:
        items.append(
            f"<li><strong>Deposition</strong>: {_esc(', '.join(d['environments']))}"
            + (" (inferred)" if d.get("basis") == "inferred" else "")
            + f"{said(d['sentence'])}</li>"
        )
    for h in rec["hazards"]:
        items.append(
            f"<li><strong>Hazard</strong>: {_esc(h['type'])}{said(h['sentence'])}</li>"
        )
    who = (
        "labelled by hand"
        if rec["source"] == "human"
        else f"read by a language model ({_esc(rec['model'])}); check against the text"
    )
    return (
        f'<ul class="record">{"".join(items)}</ul>'
        f'<div class="note">From the description, {who}.</div>'
    )


def _map_section(i: int, m: dict, svg: str | None) -> str:
    title = m["title"] or "Untitled map"
    link = _href(m.get("source_url"))
    cite = _esc(m["citation"])
    if link:
        cite = cite.replace(
            _esc(m["source_url"].strip()), f'<a href="{link}">{link}</a>'
        )
    out = [
        f'<section class="map" id="map-{i}">',
        f"<h2>{i}. {_esc(title)}</h2>",
        f'<p class="cite">{cite}</p>',
        f'<p class="meta">Covers {fmt_share(m["share_of_area"])} of the box '
        f"({fmt_area(m['area_km2'])} km²) with {m['feature_count']:,} "
        f"polygon{'s' if m['feature_count'] != 1 else ''} in {len(m['units'])} "
        f"unit{'s' if len(m['units']) != 1 else ''}.</p>",
    ]
    if not m.get("in_exports", True):
        out.append(
            '<p class="note"><strong>Not in the exports.</strong> Its publisher '
            "hasn't allowed RockTalk to redistribute the data, or hasn't said "
            "whether it may, so the GeoPackage, GeoJSON and shapefile leave this "
            "map out. The source link above has the publisher's own downloads.</p>"
        )
    if svg:
        out.append(svg)
    out.append(
        "<table><thead><tr><th></th><th>Code</th><th>Unit</th><th>Age</th>"
        '<th>Lithology</th><th class="num">km²</th><th class="num">Of box</th>'
        "</tr></thead><tbody>"
    )
    for u in m["units"]:
        lith = u.get("geomaterial") or u.get("lithology") or ""
        out.append(
            f'<tr><td><span class="sw" style="background:{u["colour"]}"></span></td>'
            f"<td><code>{_esc(u['unit_code'] or '–')}</code></td>"
            f"<td>{_esc(u.get('name') or u.get('full_name') or '')}</td>"
            f"<td>{_esc(_age_text(u))}</td><td>{_esc(lith)}</td>"
            f'<td class="num">{fmt_area(u["area_km2"])}</td>'
            f'<td class="num">{fmt_share(u["share_of_area"])}</td></tr>'
        )
    out.append("</tbody></table>")
    described = [u for u in m["units"] if u.get("description")]
    if described:
        out.append("<h3>Descriptions</h3>")
        for u in described:
            facts = [
                f
                for f in (
                    _age_text(u),
                    u.get("lithology"),
                    u.get("geomaterial") and f"GeoMaterial: {u['geomaterial']}",
                )
                if f
            ]
            src = u.get("description_source")
            badge = (
                ' <span class="badge">machine-read</span>'
                if src in MACHINE_SOURCES
                else ""
            )
            borrowed = (
                f" Borrowed from {_esc(u['description_from'])}, a neighboring map by the "
                "same publisher: this map has no description of the unit."
                if u.get("description_from")
                else ""
            )
            out.append(
                f'<div class="unit"><strong>{_unit_heading(u)}</strong>'
                + (
                    f'<div class="meta">{_esc(" · ".join(facts))}</div>'
                    if facts
                    else ""
                )
                + f'<p class="desc">{_esc(u["description"].strip())}</p>'
                + _record_html(u.get("record"))
                + (
                    f'<div class="note">From {_esc(SOURCE_LABELS.get(src, src))}.{borrowed}'
                    f"{badge}</div>"
                    if src
                    else ""
                )
                + "</div>"
            )
    out.append("</section>")
    return "\n".join(out)


# ------------------------------------------------------------ driver


@dataclass(frozen=True)
class OutputFile:
    format: str
    name: str  # file name in the output directory
    content_type: str
    bytes: int


@dataclass
class Outputs:
    files: list[OutputFile]
    datasets_read: int  # candidate parquets
    features: int  # polygons in the box
    summary: dict | None = None
    # Maps with polygons in the box that the exports leave out (#182).
    withheld: list[str] = field(default_factory=list)


CONTENT_TYPES = {
    ".gpkg": "application/geopackage+sqlite3",
    ".geojson": "application/geo+json",
    ".zip": "application/zip",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json",
}


def parse_formats(formats: Iterable[str] | None) -> tuple[str, ...]:
    """Validated, deduplicated formats, in ``FORMATS`` order. Raises
    ValueError on one it doesn't know."""
    wanted = set(formats or DEFAULT_FORMATS)
    if unknown := wanted - set(FORMATS):
        raise ValueError(
            f"unknown output format(s): {', '.join(sorted(unknown))}; "
            f"choose from {', '.join(FORMATS)}"
        )
    return tuple(f for f in FORMATS if f in wanted)


def lookup_maps(
    conn, box: Box, feature_url: Callable[[str], str], classification: str | None = None
) -> list[SourceMap]:
    return [
        SourceMap(
            url=feature_url(r["s3_feature_key"]),
            unit_column=r["unit_column"],
            **{k: r[k] for k in DATASET_INFO_KEYS},
        )
        for r in catalog(conn, box, classification=classification)
    ]


def lookup_units(
    conn, maps: Sequence[SourceMap], codes: Iterable[tuple[str, str]]
) -> list[MapUnit]:
    """The map unit of each ``(url, unit_code)``, by ``/report``'s rules."""
    by_url = {m.url: m for m in maps}
    codes = [(url, code) for url, code in codes if code is not None and url in by_url]
    ids = sorted({by_url[url].id for url, _ in codes})
    if not ids:
        return []
    code_map, norms = code_units(conn, ids)
    info = unit_info(conn, ids, extra=UNIT_COLUMNS)
    borrowed = borrowed_descriptions(conn, ids)
    unit_of = {
        (url, code): units_of_code(
            code_map, by_url[url].id, code, norms.get(by_url[url].id, set())
        )
        for url, code in codes
    }
    named = {(by_url[url].id, us[0]) for (url, _), us in unit_of.items() if us}
    tables = group_tables(conn)
    groups = lookup_groups(conn, named, tables)
    canonical = (
        canonical_descriptions(conn, groups.group_of, tables.numbers_differ)
        if tables.canonical
        else {}
    )
    records = (
        unit_records(conn, [r["id"] for r in info.values()]) if tables.records else {}
    )
    out = []
    for url, code in codes:
        ds = by_url[url].id
        us = unit_of[(url, code)]
        own = info.get((ds, us[0])) if us else None
        # A code with no description here may borrow the same unit's from
        # a neighboring map (#224); the unit id stays this map's.
        r = with_borrowed(own, borrowed.for_code(ds, code))
        if r is None:
            out.append(MapUnit(url=url, unit_code=code))
            continue
        lender = r["description_from"]
        # A code with no row here (all borrowed) is in no group.
        key = (ds, us[0]) if us else None
        g = groups.get(key) if key else None
        out.append(
            MapUnit(
                url=url,
                unit_code=code,
                unit_id=own["id"] if own else None,
                unit_code_norm=r["unit_code_norm"],
                name=r["name"],
                full_name=r["full_name"],
                age=r["age_text"],
                age_min_ma=_float(r["age_min_ma"]),
                age_max_ma=_float(r["age_max_ma"]),
                lithology=r["geomaterial"],
                geomaterial=r["geomaterial_std"],
                geomaterial_key=r["geomaterial_std_hkey"],
                description=r["description"],
                description_source=r["description_source"],
                description_from=(
                    sheet_label(lender["dataset"]["series"], lender["dataset"]["title"])
                    if lender
                    else None
                ),
                group_id=g.id if g else None,
                group_code=g.label_code_norm if g else None,
                group_name=g.label_name if g else None,
                canonical_description=canonical.get(key) if key else None,
                # The record reads this map's own description, not a borrowed one.
                record=records.get(own["id"]) if own and not lender else None,
            )
        )
    return out


# The records of some map units (#236), where the data has them
# (unit_groups.group_tables().records).
RECORDS_SQL = """
SELECT x.map_unit_id::text AS map_unit_id, x.label_source, x.summary, r.version
  FROM map_unit_extraction x
  LEFT JOIN model_run r ON r.id = x.model_run_id
 WHERE x.map_unit_id = ANY(CAST(:ids AS uuid[]))
"""


def report_record(label_source: str, model: str | None, summary: dict) -> dict:
    """The parts of a record the report lists: thickness, deposition and
    hazards, each with the sentence it was read from."""
    t = summary.get("thickness") or {}
    return {
        "source": label_source,
        "model": model,
        "thickness_min_m": t.get("min_m"),
        "thickness_max_m": t.get("max_m"),
        "thickness": [
            {"quote": v["quote"], "sentence": v["sentence"], "part": v.get("part")}
            for v in t.get("values") or []
        ],
        "deposition": [
            {
                "environments": d["environments"],
                "basis": d.get("basis"),
                "quote": d["quote"],
                "sentence": d["sentence"],
            }
            for d in summary.get("deposition") or []
        ],
        "hazards": [
            {"type": h["type"], "quote": h["quote"], "sentence": h["sentence"]}
            for h in summary.get("hazards") or []
        ],
    }


def unit_records(conn, ids: Iterable[str]) -> dict[str, dict]:
    """``report_record`` of each map unit id that has a record with
    something to list."""
    ids = sorted({str(i) for i in ids})
    if not ids:
        return {}
    out = {}
    for r in conn.execute(text(RECORDS_SQL), {"ids": ids}).mappings():
        summary = (
            r["summary"] if isinstance(r["summary"], dict) else json.loads(r["summary"])
        )
        rec = report_record(r["label_source"], r["version"], summary)
        if rec["thickness"] or rec["deposition"] or rec["hazards"]:
            out[r["map_unit_id"]] = rec
    return out


def _float(v) -> float | None:
    return None if v is None else float(v)


def build_outputs(
    engine,
    con,
    box: Box,
    out_dir: str | Path,
    *,
    feature_url: Callable[[str], str],
    formats: Iterable[str] | None = None,
    classification: str | None = None,
    cache: CoveringCache | None = None,
    generated_at: datetime | None = None,
    on_file: Callable[[OutputFile, Path], None] | None = None,
) -> Outputs:
    """Write the report's ``formats`` for ``box`` into ``out_dir``.

    ``engine`` is a SQLAlchemy engine on the catalog, or anything whose
    ``connect()`` opens a connection. ``con`` is a DuckDB connection that
    this call may use alone: it keeps temp tables on it while it runs, and
    drops them before it returns. ``feature_url`` turns an
    ``s3_feature_key`` into what ``read_parquet`` reads. ``on_file(file,
    path)`` is called as each file is written; it may move or delete the
    file, so the directory never needs to hold more than one export."""
    wanted = parse_formats(formats)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    con.execute("SET geometry_always_xy = true")
    try:
        return _build_outputs(
            engine,
            con,
            box,
            out,
            wanted,
            feature_url=feature_url,
            classification=classification,
            cache=cache,
            generated_at=generated_at,
            on_file=on_file,
        )
    finally:
        drop_temp_tables(con)


def _build_outputs(
    engine,
    con,
    box: Box,
    out: Path,
    wanted: tuple[str, ...],
    *,
    feature_url: Callable[[str], str],
    classification: str | None,
    cache: CoveringCache | None,
    generated_at: datetime | None,
    on_file: Callable[[OutputFile, Path], None] | None,
) -> Outputs:
    with engine.connect() as conn:
        maps = lookup_maps(conn, box, feature_url, classification)
    with engine.connect() as conn:  # its own connection: see exportable_ids
        allowed = exportable_ids(conn, [m.id for m in maps])
    maps = [replace(m, exportable=m.id in allowed) for m in maps]
    load_features(con, [FeatureFile(m.url, m.unit_column) for m in maps], box, cache)
    stats = code_stats(con)
    with engine.connect() as conn:
        units = lookup_units(conn, maps, [(url, code) for url, code, _, _ in stats])
    load_lookups(con, maps, units)

    files: list[OutputFile] = []

    def done(fmt: str, name: str) -> None:
        path = out / name
        f = OutputFile(fmt, name, CONTENT_TYPES[path.suffix], path.stat().st_size)
        files.append(f)
        if on_file is not None:
            on_file(f, path)

    if "gpkg" in wanted:
        write_gpkg(con, out / f"{LAYER}.gpkg")
        done("gpkg", f"{LAYER}.gpkg")
    if "geojson" in wanted:
        write_geojson(con, out / f"{LAYER}.geojson")
        done("geojson", f"{LAYER}.geojson")
    if "shp" in wanted:
        write_shapefile_zip(con, out / f"{LAYER}_shp.zip")
        done("shp", f"{LAYER}_shp.zip")
    summary = None
    if "summary" in wanted:
        summary = summarize(
            box,
            box_area_km2(con, box),
            maps,
            units,
            stats,
            classification=classification,
            generated_at=generated_at,
        )
        url_of = {m.id: m.url for m in maps}
        frame = Frame.fit(box)
        svgs = {
            m["dataset_id"]: map_svg(con, m, url_of[m["dataset_id"]], frame)
            for m in summary["maps"]
        }
        (out / "summary.html").write_text(render_summary_html(summary, svgs))
        done("summary", "summary.html")
        (out / "summary.json").write_text(
            json.dumps(summary, indent=1, ensure_ascii=False)
        )
        done("summary", "summary.json")

    with_polygons = {url for url, _, _, _ in stats}
    return Outputs(
        files=files,
        datasets_read=len(maps),
        features=sum(n for _, _, n, _ in stats),
        summary=summary,
        withheld=sorted(
            m.id for m in maps if not m.exportable and m.url in with_polygons
        ),
    )
