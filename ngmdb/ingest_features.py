"""Feature ingester v1.

Polls Dataset rows with status='pending', resolves their source FileReference
archives from S3, reads vector layers via pyogrio, reprojects to EPSG:4326,
writes one GeoParquet per dataset back to S3, and updates the Dataset row
with bbox / feature_count / source_crs / s3_feature_key.

v1 handles single-file vector formats: shapefile (.zip), GeoPackage (.gpkg),
GeoJSON (.geojson/.json). GeoDatabase / E00 / KML come in steps 4–5.

Mirrors the shape of download_worker.py: FOR UPDATE SKIP LOCKED claim,
per-row try/except, attempts counter with MAX_ATTEMPTS before final 'failed'.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import boto3
import geopandas as gpd
import pyogrio
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from ngmdb.fgdc_crs import find_metadata_crs


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("ingest_features")


MAX_ATTEMPTS = 3

VECTOR_EXTS = {".shp", ".gpkg", ".geojson", ".json", ".tab", ".kml", ".kmz", ".e00"}
VECTOR_FILE_TYPES = {
    "shapefile", "zip", "geopackage", "gpkg", "geojson", "json",
    "arcgis_service",
}

RASTER_EXTS = {".tif", ".tiff", ".img", ".jp2", ".ecw", ".sid", ".asc", ".dem"}


def _find_filereferences(conn, dataset_id):
    """Downloaded files reachable from the dataset's seed page.

    Dataset.source_page_id is the seed page, but FileReference rows are
    attached to the destination pages it links to, so go through the
    dataset_file view (seed page -> link -> destination page -> file).
    """
    return conn.execute(text("""
        SELECT fr.id, fr.url, fr.storage_key, fr.file_type, fr.checksum,
               df.anchor_text
          FROM dataset_file df
          JOIN filereference fr ON fr.id = df.filereference_id
         WHERE df.dataset_id = :did
           AND fr.status = 'downloaded'
           AND fr.storage_key IS NOT NULL
         ORDER BY
             CASE fr.file_type
                 WHEN 'shapefile'    THEN 0
                 WHEN 'geopackage'   THEN 1
                 WHEN 'gpkg'         THEN 1
                 WHEN 'geojson'      THEN 2
                 WHEN 'json'         THEN 3
                 WHEN 'zip'          THEN 4
                 WHEN 'arcgis_service' THEN 5
                 ELSE 9
             END,
             fr.file_size DESC NULLS LAST
    """), {"did": dataset_id}).mappings().all()


def _mark(conn, dataset_id, **fields):
    assigns = ", ".join(f"{k} = :{k}" for k in fields)
    params = {"id": dataset_id, **fields}
    conn.execute(text(f"""
        UPDATE dataset SET {assigns}, updated_at = NOW() WHERE id = :id
    """), params)


def _mark_failed(conn, dataset_id, err, attempts):
    final = attempts >= MAX_ATTEMPTS
    conn.execute(text("""
        UPDATE dataset
           SET status = :status,
               last_error = :err,
               updated_at = NOW()
         WHERE id = :id
    """), {
        "id": dataset_id,
        "status": "failed" if final else "pending",
        "err": str(err)[:4000],
    })


def _download_from_s3(s3, bucket, key, dest_dir: Path) -> Path:
    local = dest_dir / Path(key).name
    s3.download_file(bucket, key, str(local))
    return local


_TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.z", ".taz")


def _decompress_lzw(path: Path, dest: Path) -> None:
    """Unix `compress` (.Z) files, common in 1990s USGS open-file reports.
    Python's stdlib can't read LZW; gzip -d can."""
    with open(dest, "wb") as out:
        subprocess.run(["gzip", "-dc", str(path)], stdout=out, check=True)


def _maybe_unzip(path: Path, workdir: Path) -> Path:
    name = path.name.lower()
    if name.endswith(".zip"):
        out = workdir / (path.stem + "_unz")
        out.mkdir()
        with zipfile.ZipFile(path) as zf:
            zf.extractall(out)
        # Some packages nest the real archive one level down (Alaska DGGS
        # `*_fed_gems.zip` wraps `*_gems_db_pkg.zip` next to metadata). Expand
        # inner zips in place, but only one level.
        for inner in sorted(out.rglob("*.zip")):
            if inner.is_file():
                dest = inner.with_name(inner.stem + "_unz")
                dest.mkdir(exist_ok=True)
                with zipfile.ZipFile(inner) as zf:
                    zf.extractall(dest)
        return out

    if not name.endswith(_TAR_SUFFIXES):
        return path
    out = workdir / (path.name + "_untar")
    out.mkdir()
    tar_path = path
    if name.endswith((".tar.z", ".taz")):
        tar_path = workdir / (path.name + ".tar")
        _decompress_lzw(path, tar_path)
    # filter="data" rejects absolute paths, `..`, links out of the tree and
    # device files; the archive is untrusted.
    with tarfile.open(tar_path) as tf:
        tf.extractall(out, filter="data")
    return out


def _is_basemap(path: Path, root: Path) -> bool:
    """True for bundled topographic basemaps rather than the geologic data.

    CGS open-file zips (e.g. OF-22-08) ship the USGS National Map topo
    package next to the GeMS gdb:
        OF-22-08_Windsor_Basemap/VECTOR_Windsor_CO_7_5_Min_GDB.gdb
    """
    parts = path.relative_to(root).parts
    return any("basemap" in p.lower() for p in parts) or path.name.upper().startswith("VECTOR_")


def _rank(paths, root: Path):
    """Drop basemaps; order shallowest first, then by path, so the
    choice doesn't depend on filesystem iteration order."""
    keep = [p for p in paths if not _is_basemap(p, root)]
    return sorted(keep, key=lambda p: (len(p.relative_to(root).parts), str(p)))


