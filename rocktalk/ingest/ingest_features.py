"""Feature ingester v2: schema-aware.

Polls Dataset rows with status='pending', pulls every non-document
FileReference reachable from the dataset from S3, expands archives
(zip, tar and 7-zip, including ArcGIS .mpk / .ppkx packages; nested ones
depth <= 2), and inventories the geodatabases / GeoPackages / shapefiles /
CSV exports inside.

detect_schema.py then detects the schema family (GeMS, NCGMP09, NPS GRI,
UGS, ...) and picks exactly one map-unit polygon layer (never "all layers";
basemap, cross-section, CMU and T_1_* topology layers, reference layers such
as PLS grids and well points, and point or line layers are never chosen).
A map shipped as one package per plate (NMBGMR GM-36, #133) gets one such
layer per plate; the plates' polygons, DMUs and sidecars are merged.
That layer is reprojected to EPSG:4326 and written as one GeoParquet per
dataset, Hilbert-sorted with a bbox covering column (feature_parquet.py). The family's description / lookup table (GeMS
DescriptionOfMapUnits, GRI <park>unit) is read by read_dmu.py into map_unit
rows; families without one (MBMG, UGS, ...) get theirs from the polygon
attributes.

A multi-map container (#157), whose family names each feature's and each
unit's map (``Family.map_scope``: DDS 24, the AK GeMS multi-map repository,
keys its DMU on (product_id, map_unit)), is split into one dataset row per
map: same source page, ``source_layer`` '<map_scope>=<map id>', its own
parquet, map_unit rows (its DMU rows only) and feature_unit_codes, and the
title, date and scale from the family's map table. A map whose own
publication is linked by another NGMDB record is left to that record, and
the container lends that record's dataset the map's DMU rows for the codes
it has no description of (#17: MP 29's own packages have no DMU). The
container row itself ends with status 'split'.

A package that names both its surficial and its bedrock geologic map over
one area (a County Atlas Part A: sgpg.shp beside bgpg.shp) keeps the record's
dataset row for the layer selected as before, and its other map (the
selection's companion) gets a dataset row of its own: same source page,
``source_layer`` 'theme=bedrock' (or 'theme=surficial'), its own parquet,
map_unit rows and feature_unit_codes. Both rows then take their
classification from the layer's theme. A multi-map container is never read
for a companion. Which of the two is the record's own row follows NGMDB's
tag where the entry has just one theme (``ngmdb_item.themes``): a record
tagged bedrock keeps the bedrock map, with the surficial one as companion.

Descriptions the family doesn't provide are then looked for in sidecar
files in the same archive (sidecars.py, #5): lookup tables (UGS's
*_GeoUnitsAttributes.csv and kin), plain-text unit descriptions and FGDC
enumerated domains, anchored on the unit codes of the selected polygons.
Every expanded archive's member list is stored in archive_member.

A layer without a CRS is never assumed to be EPSG:4326: the .shp.xml and
FGDC spref metadata are tried, and if those don't settle it the dataset
fails with 'missing CRS'.

Mirrors the shape of download_worker.py: FOR UPDATE SKIP LOCKED claim,
per-row try/except, attempts counter with MAX_ATTEMPTS before final 'failed'.

Run:
    uv run python rocktalk/ingest/ingest_features.py                  # DB/S3 queue
    uv run python rocktalk/ingest/ingest_features.py --with-contacts  # also ContactsAndFaults
    uv run python rocktalk/ingest/ingest_features.py --shard 0/8      # one of 8 parallel workers
    uv run python rocktalk/ingest/ingest_features.py --local a.zip    # dry run, no DB/S3
    uv run python rocktalk/ingest/ingest_features.py --timeout 900    # per-dataset budget (s)
    uv run python rocktalk/ingest/ingest_features.py --publisher '%Utah%'  # one source only
    uv run python rocktalk/ingest/ingest_features.py --publisher "U.S. Geological Survey"
    uv run python rocktalk/ingest/ingest_features.py --dataset-id <uuid> ...  # only these pending rows
    uv run python rocktalk/ingest/ingest_features.py --reingest --dataset-id <uuid> ...  # redo these, any status
    uv run python rocktalk/ingest/ingest_features.py --ngmdb-id 114024 118898  # these records only

Each dataset's inventory and reads run in a child process with a time budget
(--timeout, default 10 min). One that runs past it fails with
'timeout: ...' and is not retried.

Parallel workers must use disjoint shards (--shard 0/N .. N-1/N): the claim
does not mark a row as taken, so unsharded workers can process the same row.
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import hashlib
from fnmatch import fnmatchcase
import html
import json
import logging
import multiprocessing
import pickle
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid
import warnings
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import geopandas as gpd
import pandas as pd
import py7zr
from dotenv import load_dotenv
from pyogrio.errors import DataSourceError
from pyproj import CRS
from sqlalchemy import text

if __package__ in (
    None,
    "",
):  # run as rocktalk/ingest/ingest_features.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect
from ingest import detect_schema
from ingest import e00_polygons
from ingest import feature_parquet
from ingest import mgs_codes
from ingest import read_dmu
import s3_cache
from ingest import sidecars
from units import unit_codes
from ingest.backfill_datasets import classify
from ingest.detect_schema import Family, Layer, Selection, UnsupportedFormat
from rocktalk.arcgis_export import split_service_url
from rocktalk.fgdc_crs import (
    find_metadata_crs,
    metadata_crs_candidates,
    pick_metadata_crs,
)
from rocktalk.parsers.ngmdb import NGMDB_FACTPAGE_URL
from rocktalk.resolvers.dggs import publication_id


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("ingest_features")


MAX_ATTEMPTS = 3

# Nested zips are expanded this many levels deep (outer zip = 1).
MAX_ZIP_DEPTH = 2
# Refuse archives that would expand past this (zip-bomb guard).
MAX_UNCOMPRESSED_BYTES = 8 * 1024**3

NON_ARCHIVE_ZIPS = {".kmz", ".docx", ".xlsx", ".pptx", ".odt", ".ods"}
# ArcGIS map / layer / project / geoprocessing packages are 7-zip archives
# around a file geodatabase or shapefiles (NMBGMR ships .mpk and .ppkx, #28).
SEVEN_ZIP_SUFFIXES = {".7z", ".mpk", ".mpkx", ".lpk", ".lpkx", ".ppkx", ".gpk"}
# Archive members that expand_archive opens in turn. A .exe is opened only
# when it is a self-extracting zip (MGS RHA-3's rrv.exe holds every coverage);
# any other is left alone, as expand_archive sniffs the content.
NESTED_ARCHIVE_SUFFIXES = {".zip", ".exe"} | SEVEN_ZIP_SUFFIXES
RASTER_EXTS = {".tif", ".tiff", ".img", ".jp2", ".ecw", ".sid", ".asc", ".dem"}
# Stand-alone metadata files (FGDC text/XML) a publication lists next to
# its archives. They're fetched, small ones only, to find a layer's CRS.
METADATA_SUFFIXES = {".txt", ".met", ".xml", ".fgd"}
MAX_METADATA_BYTES = 2 * 1024**2
# File types never worth downloading for feature ingest. A downloaded
# 'arcgis_service' row is not one: download_worker stored the layer as
# GeoJSON (`.../arcgis_layer.geojson`), which inventories as a loose layer.
DOCUMENT_TYPES = {
    "pdf",
    "doc",
    "docx",
    "htm",
    "html",
    "txt",
    "jpg",
    "jpeg",
    "png",
    "gif",
    "tif",
    "tiff",
    "sid",
    "jp2",
    "ecw",
    "met",
    "fgd",
}


# Wall-clock budget for one dataset's inventory, layer reads and unit
# lookups (#88). A dataset that runs past it fails with 'timeout: ...'.
DEFAULT_TIMEOUT_S = 600


class MissingCRS(Exception):
    """No usable coordinate reference system; never guess EPSG:4326."""


class NoVectorSource(Exception):
    """Nothing readable as a vector map-unit layer."""


class IngestTimeout(Exception):
    """Reading the dataset's files ran past the time budget."""


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _find_filereferences(conn, dataset_id):
    """Downloaded files reachable from the dataset's seed page.

    Dataset.source_page_id is the seed page, but FileReference rows are
    attached to the destination pages it links to, so go through the
    dataset_file view (seed page -> link -> destination page -> file).
    """
    return (
        conn.execute(
            text("""
        SELECT fr.id, fr.url, fr.storage_key, fr.file_type, fr.checksum,
               fr.file_size, df.anchor_text
          FROM dataset_file df
          JOIN filereference fr ON fr.id = df.filereference_id
         WHERE df.dataset_id = :did
           AND fr.status = 'downloaded'
           AND fr.storage_key IS NOT NULL
         ORDER BY fr.file_size DESC NULLS LAST
    """),
            {"did": dataset_id},
        )
        .mappings()
        .all()
    )


def _mark(conn, dataset_id, **fields):
    assigns = ", ".join(f"{k} = :{k}" for k in fields)
    params = {"id": dataset_id, **fields}
    conn.execute(
        text(f"""
        UPDATE dataset SET {assigns}, updated_at = NOW() WHERE id = :id
    """),
        params,
    )


def _mark_skipped(conn, dataset_id, reason):
    _clear_ingest(conn, dataset_id)
    _mark(conn, dataset_id, status="skipped", last_error=reason)


def _mark_failed(conn, dataset_id, err, attempts, final=False):
    final = final or attempts >= MAX_ATTEMPTS
    if final:
        _clear_ingest(conn, dataset_id)
    conn.execute(
        text("""
        UPDATE dataset
           SET status = :status,
               last_error = :err,
               updated_at = NOW()
         WHERE id = :id
    """),
        {
            "id": dataset_id,
            "status": "failed" if final else "pending",
            "err": str(err)[:4000],
        },
    )


def _unit_source(u: dict, family, default: str | None = None) -> str:
    return u.get("description_source") or default or family.description_source


_MAP_UNIT_COLUMNS = (
    "unit_code_raw",
    "unit_code_norm",
    "unit_code_fold",
    "name",
    "full_name",
    "age_text",
    "description",
    "hierarchy_key",
    "paragraph_style",
    "geomaterial",
    "geomaterial_confidence",
)

_INSERT_MAP_UNIT_SQL = """
INSERT INTO map_unit (
    dataset_id, unit_code_raw, unit_code_norm, unit_code_fold, name, full_name,
    age_text, description, hierarchy_key, paragraph_style,
    geomaterial, geomaterial_confidence, description_source,
    source_filereference_id, source_locator, extraction_confidence,
    schema_family, unit_kind
) VALUES (
    :dataset_id, :unit_code_raw, :unit_code_norm, :unit_code_fold, :name, :full_name,
    :age_text, :description, :hierarchy_key, :paragraph_style,
    :geomaterial, :geomaterial_confidence, :description_source,
    :source_filereference_id, CAST(:source_locator AS jsonb),
    :extraction_confidence,
    :schema_family, :unit_kind
)
"""


def _insert_map_unit(
    conn,
    dataset_id,
    u,
    src,
    ref_id,
    fam_name,
    *,
    unit_kind="geologic",
    locator=None,
    tail="",
):
    """Insert unit ``u`` as a map_unit row of ``dataset_id``. ``locator``
    replaces the unit's own source_locator; ``tail`` ends the statement."""
    return conn.execute(
        text(_INSERT_MAP_UNIT_SQL + tail),
        {
            **{k: u.get(k) for k in _MAP_UNIT_COLUMNS},
            "dataset_id": dataset_id,
            "description_source": src,
            "source_filereference_id": ref_id,
            "source_locator": json.dumps(locator or u["source_locator"]),
            "extraction_confidence": u.get("extraction_confidence", 1.0),
            "schema_family": fam_name,
            "unit_kind": unit_kind,
        },
    )


def _write_map_units(
    conn,
    dataset_id,
    ref_id,
    family,
    units,
    *,
    description_source=None,
    schema_family=None,
    plate_refs=None,
    unit_kind="geologic",
):
    """Replace this dataset's map_unit rows from the description source(s)
    the units came from (the family's table source, or 'attribute').
    ``unit_kind`` is what the units are (``detect_schema.unit_kind``).

    Sidecar descriptions pass their own ``description_source`` and
    ``schema_family`` (``family`` may then be None). A unit tagged with a
    ``plate`` (#133) came from file reference ``plate_refs[plate]``, not
    ``ref_id``.
    """
    fam_name = (
        schema_family
        if schema_family is not None
        else (family.name if family else None)
    )
    for src in dict.fromkeys(
        _unit_source(u, family, description_source) for u in units
    ):
        conn.execute(
            text("""
            DELETE FROM map_unit
             WHERE dataset_id = :did AND description_source = :src
        """),
            {"did": dataset_id, "src": src},
        )
    seen: set[tuple[str, str]] = set()
    for u in units:
        code = u["unit_code_norm"]
        src = _unit_source(u, family, description_source)
        if code is not None:
            if (code, src) in seen:  # unique (dataset, code, source): keep the first
                loc = u["source_locator"]
                log.warning(
                    "dataset=%s duplicate unit %r in %s; keeping first",
                    dataset_id,
                    code,
                    loc.get("table") or loc.get("layer") or loc,
                )
                continue
            seen.add((code, src))
        _insert_map_unit(
            conn,
            dataset_id,
            u,
            src,
            plate_refs[u["plate"]] if plate_refs and "plate" in u else ref_id,
            fam_name,
            unit_kind=unit_kind,
        )