def _discover_vector_source(root: Path) -> Path | None:
    """Return a path pyogrio can open for vector reads.

    For file geodatabases, GDAL's OpenFileGDB driver wants the .gdb directory
    itself, not a file inside. So directories with a .gdb suffix take priority.
    Bundled topo basemaps are ignored (see `_is_basemap`).
    """
    if root.is_file():
        if root.suffix.lower() in VECTOR_EXTS:
            return root
        return None

    gdbs = _rank((p for p in root.rglob("*.gdb") if p.is_dir()), root)
    if gdbs:
        return gdbs[0]

    # Prefer richer formats first
    for ext in (".gpkg", ".shp", ".geojson", ".json", ".kml", ".kmz", ".tab", ".e00"):
        hits = _rank(root.rglob(f"*{ext}"), root)
        if not hits:
            continue
        # Several shapefiles in one directory (e.g. DOGAMI legacy
        # map_faults.shp + map_polygons.shp): open the directory so GDAL
        # exposes each as a layer, instead of reading only the first.
        if ext == ".shp" and sum(1 for h in hits if h.parent == hits[0].parent) > 1:
            return hits[0].parent
        return hits[0]
    return None


def _is_raster_only(root: Path) -> bool:
    if root.is_file():
        return root.suffix.lower() in RASTER_EXTS
    files = [p for p in root.rglob("*") if p.is_file()]
    if not files:
        return False
    return all(p.suffix.lower() in RASTER_EXTS for p in files)


def _looks_lonlat(gdf: gpd.GeoDataFrame) -> bool:
    minx, miny, maxx, maxy = gdf.total_bounds
    return -180 <= minx <= maxx <= 180 and -90 <= miny <= maxy <= 90


def _assign_missing_crs(gdf: gpd.GeoDataFrame, fallback_epsg: int | None):
    """Give a CRS-less layer one, without guessing 4326 for projected data.

    Returns (frame, inferred) where inferred is True when the CRS came from
    metadata rather than the file itself.
    """
    if gdf.crs is not None:
        return gdf, False
    if fallback_epsg:
        return gdf.set_crs(fallback_epsg), True
    if _looks_lonlat(gdf):
        return gdf.set_crs(4326), False
    layer = gdf["source_layer"].iloc[0] if "source_layer" in gdf else "?"
    raise ValueError(
        f"layer {layer} has no CRS (.prj missing), no FGDC metadata CRS was found, "
        f"and its bounds {tuple(round(float(v)) for v in gdf.total_bounds)} are not lon/lat"
    )