def _write_archive_members(conn, ref_id, members):
    """Replace a FileReference's member manifest (#5)."""
    conn.execute(
        text("DELETE FROM archive_member WHERE filereference_id = :id"), {"id": ref_id}
    )
    for m in members:
        conn.execute(
            text("""
            INSERT INTO archive_member (filereference_id, path, size, kind, source)
            VALUES (:id, :path, :size, :kind, 'local')
            ON CONFLICT (filereference_id, path) DO NOTHING
        """),
            {"id": ref_id, "path": m.path[:2048], "size": m.size, "kind": m.kind},
        )


def feature_unit_codes(attrs, unit_column: str) -> list[dict]:
    """Distinct unit codes in ``unit_column`` across feature ``attrs``.

    ``attrs`` is an iterable of the parquet's JSON blobs (str or dict). The
    column is matched case-insensitively. Returns one dict per distinct raw
    value with its normalised code and feature count (#7).
    """
    want = unit_column.lower()
    counts: dict[str, int] = {}
    for a in attrs:
        if isinstance(a, str):
            try:
                a = json.loads(a)
            except ValueError:
                continue
        if not isinstance(a, dict):
            continue
        raw = unit_codes.unit_value(a, want)
        if raw:
            counts[raw] = counts.get(raw, 0) + 1
    out = []
    for raw, n in sorted(counts.items()):
        u = unit_codes.parse_unit_code(raw)
        if u is None:
            continue
        out.append(
            {
                "unit_code_raw": raw[:255],
                "unit_code_norm": u.norm[:255],
                "unit_code_fold": u.fold[:255],
                "queried": u.queried,
                "components": list(u.components),
                "n_features": n,
            }
        )
    return out


def _write_feature_unit_codes(conn, dataset_id, unit_column, codes):
    """Replace this dataset's feature_unit_codes rows."""
    conn.execute(
        text("DELETE FROM feature_unit_codes WHERE dataset_id = :did"),
        {"did": dataset_id},
    )
    for c in codes:
        conn.execute(
            text("""
            INSERT INTO feature_unit_codes (
                dataset_id, unit_code_raw, unit_code_norm, unit_code_fold,
                queried, components, unit_column, n_features
            ) VALUES (
                :dataset_id, :unit_code_raw, :unit_code_norm, :unit_code_fold,
                :queried, :components, :unit_column, :n_features
            )
        """),
            {**c, "dataset_id": dataset_id, "unit_column": unit_column},
        )


# map_unit sources this ingester writes (family table, polygon attributes,
# sidecars). pdf_text / pdf_ocr / llm_extracted / manual rows come from
# other tools and are left alone.
INGESTER_SOURCES = ("attribute", "gems_dmu", "lookup_table", "fgdc_metadata")


def _drop_maps(conn, dataset_id, keep=()) -> None:
    """Delete the datasets of the maps an earlier run split ``dataset_id``
    into (#157), except ``keep``. They are the rows with its source page and
    a ``source_layer``; their map_unit and feature_unit_codes rows go with
    them (ON DELETE CASCADE). Their parquets stay in S3, unreferenced, like
    the ones _clear_ingest drops the key of."""
    conn.execute(
        text("""
        DELETE FROM dataset m
         USING dataset c
         WHERE c.id = :id AND c.source_layer IS NULL
           AND m.source_page_id = c.source_page_id AND m.source_layer IS NOT NULL
           AND m.id <> ALL(CAST(:keep AS uuid[]))
    """),
        {"id": dataset_id, "keep": [str(k) for k in keep]},
    )


def _clear_ingest(conn, dataset_id, keep_maps=()) -> None:
    """Drop what an earlier ingest wrote: the features key, bbox, counts,
    the ingester's map_unit and feature_unit_codes rows, and the datasets of
    the maps it split the dataset into (but ``keep_maps``).

    Called when a run ends skipped or finally failed. A re-ingest after a
    selection change (#87) can find no polygon layer left (an Indiana PLSS
    grid, a DGGS lidar footprint) or a new layer with no CRS; the old layer's
    rows must not outlive it. map_unit_best, unit_join_coverage and the
    unit -> features lookup don't filter on status. unit_column is kept: it
    may be a reviewed setting, and it is only read for ingested datasets.
    A first attempt has nothing to clear.
    """
    conn.execute(
        text("""
        UPDATE dataset
           SET s3_feature_key = NULL, feature_count = NULL, source_crs = NULL,
               bbox_minx = NULL, bbox_miny = NULL, bbox_maxx = NULL, bbox_maxy = NULL,
               schema_family = NULL, ingested_at = NULL
         WHERE id = :id
    """),
        {"id": dataset_id},
    )
    conn.execute(
        text("""
        DELETE FROM map_unit
         WHERE dataset_id = :did AND description_source = ANY(CAST(:src AS text[]))
    """),
        {"did": dataset_id, "src": list(INGESTER_SOURCES)},
    )
    conn.execute(
        text("DELETE FROM feature_unit_codes WHERE dataset_id = :did"),
        {"did": dataset_id},
    )
    _drop_maps(conn, dataset_id, keep_maps)


def _write_unit_rows(conn, dataset_id, res: "IngestResult") -> None:
    """Replace everything derived from the selected layer: the dataset's
    unit_column, its ingester-sourced map_unit rows and feature_unit_codes.

    A re-ingest can select a different layer (#87), so rows from the old
    layer are cleared even when the new one yields none. A unit_column set
    earlier (tag_unit_columns, possibly by hand) is kept while the selected
    layer still has that column; '' (reviewed, no unit column) is kept too.

    Rows a split container lent this dataset (:func:`_lend_units`) are kept
    unless this ingest has rows of their source: the dataset's own table
    then replaces them.
    """
    fam = res.selection.family
    ref_id = res.origin["id"]
    plate_refs = (
        [p.group.origin["id"] for p in res.selection.all_plates]
        if res.selection.plates
        else None
    )
    conn.execute(
        text("""
        DELETE FROM map_unit
         WHERE dataset_id = :did AND description_source = ANY(CAST(:src AS text[]))
           AND source_locator->>'lent_by' IS NULL
    """),
        {"did": dataset_id, "src": list(INGESTER_SOURCES)},
    )
    conn.execute(
        text("""
        UPDATE dataset
           SET unit_column = CASE
                   WHEN unit_column = '' OR lower(unit_column) = ANY(CAST(:fields AS text[]))
                       THEN unit_column
                   ELSE CAST(:u AS varchar) END
         WHERE id = :id
    """),
        {
            "u": res.unit_column,
            "id": dataset_id,
            "fields": [f.lower() for f in res.selection.polygon.fields],
        },
    )
    kind = detect_schema.unit_kind(res.selection.polygon_layer_names)
    if fam and res.units:
        _write_map_units(
            conn,
            dataset_id,
            ref_id,
            fam,
            res.units,
            plate_refs=plate_refs,
            unit_kind=kind,
        )
    for sc in res.sidecars or []:
        _write_map_units(
            conn,
            dataset_id,
            ref_id,
            fam,
            sc.units,
            description_source=sc.description_source,
            schema_family=fam.name if fam else None,
            plate_refs=plate_refs,
            unit_kind=kind,
        )
    unit_col = conn.execute(
        text("SELECT unit_column FROM dataset WHERE id = :id"), {"id": dataset_id}
    ).scalar()
    polys = res.features[
        res.features["source_layer"].isin(res.selection.polygon_layer_names)
    ]
    _write_feature_unit_codes(
        conn,
        dataset_id,
        unit_col,
        feature_unit_codes(polys["attrs"], unit_col) if unit_col else [],
    )


# ---------------------------------------------------------------------------
# Archives
# ---------------------------------------------------------------------------


def _download_from_s3(s3, bucket, key, dest_dir: Path) -> Path:
    """The object as ``dest_dir/<its name>``: a link into the shared S3 cache
    (s3_cache.py), downloaded only if no worktree has it cached yet. Raises
    s3_cache.EgressCapExceeded past the day's egress cap."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    return s3_cache.download_file(s3, bucket, key, dest_dir / Path(key).name)


def _member_target(name: str, out: Path) -> Path | None:
    """Where archive member ``name`` lands under resolved ``out``, or None
    (logged) when it would escape it: absolute, drive-letter or ``..`` paths."""
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if (
        not parts
        or name.startswith(("/", "\\"))
        or ".." in parts
        or re.match(r"^[A-Za-z]:", parts[0])
    ):
        log.warning("skipping unsafe archive member %r", name)
        return None
    target = (out / Path(*parts)).resolve()
    if out not in target.parents and target != out:
        log.warning("skipping unsafe archive member %r", name)
        return None
    return target


def _safe_extract(zf: zipfile.ZipFile, out: Path) -> None:
    """Extract without escaping ``out``. Contents are data only, never run."""
    total = sum(i.file_size for i in zf.infolist())
    if total > MAX_UNCOMPRESSED_BYTES:
        raise ValueError(f"archive expands to {total} bytes; refusing")
    out = out.resolve()
    for info in zf.infolist():
        target = _member_target(info.filename, out)
        if target is None:
            continue
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)


_SEVEN_ZIP_MAGIC = b"7z\xbc\xaf\x27\x1c"


def is_7z(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(len(_SEVEN_ZIP_MAGIC)) == _SEVEN_ZIP_MAGIC
    except OSError:
        return False


def _extract_7z(path: Path, out: Path) -> None:
    """Expand a 7-zip archive (.7z, ArcGIS .mpk / .ppkx) into ``out``.

    Only regular files and directories whose paths stay inside ``out`` are
    extracted; symlinks, junctions and unsafe names are skipped. Encrypted
    archives raise ValueError.
    """
    out.mkdir(parents=True, exist_ok=True)
    out = out.resolve()
    try:
        z = py7zr.SevenZipFile(path)
    except py7zr.exceptions.PasswordRequired:  # encrypted header
        raise ValueError(f"{path.name} is encrypted") from None
    with z:
        if z.needs_password():
            raise ValueError(f"{path.name} is encrypted")
        entries = z.files
        total = sum(f.uncompressed or 0 for f in entries if not f.is_directory)
        if total > MAX_UNCOMPRESSED_BYTES:
            raise ValueError(f"archive expands to {total} bytes; refusing")
        targets = []
        for f in entries:
            if f.is_symlink or f.is_junction or f.is_socket:
                log.warning("skipping link archive member %r", f.filename)
                continue
            if _member_target(f.filename, out) is not None:
                targets.append(f.filename)
        if targets:
            z.extract(path=out, targets=targets)


_TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.z", ".taz")


def _decompress_lzw(path: Path, dest: Path) -> None:
    """Unix `compress` (.Z) files, common in 1990s USGS open-file reports.
    Python's stdlib can't read LZW; gzip -d can."""
    with open(dest, "wb") as out:
        subprocess.run(["gzip", "-dc", str(path)], stdout=out, check=True)


def _extract_tar(path: Path, out: Path) -> None:
    """Expand a .tar / .tar.gz / .tgz / .tar.Z (LZW) archive into ``out``."""
    tar_path = path
    if path.name.lower().endswith((".tar.z", ".taz")):
        tar_path = out.parent / (path.name + ".tar")
        _decompress_lzw(path, tar_path)
    with tarfile.open(tar_path) as tf:
        total = sum(m.size for m in tf.getmembers())
        if total > MAX_UNCOMPRESSED_BYTES:
            raise ValueError(f"archive expands to {total} bytes; refusing")
        # filter="data" rejects absolute paths, `..`, links out of the tree
        # and device files; the archive is untrusted.
        tf.extractall(out, filter="data")


def expand_archive(path: Path, out: Path, depth: int = 1) -> Path:
    """Expand ``path`` into ``out`` and recurse into nested archives.

    Returns the root to inventory: ``out`` for archives, ``path`` itself for
    plain files. Nested ``foo.zip`` (or ``foo.mpk``) lands next to itself as
    ``foo_unz/``. Tarballs (including Unix-compressed ``.tar.Z``) and 7-zip
    archives, which ArcGIS map and project packages are, are expanded too.
    """
    if path.is_file() and path.name.lower().endswith(_TAR_SUFFIXES):
        out.mkdir(parents=True, exist_ok=True)
        _extract_tar(path, out)
    elif path.is_file() and is_7z(path):
        _extract_7z(path, out)
    # Sniff content, not the suffix: S3 keys inherit URL names, and e.g. the
    # AZGS collection endpoint serves a zip with no extension. KMZ/Office
    # files are zips too, but not archives of GIS data.
    elif (
        path.is_dir()
        or path.suffix.lower() in NON_ARCHIVE_ZIPS
        or not zipfile.is_zipfile(path)
    ):
        return path
    else:
        out.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path) as zf:
            _safe_extract(zf, out)
    for nested in sorted(out.rglob("*")):
        if nested.suffix.lower() not in NESTED_ARCHIVE_SUFFIXES or not nested.is_file():
            continue
        if depth >= MAX_ZIP_DEPTH:
            log.info(
                "not expanding %s: nested deeper than %d", nested.name, MAX_ZIP_DEPTH
            )
            continue
        try:
            expand_archive(nested, nested.with_name(nested.stem + "_unz"), depth + 1)
        except (zipfile.BadZipFile, py7zr.exceptions.ArchiveError, ValueError) as e:
            log.warning("nested archive %s unreadable: %s", nested.name, e)
    return out


def _is_raster_only(root: Path) -> bool:
    if root.is_file():
        return root.suffix.lower() in RASTER_EXTS
    files = [p for p in root.rglob("*") if p.is_file()]
    if not files:
        return False
    return all(p.suffix.lower() in RASTER_EXTS for p in files)


def _ref_type(ref) -> str:
    ft = (ref.get("file_type") or "").lower().lstrip(".")
    if not ft:
        ft = Path((ref.get("url") or "").split("?")[0]).suffix.lower().lstrip(".")
    return ft


def _is_document(ref) -> bool:
    return _ref_type(ref) in DOCUMENT_TYPES


def _is_metadata_file(ref) -> bool:
    """A stand-alone file that may be FGDC metadata (read for a CRS only)."""
    size = ref.get("file_size")
    return ("." + _ref_type(ref)) in METADATA_SUFFIXES and (
        size is None or size <= MAX_METADATA_BYTES
    )


def _download_metadata(s3, bucket, refs, dest: Path) -> tuple[Path, ...]:
    """Fetch stand-alone metadata files into ``dest``; () if there are none."""
    got = 0
    for i, ref in enumerate(refs):
        try:
            local = _download_from_s3(s3, bucket, ref["storage_key"], dest / str(i))
        except Exception as e:  # metadata is only a CRS fallback
            log.warning("metadata ref %s not fetched: %s", ref["id"], e)
            continue
        got += local.exists()
    return (dest,) if got else ()


# ---------------------------------------------------------------------------
# CRS
# ---------------------------------------------------------------------------

_WKT = re.compile(r"<WKT>\s*((?:PROJCS|GEOGCS|PROJCRS|GEOGCRS)\[.*?)\s*</WKT>", re.S)
_IDENT = re.compile(r'<identCode\s+code="(\d{4,6})"')


def _datum(dn: str) -> str | None:
    d = dn.lower()
    if "1983" in d or "nad83" in d or "nad 83" in d:
        return "nad83"
    if "1927" in d or "nad27" in d or "nad 27" in d:
        return "nad27"
    if "wgs" in d and "84" in d:
        return "wgs84"
    return None


def crs_from_metadata(xml_text: str) -> CRS | None:
    """CRS from an ArcGIS .shp.xml (Esri WKT / identCode) or FGDC <spref>."""
    t = html.unescape(xml_text)
    m = _WKT.search(t)
    if m:
        try:
            return CRS.from_wkt(m.group(1))
        except Exception:
            pass
    m = _IDENT.search(t)
    if m:
        try:
            return CRS.from_epsg(int(m.group(1)))
        except Exception:
            pass
    spref = re.search(r"<spref>(.*?)</spref>", t, re.S | re.I)
    if not spref:
        return None
    s = spref.group(1)
    dn = re.search(r"<horizdn>(.*?)</horizdn>", s, re.S | re.I)
    datum = _datum(dn.group(1)) if dn else None
    zone = re.search(r"<utmzone>\s*(-?\d+)\s*</utmzone>", s, re.I)
    if zone and datum:
        z = int(zone.group(1))
        if z < 0:
            return None  # southern hemisphere: not in scope, don't guess
        base = {"nad83": 26900, "nad27": 26700, "wgs84": 32600}[datum]
        if (datum == "wgs84" and 1 <= z <= 60) or (datum != "wgs84" and 1 <= z <= 23):
            return CRS.from_epsg(base + z)
        return None
    if (
        re.search(r"<geograph\b", s, re.I)
        and not re.search(r"<planar>", s, re.I)
        and datum
    ):
        return CRS.from_epsg({"nad83": 4269, "nad27": 4267, "wgs84": 4326}[datum])
    return None


def _agreed(found: dict, what: str) -> tuple[CRS | None, str | None]:
    """The one CRS in ``{wkt: (CRS, source name)}``, or (None, None)."""
    if len(found) == 1:
        return next(iter(found.values()))
    if len(found) > 1:
        log.warning(
            "%s disagree on CRS (%s); not guessing",
            what,
            ", ".join(v[1] for v in found.values()),
        )
    return None, None


def _coverage_crs(searches: list[Path], exclude: Path) -> tuple[CRS | None, str | None]:
    """CRS of the ArcInfo export (.e00) files and binary coverages under
    ``searches``, when they all agree.

    Legacy USGS archives ship each coverage twice: as an .e00 export, whose
    PRJ section ArcInfo wrote, and as shapefiles converted without a .prj
    (SIM 2836: elgeolt.e00 next to elgeoltp.shp).
    """
    import pyogrio

    sources = []
    for search in searches:
        sources += sorted(
            p for p in search.rglob("*") if p.suffix.lower() == ".e00" and p.is_file()
        )
        sources += sorted(p.parent for p in search.rglob("arc.adf"))
    found: dict[str, tuple[CRS, str]] = {}
    for src in sources[:50]:
        if src == exclude:
            continue
        try:
            layers = pyogrio.list_layers(src)
            wkt = (
                pyogrio.read_info(src, layer=layers[0][0])["crs"]
                if len(layers)
                else None
            )
            crs = CRS.from_user_input(wkt) if wkt else None
        except Exception:
            continue
        if crs is not None:
            found.setdefault(crs.to_wkt(), (crs, src.name))
    return _agreed(found, "coverages")


def _sibling_prj_crs(shp: Path) -> tuple[CRS | None, str | None]:
    """CRS of the other shapefiles' .prj files in the same directory, when
    they agree: I-1420 NK-13's chesAV.zip has geo_lin_arc.prj but no .prj
    for geo_net_poly.shp."""
    if shp.suffix.lower() != ".shp":
        return None, None
    found: dict[str, tuple[CRS, str]] = {}
    for prj in sorted(shp.parent.glob("*")):
        if prj.suffix.lower() != ".prj" or prj.stem.lower() == shp.stem.lower():
            continue
        try:
            crs = CRS.from_user_input(prj.read_text(errors="replace").strip())
        except Exception:
            continue
        found.setdefault(crs.to_wkt(), (crs, prj.name))
    return _agreed(found, "sibling .prj files")


def recover_crs(
    layer: Layer,
    root: Path,
    metadata_dirs: tuple[Path, ...] = (),
    sibling_roots: tuple[Path, ...] = (),
) -> tuple[CRS | None, str | None]:
    """Look for a CRS in, in order: the layer's .shp.xml; the .prj files of
    the shapefiles next to it; the archive's XML metadata; its .e00 exports
    and coverages; its FGDC metadata; then the same in the publication's
    other archives (`sibling_roots`), and its stand-alone metadata files
    (`metadata_dirs`, like I-1420 NM-14's winmet.txt).

    Each source is only trusted if every file that states a CRS agrees
    (FGDC metadata: or exactly one is named after the layer).
    """
    p = layer.path
    if p.is_file():
        for xml in (p.with_name(p.name + ".xml"), p.with_suffix(".xml")):
            if xml.exists():
                crs = crs_from_metadata(xml.read_text(errors="replace"))
                if crs:
                    return crs, xml.name
        crs, where = _sibling_prj_crs(p)
        if crs is not None:
            return crs, where
    found: dict[str, tuple[CRS, str]] = {}
    search = root if root.is_dir() else root.parent
    for xml in sorted(search.rglob("*.xml")):
        if any(part.lower().endswith(".gdb") for part in xml.parts):
            continue
        try:
            crs = crs_from_metadata(xml.read_text(errors="replace"))
        except Exception:
            continue
        if crs:
            found.setdefault(crs.to_wkt(), (crs, xml.name))
    if len(found) > 1:
        _agreed(found, "XML metadata in the archive")
        return None, None
    if found:
        return next(iter(found.values()))
    crs, where = _coverage_crs([search], exclude=p)
    if crs is not None:
        return crs, where
    # FGDC metadata in indented-text form (`Metadata.txt`, `*.met`), with
    # an EPSG-able projection (DOGAMI GMS-112, #33) or custom parameters
    # (I-1420 Albers, #14).
    crs, where = find_metadata_crs(search, layer_name=layer.name)
    if crs is not None:
        return crs, f"FGDC metadata {where}"
    # The publication's other archives (I-1420's chesGIS.zip of .e00 exports
    # next to chesAV.zip of shapefiles; the original tarball next to NGMDB's
    # shapefile repackaging) and its stand-alone metadata files.
    others = [r if r.is_dir() else r.parent for r in sibling_roots]
    others = [r for r in others if r != search]
    crs, where = _coverage_crs(others, exclude=p)
    if crs is not None:
        return crs, where
    crs, where = pick_metadata_crs(
        metadata_crs_candidates(*others, *metadata_dirs), layer.name
    )
    if crs is not None:
        return crs, f"FGDC metadata {where}"
    return None, None


def _crs_label(crs: CRS) -> str:
    """'EPSG:26917', or for a custom CRS (FGDC parameters, .e00 PRJ) a short
    PROJ string ('+proj=tmerc +lat_0=0 +lon_0=-108 +k=0.9996 ...'), so
    dataset.source_crs never says just 'unknown'."""
    auth = crs.to_authority(min_confidence=70)
    if auth:
        return f"{auth[0]}:{auth[1]}"
    if crs.name and crs.name.lower() not in ("unknown", "unnamed"):
        return crs.name[:64]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # "you will likely lose ... information"
        proj = crs.to_proj4() or ""
    proj = re.sub(r"\s*\+(no_defs|type=crs|units=m)\b", "", proj).strip()
    return (proj or "unknown")[:64]


def _check_coordinates(gdf: gpd.GeoDataFrame, label: str) -> None:
    """Fail when a geographic CRS is attached to projected-scale coordinates."""
    if gdf.crs is None or not gdf.crs.is_geographic or gdf.empty:
        return
    minx, miny, maxx, maxy = gdf.total_bounds
    if minx < -180.5 or maxx > 180.5 or miny < -90.5 or maxy > 90.5:
        raise MissingCRS(
            f"missing CRS: {label} is tagged {_crs_label(gdf.crs)} but its "
            f"coordinates look projected (bounds {minx:.0f},{miny:.0f},{maxx:.0f},{maxy:.0f})"
        )


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


MANUAL_CRS_CSV = Path(__file__).with_name("manual_crs.csv")


def manual_crs(path: Path, table: Path | None = None) -> tuple[CRS | None, str | None]:
    """The CRS a person worked out for this exact file (manual_crs.csv, keyed
    by the file's sha256, with the evidence), for a layer that ships with no
    statement of one anywhere. Only asked after everything else."""
    table = table or MANUAL_CRS_CSV
    if not path.is_file() or not table.exists():
        return None, None
    with table.open(newline="") as f:
        rows = {r["sha256"]: r for r in csv.DictReader(f)}
    if not rows:
        return None, None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    row = rows.get(h.hexdigest())
    if row is None:
        return None, None
    return CRS.from_user_input(row["crs"]), f"manual_crs.csv ({row['file']})"


def _unique_columns(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Rename repeated column names (NAME, NAME_2, ...). A shapefile made
    from an ArcInfo coverage cuts both 'SGPG83_DNR#' and 'SGPG83_DNR-ID' to
    SGPG83_DNR; pandas then hands back a frame, not a column, for that name."""
    if gdf.columns.is_unique:
        return gdf
    taken, seen, names = set(gdf.columns), set(), []
    for c in gdf.columns:
        name = c
        if c in seen:
            n = 2
            while (name := f"{c}_{n}") in taken:
                n += 1
        seen.add(c)
        taken.add(name)
        names.append(name)
    out = gdf.copy()
    out.columns = names
    return out


def read_layer(
    layer: Layer,
    root: Path,
    metadata_dirs: tuple[Path, ...] = (),
    sibling_roots: tuple[Path, ...] = (),
) -> tuple[gpd.GeoDataFrame, CRS]:
    if e00_polygons.is_pal(layer.path, layer.layer):
        gdf = e00_polygons.read_pal(layer.path)  # AVCE00's PAL reader takes hours (#88)
    else:
        # GDAL accepts rings that don't close (it warns "Non closed ring
        # detected"), but GEOS refuses to build them, which failed the
        # whole dataset (AZGS Vulture Mountains Plate 2). "fix" closes
        # them; a geometry it can't fix comes back None and is dropped.
        gdf = gpd.read_file(
            layer.path, layer=layer.layer, engine="pyogrio", on_invalid="fix"
        )
    gdf = mgs_codes.add_labels(_unique_columns(gdf))
    if gdf.crs is None:
        crs, where = recover_crs(layer, root, metadata_dirs, sibling_roots)
        if crs is None:
            crs, where = manual_crs(layer.path)
        if crs is None:
            raise MissingCRS(
                f"missing CRS: {layer.label()} has no .prj / spatial reference, "
                "and no .shp.xml, .e00 export or FGDC metadata states one"
            )
        if crs.is_projected and not gdf.empty:
            minx, miny, maxx, maxy = gdf.total_bounds
            if -180.5 <= minx and maxx <= 180.5 and -90.5 <= miny and maxy <= 90.5:
                # Degrees under a projected CRS would land near the
                # projection's origin, looking plausible but wrong.
                raise MissingCRS(
                    f"missing CRS: {layer.label()} coordinates look like degrees "
                    f"(bounds {minx:.3f},{miny:.3f},{maxx:.3f},{maxy:.3f}) but {where} "
                    f"states a projected CRS ({_crs_label(crs)})"
                )
        log.info(
            "CRS for %s recovered from %s: %s", layer.label(), where, _crs_label(crs)
        )
        gdf = gdf.set_crs(crs)
    _check_coordinates(gdf, layer.label())
    return gdf, gdf.crs


def read_unit_layers(
    sel: Selection,
    root: Path,
    metadata_dirs: tuple[Path, ...] = (),
    sibling_roots: tuple[Path, ...] = (),
) -> tuple[gpd.GeoDataFrame, CRS, list]:
    """Read a group's per-unit layers (#24) as one map-unit layer.

    Each layer's features get its unit code in ``UNIT_LAYER_COLUMN``.
    Returns the union in the first layer's CRS (for unit codes and
    sidecars), that CRS, and one EPSG:4326 feature frame per layer, each
    keeping its own layer name as ``source_layer``.
    """
    col = detect_schema.UNIT_LAYER_COLUMN
    parts, frames, crs = [], [], None
    for code, layer in sel.unit_layers:
        gdf, layer_crs = read_layer(layer, root, metadata_dirs, sibling_roots)
        crs = crs or layer_crs
        # A field already called MapUnit loses to the layer name, which is
        # what the publisher keyed the unit on.
        gdf = gdf.drop(columns=[c for c in gdf.columns if c.lower() == col.lower()])
        gdf.insert(0, col, code)
        frames.append(_to_feature_frame(gdf, layer.name).to_crs(4326))
        parts.append(gdf)
    return _union(parts, crs), crs, frames


def _union(parts: list[gpd.GeoDataFrame], crs) -> gpd.GeoDataFrame:
    """Layers read separately as one frame in ``crs``. Attribute columns
    that only some of them have are left empty for the rest."""
    out = []
    for gdf in parts:
        if gdf.geometry.name != "geometry":
            gdf = gdf.rename_geometry("geometry")
        out.append(gdf if gdf.crs == crs else gdf.to_crs(crs))
    return gpd.GeoDataFrame(
        pd.concat(out, ignore_index=True), geometry="geometry", crs=crs
    )


def _read_plate(
    sel: Selection,
    root: Path,
    metadata_dirs: tuple[Path, ...] = (),
    sibling_roots: tuple[Path, ...] = (),
) -> tuple[gpd.GeoDataFrame, CRS, list]:
    """One plate's map-unit polygons in their own CRS, that CRS, and its
    EPSG:4326 feature frames: the polygons, then the contacts if selected."""
    if sel.unit_layers:
        gdf, crs, frames = read_unit_layers(sel, root, metadata_dirs, sibling_roots)
    else:
        gdf, crs = read_layer(sel.polygon, root, metadata_dirs, sibling_roots)
        frames = [_to_feature_frame(gdf, sel.polygon.name).to_crs(4326)]
    if sel.contacts is not None:
        try:
            cgdf, _ = read_layer(sel.contacts, root, metadata_dirs, sibling_roots)
            frames.append(_to_feature_frame(cgdf, sel.contacts.name).to_crs(4326))
        except MissingCRS as e:
            log.warning("dropping contacts layer: %s", e)
    return gdf, crs, frames


def _plate_units(
    sel: Selection, gdf: gpd.GeoDataFrame, root: Path, groups: tuple = ()
) -> list[dict]:
    """One plate's map_unit dicts: its family's unit table, else the unit
    text on its polygons. A unit table from another of ``groups`` (a
    feature service's table export) is located by its own URL."""
    fam = sel.family
    if fam and sel.unit_table is not None:
        units = read_dmu.read_units(sel.unit_table, fam, root)
        url = _origin_url(sel.group.origin)
        table_url = next(
            (
                _origin_url(g.origin)
                for g in groups
                if any(lyr is sel.unit_table for lyr in g.layers)
            ),
            None,
        )
        if table_url and table_url != url:  # a service table exported apart
            for u in units:
                u["source_locator"]["url"] = table_url
        return units
    if fam and fam.attribute_columns:
        try:
            container = str(sel.polygon.path.relative_to(root))
        except ValueError:
            container = sel.polygon.path.name
        return read_dmu.units_from_attributes(
            pd.DataFrame(gdf.drop(columns=gdf.geometry.name)),
            fam,
            sel.polygon.name,
            container,
        )
    return []


@dataclass(frozen=True)
class _ChildOrigin:
    """An origin as :func:`ingest_sources_budgeted`'s child sees it: its
    index in the parent's list and its URL. FileReference rows stay in the
    parent, but the child needs the URL to pair a feature service's layer
    and table exports and to record which one the units came from (#299)."""

    index: int
    url: str | None


def _origin_url(origin) -> str | None:
    if isinstance(origin, _ChildOrigin):
        return origin.url
    return origin.get("url") if hasattr(origin, "get") else None


def _same_service(a, b) -> bool:
    """Whether two origins are layers of one ArcGIS service. Origins with
    no URL (``--local`` paths) are taken to be."""
    urls = (_origin_url(a), _origin_url(b))
    if None in urls:
        return True
    services = [split_service_url(u) for u in urls]
    return all(services) and services[0][0] == services[1][0]


def _description_length(u: dict) -> int:
    return len((u.get("description") or "").strip())


def merge_plate_units(units: list[dict]) -> list[dict]:
    """The units of a map's plates as one list (#133).

    ``units`` hold each plate's rows in plate order, each tagged with its
    ``plate`` index. Adjacent plates' DMUs share codes (NMBGMR ships the
    whole publication's DMU with each plate), and map_unit keeps one row
    per (dataset, code, description source). A code on several plates
    keeps the row with the longest description, the earlier plate's on a
    tie. A heading an earlier plate already has is dropped. Duplicates
    within one plate are kept for _write_map_units, which keeps the first.
    """
    out: list[dict] = []
    at: dict[tuple, int] = {}
    heading_plate: dict[tuple, int] = {}
    for u in units:
        plate = u["plate"]
        code = u.get("unit_code_norm")
        if code is None:
            key = (u.get("name"), u.get("paragraph_style"), u.get("description"))
            if heading_plate.setdefault(key, plate) == plate:
                out.append(u)
            continue
        key = (code, u.get("description_source"))
        i = at.get(key)
        if i is None:
            at[key] = len(out)
            out.append(u)
            continue
        kept = out[i]
        if kept["plate"] == plate:
            out.append(u)
        elif _description_length(u) > _description_length(kept):
            log.info(
                "unit %s: plate %d's description is longer than plate %d's; keeping it",
                code,
                plate,
                kept["plate"],
            )
            out[i] = u
        elif (u.get("description") or "").strip() != (
            kept.get("description") or ""
        ).strip():
            log.info(
                "unit %s: plate %d's description differs from plate %d's; keeping "
                "plate %d's (longer or first)",
                code,
                plate,
                kept["plate"],
                kept["plate"],
            )
    return out


def _to_feature_frame(gdf: gpd.GeoDataFrame, source_layer: str) -> gpd.GeoDataFrame:
    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]
    gdf = gdf.rename_geometry("geom") if gdf.geometry.name != "geom" else gdf
    non_geom = [c for c in gdf.columns if c != "geom"]
    # Attribute columns collapse into a JSON 'attrs' blob to keep a stable
    # parquet schema across datasets.
    attrs = gdf[non_geom].astype(object).where(gdf[non_geom].notna(), None)
    return gpd.GeoDataFrame(
        {
            "source_layer": source_layer,
            "attrs": [
                json.dumps(r, default=str) for r in attrs.to_dict(orient="records")
            ],
            "geom": gdf.geometry.values,
        },
        geometry="geom",
        crs=gdf.crs,
    )


@dataclass
class MapInfo:
    """One map of a multi-map container (#157), from the family's map table."""

    scope: str  # Family.map_scope ('product_id')
    map_id: str  # its value for this map (see _map_key)
    title: str | None = None
    label: str | None = None
    publication_date: str | None = None  # year, like dataset.publication_date
    map_scale: str | None = None  # '1:63,360'
    citation: str | None = None  # URL of the map's own publication

    @property
    def source_layer(self) -> str:
        """The map's dataset.source_layer: unique among its page's rows."""
        return f"{self.scope}={self.map_id}"

    def name(self) -> str:
        return self.label or self.title or self.map_id


@dataclass
class IngestResult:
    features: gpd.GeoDataFrame  # EPSG:4326
    selection: Selection
    units: list[dict]
    source_crs: str
    unit_column: str | None
    origin: object  # FileReference row (or None for --local)
    root: Path
    sidecars: list = None  # sidecars.SidecarUnits found in `root`
    note: str | None = None  # why an ingested dataset has no units
    # A split multi-map container (#157): one result per map, each with its
    # features, its own unit table rows and its ``map_info``. The container's
    # own result keeps every feature and no units.
    maps: list["IngestResult"] | None = None
    map_info: MapInfo | None = None
    # 'surficial' or 'bedrock' when the selected layer is named for one, and
    # the package's map of the other theme, each a result of its own with
    # its ``theme`` (see detect_schema.select()).
    theme: str | None = None
    companions: list["IngestResult"] | None = None

    @property
    def source_layer(self) -> str:
        """A companion's dataset.source_layer: unique among its page's rows."""
        return f"theme={self.theme}"


def ingest_sources(
    sources: list[tuple[object, Path]],
    workdir: Path,
    with_contacts: bool = False,
    metadata_dirs: tuple[Path, ...] = (),
    record_theme: str | None = None,
) -> IngestResult:
    """Inventory expanded roots, select layers, read features and units.

    ``sources`` is a list of ``(origin, expanded_root)``. ``metadata_dirs``
    hold the publication's stand-alone metadata files (FGDC .txt/.met/.xml
    listed next to the archives), searched for a CRS when a layer has none.
    ``record_theme`` is the one theme NGMDB tags the record with, if it has
    just one: of a package's two maps, that one is the record's own
    (:func:`detect_schema.with_theme_first`).
    Raises NoVectorSource, UnsupportedFormat or MissingCRS.
    """
    groups = []
    unsupported: UnsupportedFormat | None = None
    unopenable: DataSourceError | None = None
    roots: dict[int, Path] = {}
    for origin, root in sources:
        if _is_raster_only(root):
            continue
        try:
            gs = detect_schema.inventory(root, workdir)
        except UnsupportedFormat as e:
            unsupported = e
            continue
        except DataSourceError as e:
            # A file ref GDAL can't open must not sink the others: AZGS
            # ships CasaGrande.gpkg as an empty schema next to the real gdb
            # (#15). It is the error only if nothing else is readable.
            log.warning("cannot open %s: %s", root.name, e)
            unopenable = e
            continue
        for g in gs:
            g.origin = origin
            roots[id(g)] = root
        groups.extend(gs)

    sel = detect_schema.select(groups, with_contacts=with_contacts)
    if sel is None:
        if unsupported:
            raise unsupported
        if unopenable:
            raise unopenable
        hidden = [
            f"{g.path.name} ({', '.join(g.unreadable)})" for g in groups if g.unreadable
        ]
        if hidden:  # the map units are most likely in the layers GDAL skipped
            raise UnsupportedFormat(
                "no readable polygon map-unit layer; GDAL cannot read gdb tables stored "
                f"with Esri Smart Data Compression (SDC): {'; '.join(hidden)}"
            )
        raise NoVectorSource(
            "no polygon map-unit layer found among refs "
            "(point, line and reference layers are never selected)"
        )

    sel = detect_schema.with_theme_first(sel, record_theme)
    sel = detect_schema.with_export_unit_table(
        sel, [g for g in groups if _same_service(g.origin, sel.group.origin)]
    )
    res = _read_selection(sel, groups, roots, sources, metadata_dirs)
    if res.maps is not None or not sel.companions:
        return res
    res.theme, res.companions = sel.theme, []
    for c in sel.companions:
        # The record's own map is read: its companion must not sink it.
        try:
            other = _read_selection(c, groups, roots, sources, metadata_dirs)
        except Exception as e:
            log.warning("%s map %s not read: %s", c.theme, c.polygon_label(), e)
            continue
        if other.maps is None:
            other.theme = c.theme
            res.companions.append(other)
    return res


def _read_selection(
    sel: Selection,
    groups: list,
    roots: dict[int, Path],
    sources: list[tuple[object, Path]],
    metadata_dirs: tuple[Path, ...] = (),
) -> IngestResult:
    """Read one selection's features and units (see :func:`ingest_sources`).
    ``roots`` maps each group (by ``id``) to its expanded root."""
    root = roots[id(sel.group)]
    fam = sel.family
    log.info(
        "selected family=%s container=%s polygon=%s table=%s",
        fam.name if fam else None,
        sel.group.path.name,
        sel.polygon_label(),
        sel.unit_table.label() if sel.unit_table else None,
    )

    # Each plate of the map (#133; usually just the one) is read from its
    # own archive root; ``gdf`` is their polygons in the first one's CRS.
    plate_roots = tuple(roots[id(p.group)] for p in sel.all_plates)
    plates = [
        _read_plate(p, r, metadata_dirs, tuple(s for _, s in sources if s != r))
        for p, r in zip(sel.all_plates, plate_roots)
    ]
    gdf, crs, _ = plates[0]
    if sel.plates:
        gdf = _union([g for g, _, _ in plates], crs)
    features = gpd.GeoDataFrame(
        pd.concat([f for _, _, fs in plates for f in fs], ignore_index=True),
        geometry="geom",
        crs="EPSG:4326",
    )
    if features.empty:
        raise NoVectorSource(f"{sel.polygon_label()} has no non-empty geometries")

    per_plate = [
        _plate_units(p, g, r, tuple(groups))
        for p, r, (g, _, _) in zip(sel.all_plates, plate_roots, plates)
    ]
    if (
        fam
        and fam.map_scope
        and not sel.plates
        and len({_map_key(u.get("map_id")) for u in per_plate[0]} - {None}) > 1
    ):
        return split_maps(sel, features, per_plate[0], _crs_label(crs), root)
    units = (
        merge_plate_units(
            [{**u, "plate": k} for k, us in enumerate(per_plate) for u in us]
        )
        if sel.plates
        else per_plate[0]
    )

    unit_column = None
    if fam and fam.unit_column:
        unit_column = fam.unit_column_in(sel.polygon.fields)
    elif sel.unit_layers:
        unit_column = detect_schema.UNIT_LAYER_COLUMN
    elif mgs_codes.LABEL_COLUMN in gdf.columns:
        unit_column = mgs_codes.LABEL_COLUMN
    unit_column = dmu_unit_column(gdf, unit_column, units)

    found = find_sidecars(gdf, sel, units, unit_column, plate_roots)
    if unit_column == mgs_codes.LABEL_COLUMN:
        found.append(mgs_codes.name_units(gdf))
    if (
        unit_column is not None
        and fam
        and sel.unit_table is not None
        and not _unit_codes(units)
    ):
        # The family's DMU is empty (Maryland GS's 2013 western Maryland gdb):
        # its unit column is only a guess, so a sidecar that describes
        # another column better decides it.
        alt = find_sidecars(gdf, sel, units, None, plate_roots)
        if alt and _best_coverage(alt) > _best_coverage(found):
            col = max(alt, key=lambda s: s.coverage).unit_column
            log.info(
                "empty %s; %s describes %s better than %s; using it",
                sel.unit_table.label(),
                max(alt, key=lambda s: s.coverage).path,
                col,
                unit_column,
            )
            unit_column, found = col, [s for s in alt if s.unit_column == col]
    if unit_column is None and found:
        unit_column = found[0].unit_column  # they all describe the same column

    return IngestResult(
        features=features,
        selection=sel,
        units=units,
        source_crs=_crs_label(crs),
        unit_column=unit_column,
        origin=sel.group.origin,
        root=root,
        sidecars=found,
    )


def _blank(v) -> bool:
    return v is None or (pd.api.types.is_scalar(v) and pd.isna(v)) or not str(v).strip()


def _map_key(v) -> str | None:
    """A map id as matched across a container's tables: trimmed and
    upper-cased (Esri GUIDs, '{5830E828-...}'); None when blank."""
    return None if _blank(v) else str(v).strip().upper()


def _text(v) -> str | None:
    return None if _blank(v) else str(v).strip()


def _year(v) -> str | None:
    """'1972' from a date, timestamp or date text, like the years
    dataset.publication_date holds."""
    if _blank(v):
        return None
    if isinstance(v, (datetime, date)):
        return str(v.year)
    m = re.search(r"\b(1[6-9]\d\d|20\d\d)\b", str(v))
    return m.group(1) if m else None


def _scale(v) -> str | None:
    """'1:63,360' from a scale denominator (63360) or scale text."""
    if _blank(v):
        return None
    s = str(v).strip()
    if re.search(r"1\s*:\s*\d", s):
        return s
    try:
        n = float(s.replace(",", ""))
    except ValueError:
        return None
    return f"1:{int(n):,}" if n >= 1 else None


def _feature_map_ids(attrs, family: Family) -> list[str | None]:
    """Each feature's map id (:func:`detect_schema.map_id`), from its map
    scope column(s) in the parquet's JSON, matched case-insensitively as in
    feature_unit_codes."""
    columns: dict[tuple, tuple] = {}
    out = []
    for a in attrs:
        if isinstance(a, str):
            try:
                a = json.loads(a)
            except ValueError:
                a = None
        if not isinstance(a, dict):
            out.append(None)
            continue
        keys = tuple(a)
        cols = columns.get(keys)
        if cols is None:
            cols = columns[keys] = detect_schema.scope_columns(family, keys)
        out.append(detect_schema.map_id(family, [a[c] for c in cols]))
    return out


# 'Dragovich, J. D.; DeOme, A. J., 2006, Geologic map of the McMurray
# 7.5-minute quadrangle, ...: Washington Division of Geology and Earth
# Resources Geologic Map GM-61, 1 sheet, scale 1:24,000, with 18 p. text.'
# The title runs from the year to the last colon before the series.
_REFERENCE = re.compile(
    r"^.+?,\s*(?P<year>1[6-9]\d\d|20\d\d)[a-z]?,\s*(?P<title>.+?)\s*$", re.DOTALL
)
_REFERENCE_SCALE = re.compile(r"\bscale\s+(1\s*:\s*[\d,]*\d)")


def reference_parts(reference: str | None) -> dict:
    """'title', 'publication_date' and 'map_scale' as far as a bibliographic
    reference ('Authors, year, Title: Series, scale 1:24,000.') states them."""
    out = {}
    if not reference:
        return out
    if m := _REFERENCE_SCALE.search(reference):
        out["map_scale"] = re.sub(r"\s+", "", m.group(1))
    m = _REFERENCE.match(reference.strip())
    if m:
        out["publication_date"] = m["year"]
        title = m["title"]
        # Cut at the series: the last ': ' (a title can hold one of its own).
        head, sep, _ = title.rpartition(": ")
        out["title"] = (head if sep else title).rstrip(" .")
    return out


def read_map_table(sel: Selection) -> dict[str, MapInfo]:
    """The container's maps by map id, from the family's map table
    (``Family.map_table`` / ``map_columns``); empty if it has none."""
    fam = sel.family
    out: dict[str, MapInfo] = {}
    if sel.map_table is None:
        return out
    try:
        df = read_dmu.read_table(sel.map_table)
    except Exception as e:
        log.warning("cannot read %s: %s", sel.map_table.label(), e)
        return out
    cols = {str(c).lower(): c for c in df.columns}
    scope = detect_schema.scope_columns(fam, df.columns)
    if not scope:
        log.warning("%s has no %s column", sel.map_table.label(), fam.map_scope)
        return out

    def get(rec, canon):
        want = fam.map_columns.get(canon, "").lower()
        col = cols.get(want) or next(
            (c for low, c in cols.items() if want and fnmatchcase(low, want)), None
        )
        return rec.get(col) if col is not None else None

    for rec in df.to_dict(orient="records"):
        key = detect_schema.map_id(fam, [rec.get(c) for c in scope])
        if key is None or key in out:
            continue
        ref = reference_parts(_text(get(rec, "reference")))
        out[key] = MapInfo(
            scope=fam.map_scope,
            map_id=key,
            title=_text(get(rec, "title")) or ref.get("title"),
            label=_text(get(rec, "label")),
            publication_date=_year(get(rec, "publication_date"))
            or ref.get("publication_date"),
            map_scale=_scale(get(rec, "map_scale")) or ref.get("map_scale"),
            citation=_text(get(rec, "citation")),
        )
    return out


def split_maps(
    sel: Selection,
    features: gpd.GeoDataFrame,
    units: list[dict],
    source_crs: str,
    root: Path,
) -> IngestResult:
    """The result for a multi-map container (#157): in ``maps``, one result
    per map with the features whose ``map_scope`` value is that map's and
    the unit table rows of that map only, so each code joins to its own
    map's unit. Sidecars are not searched: they are not keyed by map.

    Features that name no map are not ingested; the note counts them. If no
    feature names one (the polygon layer lacks the column), the container
    can't be split: it is ingested without units, and '' (reviewed, none)
    keeps tag_unit_columns.py and later re-ingests from joining codes
    across maps.
    """
    fam = sel.family
    scope = fam.map_scope
    base = dict(
        selection=sel,
        source_crs=source_crs,
        origin=sel.group.origin,
        root=root,
        sidecars=[],
    )
    ids = pd.Series(
        _feature_map_ids(features["attrs"], fam), index=features.index, dtype=object
    )
    if ids.isna().all():
        n = len({_map_key(u.get("map_id")) for u in units} - {None})
        note = (
            f"compilation of {n} maps ({sel.unit_table.label()}.{scope}), but "
            f"{sel.polygon.label()} names no {scope}: unit codes repeat across maps, "
            "not joined (#157)"
        )
        log.warning("%s", note)
        return IngestResult(
            features=features, units=[], unit_column="", note=note, **base
        )

    info = read_map_table(sel)
    by_map: dict[str | None, list[dict]] = {}
    for u in units:
        by_map.setdefault(_map_key(u.get("map_id")), []).append(u)
    unit_column = fam.unit_column_in(sel.polygon.fields)
    maps = []
    for key in sorted(set(ids.dropna())):
        part = features[(ids == key).to_numpy()].reset_index(drop=True)
        maps.append(
            IngestResult(
                features=part,
                units=by_map.get(key, []),
                unit_column=unit_column,
                map_info=info.get(key) or MapInfo(scope=scope, map_id=key),
                **base,
            )
        )
    unnamed = int(ids.isna().sum())
    note = f"split into {len(maps)} maps by {sel.polygon.label()}.{scope} (#157)"
    if unnamed:
        note += f"; {unnamed} features with no {scope} not ingested"
    log.info("%s", note)
    return IngestResult(
        features=features, units=[], unit_column="", note=note, maps=maps, **base
    )


# A fresh interpreter per child: forking a worker that holds a DB connection
# and boto3 client is not safe. Importing this module takes under a second.
_MP = multiprocessing.get_context("spawn")


def _call_and_pickle(out_path: str, fn, args: tuple) -> None:
    """Child side of :func:`run_with_timeout`: pickle fn's result or exception."""
    try:
        outcome = ("ok", fn(*args))
    except Exception as e:
        outcome = ("error", e)
    try:
        data = pickle.dumps(outcome)
    except Exception as e:
        err = outcome[1] if outcome[0] == "error" else e
        data = pickle.dumps(("error", RuntimeError(f"{type(err).__name__}: {err}")))
    Path(out_path).write_bytes(data)


def run_with_timeout(fn, args: tuple, timeout: float, workdir: Path):
    """``fn(*args)`` in a child process that is killed after ``timeout`` seconds.

    A read stuck inside GDAL can't be interrupted from Python, so the budget
    needs a process boundary. ``fn`` and ``args`` must pickle. The result
    comes back through a file in ``workdir``, and exceptions are re-raised
    here. Raises IngestTimeout when the budget runs out.
    """
    out = Path(workdir) / f"result_{uuid.uuid4().hex}.pkl"
    proc = _MP.Process(target=_call_and_pickle, args=(str(out), fn, args), daemon=True)
    proc.start()
    proc.join(timeout)
    if proc.is_alive():
        proc.kill()
        proc.join()
        out.unlink(missing_ok=True)
        raise IngestTimeout(f"timeout: no result after {timeout:g} s")
    if not out.exists():
        raise RuntimeError(
            f"ingest subprocess exited with code {proc.exitcode} and no result"
        )
    status, value = pickle.loads(out.read_bytes())
    out.unlink()
    if status == "error":
        raise value
    return value


def _origin_name(origin) -> str:
    key = origin.get("storage_key") if hasattr(origin, "get") else origin
    return PurePosixPath(str(key)).name


def ingest_sources_budgeted(
    sources: list[tuple[object, Path]],
    workdir: Path,
    with_contacts: bool = False,
    timeout: float | None = DEFAULT_TIMEOUT_S,
    metadata_dirs: tuple[Path, ...] = (),
    record_theme: str | None = None,
) -> IngestResult:
    """:func:`ingest_sources` in a child process, given ``timeout`` seconds.

    No budget (in-process) when ``timeout`` is falsy. Origins stay in this
    process: the child sees each one's index and URL (:class:`_ChildOrigin`).
    """
    if not timeout:
        return ingest_sources(
            sources,
            workdir,
            with_contacts=with_contacts,
            metadata_dirs=metadata_dirs,
            record_theme=record_theme,
        )
    origins = [o for o, _ in sources]
    indexed = [
        (_ChildOrigin(i, _origin_url(o)), root) for i, (o, root) in enumerate(sources)
    ]
    try:
        res = run_with_timeout(
            ingest_sources,
            (indexed, workdir, with_contacts, metadata_dirs, record_theme),
            timeout,
            workdir,
        )
    except IngestTimeout as e:
        raise IngestTimeout(
            f"{e} reading {', '.join(map(_origin_name, origins))}"
        ) from None

    def restore(o):  # a group can be shared: the map's and its companion's
        return origins[o.index] if isinstance(o, _ChildOrigin) else o

    # A split container's maps (#157) share its selection; a companion has
    # one of its own.
    for r in (res, *(res.maps or ()), *(res.companions or ())):
        r.origin = restore(r.origin)
        for plate in r.selection.all_plates:
            plate.group.origin = restore(plate.group.origin)
    return res


def _unit_codes(units: list[dict]) -> set[str]:
    return {u["unit_code_norm"] for u in units if u.get("unit_code_norm")}


def _best_coverage(found: list) -> float:
    return max((s.coverage for s in found), default=0.0)


def dmu_unit_column(gdf, unit_column: str | None, units: list[dict]) -> str | None:
    """The polygon column the family's unit table actually describes.

    The family names the column (GeMS ``MapUnit``), but some publishers
    put something else there. Maryland GS's 2013-2014 gdbs, built on ESRI's
    Geologic Mapping Template, hold the unit *name* in ``MapUnitPolys.MapUnit``
    and the code in ``MapUnitAbbrev``, while ``DescriptionOfMapUnits.MapUnit``
    holds the code. When the family's column matches under MIN_COVERAGE of
    the DMU codes and another column of the polygon layer matches more (at
    least MIN_COVERAGE), that column is the unit column. Without DMU codes
    the family's column stands.
    """
    dmu = _unit_codes(units)
    if not dmu or gdf is None:
        return unit_column
    attrs = pd.DataFrame(gdf.drop(columns=gdf.geometry.name))
    sets = sidecars.feature_code_sets(attrs)
    if unit_column:
        sets.update(sidecars.feature_code_sets(attrs, unit_column))
    score = {c: sidecars._coverage(dmu, codes) for c, codes in sets.items()}
    own = score.get(unit_column, 0.0)
    if own >= sidecars.MIN_COVERAGE or not score:
        return unit_column
    best = max(score, key=score.get)
    if (
        best != unit_column
        and score[best] >= sidecars.MIN_COVERAGE
        and score[best] > own
    ):
        log.info(
            "unit table describes %s (%.0f%% of its codes), not %s (%.0f%%); using %s",
            best,
            100 * score[best],
            unit_column,
            100 * own,
            best,
        )
        return best
    return unit_column


def find_sidecars(
    gdf,
    sel: Selection,
    units: list[dict],
    unit_column: str | None,
    roots: tuple[Path, ...],
) -> list:
    """Sidecar descriptions for the sources the family didn't already fill.

    A GeMS DMU or family lookup table wins over a sidecar of the same
    source (unique per dataset/code/source), so that source isn't searched.
    Units read off the polygons are 'attribute' rows, whatever the family's
    table source: UGS's lookup table is still searched for then.
    When nothing filled the units, the other non-spatial tables of the
    polygon layer's own container (a gdb's ``AccidentMcHenryDMU``) are
    candidates too.

    ``roots`` holds each plate's archive root, in ``sel.all_plates`` order.
    With several plates (#133), each root is searched once, later ones for
    the unit column the first sidecar found describes. One description
    source's sidecars from several roots become one, their units merged
    as the plates' DMUs are (:func:`merge_plate_units`) and tagged with
    their ``plate``.
    """
    fam = sel.family
    taken = set()
    if fam and units:
        taken.add(fam.description_source if sel.unit_table is not None else "attribute")
    wanted = tuple(s for s in ("lookup_table", "fgdc_metadata") if s not in taken)
    if not wanted:
        return []
    found: list = []
    for k, root in enumerate(roots):
        if root in roots[:k] or not root.is_dir():
            continue
        on_root = [p for p, r in zip(sel.all_plates, roots) if r == root]
        exclude = [p.unit_table.path for p in on_root if p.unit_table is not None]
        for layer in [
            x for p in on_root for x in (p.polygon, *(u for _, u in p.unit_layers))
        ]:
            if layer.path.is_file():
                exclude += [layer.path.with_suffix(ext) for ext in (".dbf", ".DBF")]
        tables = ()
        if not units:  # loose tables are files, scanned anyway
            tables = tuple(
                layer
                for p in on_root
                if p.group.kind != "loose"
                for layer in p.group.layers
                if layer.is_table and layer is not p.unit_table
            )
        try:
            res = sidecars.find_sidecar_units(
                root,
                gdf,
                unit_column=unit_column,
                exclude=tuple(exclude),
                sources=wanted,
                tables=tables,
            )
        except Exception as e:  # never fail an ingest over an optional sidecar
            log.warning("sidecar search failed in %s: %s", root, e)
            continue
        if not sel.plates:
            return res
        unit_column = unit_column or (res[0].unit_column if res else None)
        found += [
            dataclasses.replace(sc, units=[{**u, "plate": k} for u in sc.units])
            for sc in res
        ]
    by_source: dict[str, list] = {}
    for sc in found:
        by_source.setdefault(sc.description_source, []).append(sc)
    return [
        scs[0]
        if len(scs) == 1
        else dataclasses.replace(
            scs[0],
            path=" + ".join(sc.path for sc in scs),
            coverage=max(sc.coverage for sc in scs),
            units=merge_plate_units([u for sc in scs for u in sc.units]),
        )
        for scs in by_source.values()
    ]


# ---------------------------------------------------------------------------
# Queue worker
# ---------------------------------------------------------------------------


def _upload_features(s3, bucket, dataset_id, res: IngestResult, workdir: Path) -> str:
    """Write the result's features as the dataset's GeoParquet, put it in S3
    and return its key."""
    local = workdir / f"part_{dataset_id}.parquet"
    # Hilbert-sorted with a bbox covering column, so the API's bbox
    # queries skip most row groups (#101).
    feature_parquet.write_feature_parquet(res.features, local)
    key = f"features/dataset_id={dataset_id}/part.parquet"
    with open(local, "rb") as f:
        put = s3.put_object(Bucket=bucket, Key=key, Body=f)
    # The ETag of exactly these bytes, so the next tile build or coverage
    # refresh reads them from the cache instead of downloading them back.
    s3_cache.put_file(bucket, key, local, etag=put.get("ETag"))
    log.info(
        "uploaded s3://%s/%s (%d features, %d units)",
        bucket,
        key,
        len(res.features),
        len(res.units),
    )
    return key


def _feature_fields(res: IngestResult, s3_key: str) -> dict:
    """The dataset columns an ingest sets from its features."""
    minx, miny, maxx, maxy = res.features.total_bounds
    return dict(
        bbox_minx=float(minx),
        bbox_miny=float(miny),
        bbox_maxx=float(maxx),
        bbox_maxy=float(maxy),
        feature_count=int(len(res.features)),
        source_crs=res.source_crs,
        s3_feature_key=s3_key,
        ingested_at=datetime.now(timezone.utc),
    )


def publication_key(url: str | None) -> str | None:
    """What two links to one publication have in common: the DGGS
    publication id for any of the URL shapes NGMDB links DGGS pages by,
    else the URL without its scheme, 'www.' and trailing slash."""
    if pid := publication_id(url):
        return f"dggs:{pid}"
    parts = urlsplit((url or "").strip())
    host = parts.netloc.lower().removeprefix("www.")
    if not host:
        return None
    return host + parts.path.rstrip("/") + (f"?{parts.query}" if parts.query else "")


# Every page an NGMDB record's seed page links to (its own rows only, not
# another split container's maps), with the record's fact page.
RECORD_LINKS_SQL = """
SELECT d.id::text AS dataset_id, d.source_url, p.url
  FROM dataset d
  JOIN link l ON l.source_page_id = d.source_page_id
  JOIN page p ON p.id = l.destination_page_id
 WHERE d.source_layer IS NULL AND d.id <> :id
"""


def own_records(conn, dataset_id, maps: list[IngestResult]) -> dict[str, dict]:
    """The maps of a split container (by map id) that are NGMDB records of
    their own: another record's seed page links the map's own publication
    (``MapInfo.citation``). Each maps to those records' datasets, as
    {dataset id: 'NGMDB 12345'}."""
    want: dict[str, list[str]] = {}
    for m in maps:
        if key := publication_key(m.map_info.citation):
            want.setdefault(key, []).append(m.map_info.map_id)
    out: dict[str, dict] = {}
    if not want:
        return out
    for r in conn.execute(text(RECORD_LINKS_SQL), {"id": dataset_id}).mappings():
        for map_id in want.get(publication_key(r["url"]), ()):
            n = re.search(r"proddesc_(\d+)", r["source_url"] or "")
            out.setdefault(map_id, {}).setdefault(
                r["dataset_id"],
                f"NGMDB {n.group(1)}" if n else f"dataset {r['dataset_id']}",
            )
    return out


def _lend_units(conn, container_id, m: IngestResult, owners: dict) -> dict[str, int]:
    """Lend map ``m`` of a split container's DMU rows to the datasets of the
    NGMDB records it was left to (``owners``, from :func:`own_records`).

    The map is that record's own publication, so its DMU rows in the
    container describe the record's polygons (#17: neither of MP 29's own
    GeMS packages has a DMU, and DDS 24 describes all its codes). A dataset
    is lent only the rows for feature codes it has no description of, and
    never a row where it has one of the same source. Each lent row keeps
    the container's file and table as its source, with ``lent_by`` (the
    container's dataset id) and ``map`` in its source_locator.

    Returns the number of rows lent per dataset id, for those lent any.
    """
    fam = m.selection.family
    kind = detect_schema.unit_kind(m.selection.polygon_layer_names)
    lent: dict[str, int] = {}
    for owner in owners:
        needs = conn.execute(
            text("""
            SELECT unit_code_norm
              FROM feature_unit_match
             WHERE dataset_id = :id AND NOT has_description
        """),
            {"id": owner},
        ).scalars()
        needs = {c for c in needs if c}
        folds = {c.lower() for c in needs}
        seen = set()
        for u in m.units:
            code = u["unit_code_norm"]
            if code is None or code in seen or not (u.get("description") or "").strip():
                continue
            if (
                code not in needs
                and (u.get("unit_code_fold") or code.lower()) not in folds
            ):
                continue
            seen.add(code)
            done = _insert_map_unit(
                conn,
                owner,
                u,
                _unit_source(u, fam),
                m.origin["id"],
                fam.name,
                unit_kind=kind,
                locator={
                    **u["source_locator"],
                    "lent_by": str(container_id),
                    "map": m.map_info.source_layer,
                },
                tail="ON CONFLICT (dataset_id, unit_code_norm, description_source) "
                "DO NOTHING",
            )
            lent[owner] = lent.get(owner, 0) + done.rowcount
        if not lent.get(owner):
            lent.pop(owner, None)
    return lent


def map_dataset_id(dataset_id, info: MapInfo) -> str:
    """The id of a map's dataset row: derived from the container's id and the
    map's id, so a re-ingest (or a retry after a failed upload) rewrites the
    same row and the same parquet key."""
    return str(uuid.uuid5(uuid.UUID(str(dataset_id)), info.source_layer))


# A map's dataset row (#157): the container's page, record URL, authors,
# publisher and series; the map's own title, year and scale where the map
# table has them. unit_column is left to _write_unit_rows (it keeps one set
# by hand), created_at to the first ingest.
UPSERT_MAP_SQL = """
INSERT INTO dataset (
    id, source_page_id, source_url, source_layer, title, authors, publisher, series,
    publication_date, map_scale, classification, status,
    bbox_minx, bbox_miny, bbox_maxx, bbox_maxy, feature_count, source_crs,
    schema_family, s3_feature_key, last_error, attempts, ingested_at
) VALUES (
    :id, :source_page_id, :source_url, :source_layer, :title, :authors, :publisher, :series,
    :publication_date, :map_scale, :classification, 'ingested',
    :bbox_minx, :bbox_miny, :bbox_maxx, :bbox_maxy, :feature_count, :source_crs,
    :schema_family, :s3_feature_key, NULL, 0, :ingested_at
)
ON CONFLICT (id) DO UPDATE SET
    source_layer = EXCLUDED.source_layer, title = EXCLUDED.title,
    authors = EXCLUDED.authors, publisher = EXCLUDED.publisher, series = EXCLUDED.series,
    publication_date = EXCLUDED.publication_date, map_scale = EXCLUDED.map_scale,
    classification = EXCLUDED.classification, status = EXCLUDED.status,
    bbox_minx = EXCLUDED.bbox_minx, bbox_miny = EXCLUDED.bbox_miny,
    bbox_maxx = EXCLUDED.bbox_maxx, bbox_maxy = EXCLUDED.bbox_maxy,
    feature_count = EXCLUDED.feature_count, source_crs = EXCLUDED.source_crs,
    schema_family = EXCLUDED.schema_family, s3_feature_key = EXCLUDED.s3_feature_key,
    last_error = NULL, attempts = 0, ingested_at = EXCLUDED.ingested_at, updated_at = NOW()
"""


RECORD_THEMES_SQL = """
SELECT i.themes
  FROM dataset d
  JOIN ngmdb_item i
    ON d.source_url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
 WHERE d.id = :id
"""


def record_theme(conn, dataset_id) -> str | None:
    """The one map theme NGMDB tags the dataset's record with ('surficial'
    or 'bedrock'; its structure, engineering and other tags don't count);
    None for a record tagged with both, with neither known, or that is not
    an NGMDB entry."""
    themes = conn.execute(text(RECORD_THEMES_SQL), {"id": dataset_id}).scalar()
    maps = [t for t in themes or () if t in detect_schema.THEMES]
    return maps[0] if len(maps) == 1 else None


def companion_dataset_id(dataset_id, res: IngestResult) -> str:
    """The id of a companion's dataset row, derived like a map's
    (:func:`map_dataset_id`) so a re-ingest rewrites the same row."""
    return str(uuid.uuid5(uuid.UUID(str(dataset_id)), res.source_layer))


def _write_companions(conn, dataset_id, companions: list) -> None:
    """Write the dataset rows of a record's companion maps: each
    ``(id, result, parquet key)`` gets the record's page, URL, authors,
    publisher, series, date and scale, its title with the theme added, the
    theme as its classification, and its own map_unit and
    feature_unit_codes rows."""
    if not companions:
        return
    parent = (
        conn.execute(
            text("""
        SELECT source_page_id, source_url, title, authors, publisher, series,
               publication_date, map_scale
          FROM dataset WHERE id = :id
    """),
            {"id": dataset_id},
        )
        .mappings()
        .one()
    )
    for cid, c, key in companions:
        fam = c.selection.family
        conn.execute(
            text(UPSERT_MAP_SQL),
            {
                "id": cid,
                "source_page_id": parent["source_page_id"],
                "source_url": parent["source_url"],
                "source_layer": c.source_layer,
                "title": f"{parent['title']} ({c.theme} geology)"[:1024],
                "authors": parent["authors"],
                "publisher": parent["publisher"],
                "series": parent["series"],
                "publication_date": parent["publication_date"],
                "map_scale": parent["map_scale"],
                "classification": c.theme,
                "schema_family": fam.name if fam else None,
                **_feature_fields(c, key),
            },
        )
        _write_unit_rows(conn, cid, c)
        log.info(
            "dataset=%s is the %s map of dataset=%s (%s)",
            cid,
            c.theme,
            dataset_id,
            c.selection.polygon_label(),
        )


def _write_split(
    engine, s3, bucket, dataset_id, res: IngestResult, workdir: Path
) -> None:
    """Write a split container (#157): a dataset row per map, with its
    parquet, map_unit rows and feature_unit_codes, then the container row
    as status 'split' with no features of its own.

    Maps that are NGMDB records of their own (:func:`own_records`) are left
    to them, so no map is ingested twice; their datasets are lent the map's
    DMU rows for the codes they don't describe (:func:`_lend_units`), and
    need harmonize_units.py afterwards. The rows of maps an earlier run
    wrote and this one doesn't are deleted. Rows are upserted, so a
    re-ingest keeps each map's dataset id and its rows from other tools
    (pdf_text, manual, ...), as for any re-ingested dataset.
    """
    with engine.connect() as conn:
        parent = (
            conn.execute(
                text("""
            SELECT source_page_id, source_url, title, authors, publisher, series,
                   publication_date, map_scale
              FROM dataset WHERE id = :id
        """),
                {"id": dataset_id},
            )
            .mappings()
            .one()
        )
        owned = own_records(conn, dataset_id, res.maps)
    note = res.note
    if owned:
        note += f"; {len(owned)} of them left to their own NGMDB records: " + ", ".join(
            f"{m.map_info.name()} ({', '.join(owned[m.map_info.map_id].values())})"
            for m in res.maps
            if m.map_info.map_id in owned
        )

    fam = res.selection.family
    written = []
    for m in res.maps:
        if m.map_info.map_id in owned:
            continue
        mid = map_dataset_id(dataset_id, m.map_info)
        written.append((mid, m, _upload_features(s3, bucket, mid, m, workdir)))

    with engine.begin() as conn:
        for mid, m, key in written:
            info = m.map_info
            title = (
                info.title or info.label or f"{parent['title']}: {info.source_layer}"
            )
            conn.execute(
                text(UPSERT_MAP_SQL),
                {
                    "id": mid,
                    "source_page_id": parent["source_page_id"],
                    "source_url": parent["source_url"],
                    "source_layer": info.source_layer,
                    "title": title[:1024],
                    "authors": parent["authors"],
                    "publisher": parent["publisher"],
                    "series": parent["series"],
                    "publication_date": info.publication_date
                    or parent["publication_date"],
                    "map_scale": info.map_scale or parent["map_scale"],
                    "classification": classify(title, parent["series"]),
                    "schema_family": fam.name,
                    **_feature_fields(m, key),
                },
            )
            _write_unit_rows(conn, mid, m)
        # Rows an earlier run lent, also to records that no longer own a map.
        conn.execute(
            text("DELETE FROM map_unit WHERE source_locator->>'lent_by' = :id"),
            {"id": str(dataset_id)},
        )
        lent = []
        for m in res.maps:
            owners = owned.get(m.map_info.map_id)
            if not owners:
                continue
            for owner, n in _lend_units(conn, dataset_id, m, owners).items():
                lent.append(f"{m.map_info.name()} ({owners[owner]}): {n}")
        if lent:
            note += "; DMU rows lent to records with undescribed codes: " + ", ".join(
                lent
            )
        _clear_ingest(conn, dataset_id, keep_maps=[mid for mid, _, _ in written])
        _mark(
            conn,
            dataset_id,
            status="split",
            schema_family=fam.name,
            source_crs=res.source_crs,
            ingested_at=datetime.now(timezone.utc),
            last_error=note,
        )
    log.info("dataset=%s %s", dataset_id, note)


def process_one(
    engine,
    s3,
    bucket,
    with_contacts: bool = False,
    shard: tuple[int, int] | None = None,
    timeout: float | None = DEFAULT_TIMEOUT_S,
    publisher: str | None = None,
    dataset_ids: list[str] | None = None,
    ngmdb_ids: list[int] | None = None,
    reingest: bool = False,
) -> bool:
    # The claim commits straight away and leaves status='pending', so SKIP
    # LOCKED does not keep two workers off the same row while it is being
    # processed. Parallel workers must each take a disjoint --shard instead.
    #
    # reingest: claim ``dataset_ids`` from whatever status they are in, so the
    # rows never sit in 'pending' where other sessions' unscoped workers would
    # take them with their own code. The claim restarts attempts and drops a
    # unit_column chosen for the old layer ('' = reviewed, none, is kept).
    #
    # The row of one map of a split container (source_layer set, #157) or of
    # a companion map is never claimed: re-ingesting the record rewrites it.
    if reingest and not dataset_ids:
        raise ValueError("reingest needs dataset_ids")
    status_sql = (
        "status IN ('pending', 'ingested', 'failed', 'skipped', 'split')"
        if reingest
        else "status = 'pending'"
    )
    shard_sql, params = "", {}
    if shard is not None:
        shard_sql = "AND mod(abs(hashtext(id::text)::bigint), :shard_n) = :shard_k"
        params = {"shard_k": shard[0], "shard_n": shard[1]}
    if publisher is not None:
        shard_sql += " AND publisher ILIKE :publisher"
        params["publisher"] = publisher
    if dataset_ids:
        shard_sql += " AND id = ANY(CAST(:ids AS uuid[]))"
        params["ids"] = list(dataset_ids)
    if ngmdb_ids:
        shard_sql += " AND source_url = ANY(:seed_urls)"
        params["seed_urls"] = [NGMDB_FACTPAGE_URL.format(ngmdb_id=i) for i in ngmdb_ids]
    with engine.begin() as conn:
        row = conn.execute(
            text(f"""
            SELECT id, source_page_id, attempts, status
              FROM dataset
             WHERE {status_sql}
               AND source_layer IS NULL
               {shard_sql}
             ORDER BY created_at
             FOR UPDATE SKIP LOCKED
             LIMIT 1
        """),
            params,
        ).fetchone()
        if not row:
            return False
        dataset_id, page_id, attempts, status = row
        if reingest and status != "pending":
            attempts = 0
            conn.execute(
                text("""
                UPDATE dataset
                   SET attempts = 0,
                       unit_column = CASE WHEN unit_column = '' THEN '' END
                 WHERE id = :id
            """),
                {"id": dataset_id},
            )
        conn.execute(
            text("""
            UPDATE dataset
               SET attempts = attempts + 1,
                   updated_at = NOW()
             WHERE id = :id
        """),
            {"id": dataset_id},
        )
        attempts += 1
        refs = _find_filereferences(conn, dataset_id)

    meta_refs = [r for r in refs if _is_metadata_file(r)]
    refs = [r for r in refs if not _is_document(r)]
    if not refs:
        with engine.begin() as conn:
            _mark_skipped(
                conn, dataset_id, "no downloaded non-document filereference for dataset"
            )
        log.info("skipped %s: no files", dataset_id)
        return True

    workdir = Path(tempfile.mkdtemp(prefix="ingest_"))
    try:
        sources = []
        for i, ref in enumerate(refs):
            try:
                local = _download_from_s3(
                    s3, bucket, ref["storage_key"], workdir / f"dl_{i}"
                )
                sources.append((ref, expand_archive(local, workdir / f"ref_{i}")))
            except Exception as e:
                log.warning("ref %s unreadable: %s", ref["id"], e)

        try:
            with engine.begin() as conn:
                for ref, root in sources:
                    _write_archive_members(
                        conn, ref["id"], sidecars.build_manifest(root)
                    )
        except Exception as e:  # the manifest is analytics, not ingest
            log.warning(
                "archive manifest not written for dataset=%s: %s", dataset_id, e
            )

        metadata_dirs = _download_metadata(s3, bucket, meta_refs, workdir / "metadata")
        with engine.begin() as conn:
            theme = record_theme(conn, dataset_id)
        try:
            res = ingest_sources_budgeted(
                sources,
                workdir,
                with_contacts=with_contacts,
                timeout=timeout,
                metadata_dirs=metadata_dirs,
                record_theme=theme,
            )
        except NoVectorSource as e:
            with engine.begin() as conn:
                _mark_skipped(conn, dataset_id, str(e))
            log.info("skipped %s: %s", dataset_id, e)
            return True

        if res.maps is not None:
            _write_split(engine, s3, bucket, dataset_id, res, workdir)
            return True

        s3_key = _upload_features(s3, bucket, dataset_id, res, workdir)
        companions = []
        for c in res.companions or ():
            cid = companion_dataset_id(dataset_id, c)
            companions.append((cid, c, _upload_features(s3, bucket, cid, c, workdir)))
        fam = res.selection.family
        with engine.begin() as conn:
            _mark(
                conn,
                dataset_id,
                status="ingested",
                **_feature_fields(res, s3_key),
                schema_family=fam.name if fam else None,
                last_error=res.note,
                # Beside its companion the map goes by its layer's theme,
                # not by what its title suggests.
                **({"classification": res.theme} if companions else {}),
            )
            _write_unit_rows(conn, dataset_id, res)
            _write_companions(conn, dataset_id, companions)
            # Rows of an earlier run: the maps it was split into (#157), or
            # a companion this run did not find.
            _drop_maps(conn, dataset_id, keep=[cid for cid, _, _ in companions])
        return True

    except s3_cache.EgressCapExceeded:
        # Not a failure of the dataset: give back the attempt its claim took,
        # and stop the run (it is a BaseException, so the handlers below
        # never see it).
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE dataset SET attempts = GREATEST(attempts - 1, 0) "
                    "WHERE id = :id"
                ),
                {"id": dataset_id},
            )
        raise
    except (MissingCRS, UnsupportedFormat, IngestTimeout) as e:
        # Deterministic: retrying won't help.
        log.warning("failed dataset=%s: %s", dataset_id, e)
        with engine.begin() as conn:
            _mark_failed(conn, dataset_id, e, attempts, final=True)
        return True
    except Exception as e:
        log.warning("failed dataset=%s: %s", dataset_id, e)
        with engine.begin() as conn:
            _mark_failed(conn, dataset_id, e, attempts)
        return True
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def ingest_local(
    paths: list[Path],
    with_contacts: bool = False,
    timeout: float | None = None,
    record_theme: str | None = None,
) -> IngestResult:
    """Dry run on local archives/files: no DB, no S3. ``record_theme`` stands
    for the record's NGMDB theme, which a run on the queue reads itself."""
    workdir = Path(tempfile.mkdtemp(prefix="ingest_local_"))
    try:
        meta = [
            Path(p)
            for p in paths
            if Path(p).is_file() and Path(p).suffix.lower() in METADATA_SUFFIXES
        ]
        metadata_dirs = ()
        if meta:
            (workdir / "metadata").mkdir()
            for i, m in enumerate(meta):
                shutil.copy(m, workdir / "metadata" / f"{i}_{m.name}")
            metadata_dirs = (workdir / "metadata",)
        sources = [
            (str(p), expand_archive(Path(p), workdir / f"ref_{i}"))
            for i, p in enumerate(paths)
            if Path(p) not in meta
        ]
        return ingest_sources_budgeted(
            sources,
            workdir,
            with_contacts=with_contacts,
            timeout=timeout,
            metadata_dirs=metadata_dirs,
            record_theme=record_theme,
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _print_local(res: IngestResult) -> None:
    sel = res.selection
    units = local_units(res)
    layers = res.features["source_layer"].value_counts().to_dict()
    maps = [local_map(m) for m in res.maps] if res.maps is not None else None
    print(
        json.dumps(
            {
                "origin": res.origin,
                "schema_family": sel.family.name if sel.family else None,
                "container": f"{sel.group.kind}:{sel.group.path.name}",
                "polygon_layer": sel.polygon_label(),
                # Every plate of the map (#133), the first one included.
                "plates": [
                    {
                        "container": f"{p.group.kind}:{p.group.path.name}",
                        "origin": p.group.origin,
                        "polygon_layer": p.polygon.label(),
                        "features": p.polygon.feature_count,
                    }
                    for p in sel.all_plates
                ]
                if sel.plates
                else None,
                "unit_table": sel.unit_table.label() if sel.unit_table else None,
                "unit_column": res.unit_column,
                "source_crs": res.source_crs,
                "features_by_layer": layers,
                "bbox": [round(float(v), 6) for v in res.features.total_bounds],
                # Family DMU / lookup rows plus sidecar rows, as process_one writes them.
                "map_unit_rows": len(units),
                "map_unit_headings": sum(
                    1 for u in units if u["unit_code_norm"] is None
                ),
                "sidecars": [
                    {
                        "description_source": sc.description_source,
                        "path": sc.path,
                        "kind": sc.kind,
                        "unit_column": sc.unit_column,
                        "coverage": round(sc.coverage, 3),
                        "units": len(sc.units),
                        "longest_description": max(
                            (len(u["description"] or "") for u in sc.units), default=0
                        ),
                    }
                    for sc in res.sidecars or []
                ],
                "coverage": local_coverage(res),
                "note": res.note,
                # The layer's theme and the package's map of the other one,
                # which process_one writes as a dataset of its own.
                "theme": res.theme,
                "companions": [local_companion(c) for c in res.companions or []],
                # A split container (#157): each map as process_one would write it,
                # but for the maps that are NGMDB records of their own (that check
                # needs the database).
                **(
                    {
                        "maps_described_90": sum(
                            1 for m in maps if (m["description_rate"] or 0) >= 0.9
                        ),
                        "maps": maps,
                    }
                    if maps is not None
                    else {}
                ),
            },
            indent=2,
        )
    )


def local_companion(c: IngestResult) -> dict:
    """A companion map, for the --local report."""
    sel = c.selection
    return {
        "source_layer": c.source_layer,
        "schema_family": sel.family.name if sel.family else None,
        "container": f"{sel.group.kind}:{sel.group.path.name}",
        "polygon_layer": sel.polygon_label(),
        "unit_column": c.unit_column,
        "features": len(c.features),
        "bbox": [round(float(v), 6) for v in c.features.total_bounds],
        "map_unit_rows": len(local_units(c)),
        "coverage": local_coverage(c),
    }


def local_map(m: IngestResult) -> dict:
    """One map of a split container, for the --local report."""
    cov = local_coverage(m) or {}
    return {
        **dataclasses.asdict(m.map_info),
        "features": len(m.features),
        "map_unit_rows": len(m.units),
        **{
            k: cov.get(k)
            for k in (
                "codes_in_features",
                "codes_with_description",
                "description_rate",
                "unmatched_codes",
            )
        },
    }


# map_unit_source_rank() (migration 011) for the sources an ingest writes.
_SOURCE_RANK = {"gems_dmu": 0, "lookup_table": 1, "attribute": 2, "fgdc_metadata": 3}


def local_units(res: IngestResult) -> list[dict]:
    """Every map_unit row process_one would write: the family's units and the
    sidecars', in map_unit_best's order (described rows first, then the best
    description source) so a first-wins match picks the same row."""
    fam = res.selection.family
    rows = [(u, None) for u in res.units] if fam else []
    rows += [(u, sc.description_source) for sc in res.sidecars or [] for u in sc.units]

    def rank(row):
        return (
            not row[0].get("description"),  # octet_length(description) = 0
            _SOURCE_RANK.get(_unit_source(row[0], fam, row[1]), len(_SOURCE_RANK)),
        )

    return [u for u, _ in sorted(rows, key=rank)]  # stable: source order kept


def local_coverage(res: IngestResult) -> dict | None:
    """unit_join_coverage for a --local dry run, computed in Python."""
    if not res.unit_column:
        return None
    from units import unit_coverage

    polys = res.features[
        res.features["source_layer"].isin(res.selection.polygon_layer_names)
    ]
    return unit_coverage.compute_coverage(
        feature_unit_codes(polys["attrs"], res.unit_column), local_units(res)
    )


def _parse_shard(value: str) -> tuple[int, int]:
    try:
        k, n = (int(p) for p in value.split("/"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected K/N, got {value!r}")
    if not (n >= 1 and 0 <= k < n):
        raise argparse.ArgumentTypeError(f"need 0 <= K < N, got {value!r}")
    return k, n


def _warn_if_map(engine, dataset_id) -> None:
    """Say so when ``dataset_id`` is one map of a split container (#157) or
    a record's companion map, which are never claimed on their own."""
    with engine.connect() as conn:
        container = conn.execute(
            text("""
            SELECT c.id::text FROM dataset m
              JOIN dataset c ON c.source_page_id = m.source_page_id AND c.source_layer IS NULL
             WHERE m.id = CAST(:id AS uuid) AND m.source_layer IS NOT NULL
        """),
            {"id": dataset_id},
        ).scalar()
    if container:
        log.warning(
            "dataset %s is a map the ingest of dataset %s wrote (#157, or its "
            "companion map); re-ingest %s instead",
            dataset_id,
            container,
            container,
        )


def _reingest(engine, s3, bucket, args) -> int:
    """Re-ingest each --dataset-id once, claimed from its current status.

    A transient failure puts the row back to 'pending'; it is retried here
    (up to MAX_ATTEMPTS) rather than left for some other worker.
    """
    processed = 0
    for did in args.dataset_id:
        for _ in range(MAX_ATTEMPTS):
            if not process_one(
                engine,
                s3,
                bucket,
                with_contacts=args.with_contacts,
                shard=args.shard,
                timeout=args.timeout,
                dataset_ids=[did],
                reingest=True,
            ):
                _warn_if_map(engine, did)
                break  # another shard's, a map of a split container, or not a dataset
            processed += 1
            with engine.connect() as conn:
                status = conn.execute(
                    text("SELECT status FROM dataset WHERE id = :id"), {"id": did}
                ).scalar()
            if status != "pending":
                break
    return processed


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--with-contacts",
        action="store_true",
        help="also ingest the ContactsAndFaults line layer",
    )
    ap.add_argument(
        "--local",
        nargs="+",
        type=Path,
        metavar="PATH",
        help="dry run on local archives (one publication); no DB/S3",
    )
    ap.add_argument(
        "--record-theme",
        choices=detect_schema.THEMES,
        help="with --local: the one theme NGMDB tags the record with; of a "
        "package's surficial and bedrock maps, that one is the record's own",
    )
    ap.add_argument(
        "--shard",
        type=_parse_shard,
        metavar="K/N",
        help="only claim datasets with hash(id) %% N == K; run one worker "
        "per K (0..N-1) to ingest in parallel",
    )
    ap.add_argument(
        "--publisher",
        metavar="PATTERN",
        help="only claim datasets whose publisher (dataset.publisher) matches "
        "this ILIKE pattern: a name ('U.S. Geological Survey') or "
        "'%%Utah%%', leaving other sources' pending rows to their own runs",
    )
    ap.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_S,
        metavar="SECONDS",
        help="time budget per dataset for reading its files; past it the "
        "dataset fails with 'timeout: ...' (0 = no budget; default "
        "%(default)g)",
    )
    ap.add_argument(
        "--dataset-id",
        nargs="+",
        metavar="UUID",
        help="only claim these datasets (they must be status='pending'); "
        "other pending rows are left for a later run",
    )
    ap.add_argument(
        "--reingest",
        action="store_true",
        help="with --dataset-id: re-ingest each of these once, claimed from "
        "any status (never set to 'pending', where other workers would "
        "take them); drops a unit_column chosen for the old layer",
    )
    ap.add_argument(
        "--ngmdb-id",
        type=int,
        nargs="+",
        metavar="ID",
        help="only the datasets of these NGMDB records (status='pending')",
    )
    args = ap.parse_args()
    if args.reingest and not args.dataset_id:
        ap.error("--reingest needs --dataset-id")

    if args.local:
        _print_local(
            ingest_local(
                args.local,
                with_contacts=args.with_contacts,
                timeout=args.timeout,
                record_theme=args.record_theme,
            )
        )
        return

    engine, s3, bucket = connect.engine_s3_bucket()

    processed = 0
    try:
        if args.reingest:
            processed = _reingest(engine, s3, bucket, args)
        while not args.reingest and process_one(
            engine,
            s3,
            bucket,
            with_contacts=args.with_contacts,
            shard=args.shard,
            timeout=args.timeout,
            publisher=args.publisher,
            dataset_ids=args.dataset_id,
            ngmdb_ids=args.ngmdb_id,
        ):
            processed += 1
    except s3_cache.EgressCapExceeded as e:
        log.info("stopped after %d datasets", processed)
        raise SystemExit(str(e)) from None
    log.info(
        "done. processed=%d shard=%s",
        processed,
        "/".join(map(str, args.shard)) if args.shard else None,
    )


if __name__ == "__main__":
    main()