def _read_all_layers(src: Path, fallback_epsg: int | None = None) -> gpd.GeoDataFrame:
    """Read every geometry layer, reprojected to EPSG:4326.

    `fallback_epsg` (usually from FGDC metadata, see ngmdb.fgdc_crs) is used
    for layers without their own CRS, e.g. legacy shapefiles shipped with no
    .prj.
    """
    layers = pyogrio.list_layers(src)
    frames = []
    # list_layers returns an ndarray of [name, geom_type] rows
    for row in layers:
        name = row[0] if hasattr(row, "__len__") else row
        geom_type = row[1] if hasattr(row, "__len__") and len(row) > 1 else None
        if geom_type is None or str(geom_type).lower() == "none":
            continue
        gdf = gpd.read_file(src, layer=name, engine="pyogrio")
        if gdf.empty or gdf.geometry.isna().all():
            continue
        gdf = gdf.rename_geometry("geom") if gdf.geometry.name != "geom" else gdf
        non_geom = [c for c in gdf.columns if c != "geom"]
        # Collapse attribute columns into a single JSON 'attrs' blob to keep
        # a stable parquet schema across heterogeneous layers. Unit-column
        # promotion happens in step 6 against this stored attrs blob.
        attrs = gdf[non_geom].astype(object).where(gdf[non_geom].notna(), None)
        gdf = gpd.GeoDataFrame({
            "source_layer": name,
            "attrs": [json.dumps(r, default=str) for r in attrs.to_dict(orient="records")],
            "geom": gdf.geometry.values,
        }, geometry="geom", crs=gdf.crs)
        frames.append(gdf)

    if not frames:
        raise ValueError("no non-empty geometry layers found")

    # Unify CRS: reproject each to 4326; track the first source CRS seen.
    assigned = [_assign_missing_crs(f, fallback_epsg) for f in frames]
    src_crs, inferred = assigned[0][0].crs, assigned[0][1]
    out = gpd.GeoDataFrame(
        gpd.pd.concat([f.to_crs(4326) for f, _ in assigned], ignore_index=True),
        geometry="geom", crs="EPSG:4326",
    )
    label = src_crs.to_string() if src_crs else None
    if label and inferred:
        label += " (metadata)"
    out.attrs["source_crs"] = label
    return out


def process_one(engine, s3, bucket) -> bool:
    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT id, attempts
              FROM dataset
             WHERE status = 'pending'
             ORDER BY created_at
             FOR UPDATE SKIP LOCKED
             LIMIT 1
        """)).fetchone()
        if not row:
            return False
        dataset_id, attempts = row
        conn.execute(text("""
            UPDATE dataset
               SET attempts = attempts + 1,
                   updated_at = NOW()
             WHERE id = :id
        """), {"id": dataset_id})
        attempts += 1
        refs = _find_filereferences(conn, dataset_id)

    if not refs:
        with engine.begin() as conn:
            _mark(conn, dataset_id, status="skipped",
                  last_error="no downloaded filereference rows linked from seed page",
                  classification="other")
        log.info("skipped %s: no files", dataset_id)
        return True

    workdir = Path(tempfile.mkdtemp(prefix="ingest_"))
    try:
        chosen = None
        for ref in refs:
            try:
                local = _download_from_s3(s3, bucket, ref["storage_key"], workdir)
                expanded = _maybe_unzip(local, workdir)

                if _is_raster_only(expanded):
                    continue

                src = _discover_vector_source(expanded)
                if src is None:
                    continue

                chosen = (ref, expanded, src)
                break
            except Exception as e:
                log.warning("ref %s unreadable: %s", ref["id"], e)
                continue

        if chosen is None:
            with engine.begin() as conn:
                _mark(conn, dataset_id, status="skipped",
                      last_error="no vector-readable file found among refs")
            log.info("skipped %s: no vector source", dataset_id)
            return True

        ref, expanded, src = chosen
        log.info("ingesting dataset=%s ref=%s src=%s", dataset_id, ref["id"], src.name)

        fallback_epsg = find_metadata_crs(expanded)
        if fallback_epsg:
            log.info("metadata CRS for %s: EPSG:%d", src.name, fallback_epsg)
        gdf = _read_all_layers(src, fallback_epsg)
        minx, miny, maxx, maxy = gdf.total_bounds
        feature_count = len(gdf)
        source_crs = gdf.attrs.get("source_crs")

        parquet_local = workdir / "part.parquet"
        gdf.to_parquet(parquet_local, index=False, compression="zstd")

        s3_key = f"features/dataset_id={dataset_id}/part.parquet"
        s3.upload_file(str(parquet_local), bucket, s3_key)
        log.info("uploaded s3://%s/%s (%d features)", bucket, s3_key, feature_count)

        with engine.begin() as conn:
            _mark(
                conn, dataset_id,
                status="ingested",
                bbox_minx=float(minx), bbox_miny=float(miny),
                bbox_maxx=float(maxx), bbox_maxy=float(maxy),
                feature_count=int(feature_count),
                source_crs=source_crs,
                s3_feature_key=s3_key,
                ingested_at=datetime.now(timezone.utc),
                last_error=None,
            )
        return True

    except Exception as e:
        log.warning("failed dataset=%s: %s", dataset_id, e)
        with engine.begin() as conn:
            _mark_failed(conn, dataset_id, e, attempts)
        return True
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def main():
    connection = os.getenv("CONNECTION_STRING")
    bucket = os.getenv("BUCKET_NAME")
    profile = os.getenv("AWS_PROFILE")
    if not (connection and bucket):
        raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")

    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    s3 = session.client("s3")
    engine = create_engine(connection)

    processed = 0
    while process_one(engine, s3, bucket):
        processed += 1
    log.info("done. processed=%d", processed)


if __name__ == "__main__":
    main()
