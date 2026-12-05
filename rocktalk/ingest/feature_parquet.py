"""How feature parquets are laid out (#101), so DuckDB can skip most of a file.

Every dataset's features are one GeoParquet at
``features/dataset_id=<id>/part.parquet`` with columns ``source_layer``,
``attrs`` (JSON text) and ``geom`` (WKB, EPSG:4326). This module writes them

- in Hilbert order of their bounding boxes, so features near each other
  share a row group;
- with a ``bbox`` covering column (``struct<xmin, ymin, xmax, ymax>``,
  GeoParquet 1.1), whose row-group min/max statistics bound each group;
- in row groups of about ``ROW_GROUP_BYTES`` of uncompressed data.

A query that filters on the ``bbox`` fields then reads only the row groups
that can overlap its box. DuckDB doesn't use the covering for a plain
``ST_Intersects(geom, ...)``, so the API states the bbox filter itself
(``rocktalk/api/search.py``, ``bbox_filter_sql``). On the statewide
Massachusetts map (131k polygons), a 10 km box reads 4 of 32 row groups
and takes 60 ms instead of 640 ms.

``ingest_features.py`` writes new parquets this way; ``sort_feature_parquets.py``
rewrites the ones written before.
"""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import pyarrow.parquet as pq

# Uncompressed bytes per row group (WKB + attrs). Small enough that a box
# over part of a statewide map skips most of it, large enough that a
# 1,000-polygon quad is one group and S3 range requests stay few.
ROW_GROUP_BYTES = 8 * 1024 * 1024
MIN_ROW_GROUP_ROWS = 256
MAX_ROW_GROUP_ROWS = 65536


def feature_attrs(s3, bucket: str, s3_key: str, workdir: Path) -> list[dict]:
    """The attributes of each feature in the parquet at ``s3_key``, read
    through the S3 cache. A feature whose ``attrs`` isn't a JSON object is
    left out."""
    import pandas as pd

    import s3_cache

    local = s3_cache.download_file(s3, bucket, s3_key, workdir / "features.parquet")
    try:
        blobs = pd.read_parquet(local, columns=["attrs"])["attrs"]
    finally:
        local.unlink(missing_ok=True)
    out = []
    for a in blobs:
        if isinstance(a, str):
            try:
                a = json.loads(a)
            except ValueError:
                continue
        if isinstance(a, dict):
            out.append(a)
    return out


def hilbert_sorted(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Rows in Hilbert order of their bounding-box centres."""
    if len(gdf) < 2:
        return gdf.reset_index(drop=True)
    order = gdf.geometry.hilbert_distance().argsort(kind="stable")
    return gdf.iloc[order].reset_index(drop=True)


def row_group_rows(gdf: gpd.GeoDataFrame) -> int:
    """Rows per group so that a group holds about ROW_GROUP_BYTES."""
    n = len(gdf)
    if n == 0:
        return MIN_ROW_GROUP_ROWS
    size = int(gdf.geometry.to_wkb().map(len).sum())
    if "attrs" in gdf:
        size += int(
            gdf["attrs"].map(lambda a: len(a) if isinstance(a, str) else 0).sum()
        )
    rows = round(n * ROW_GROUP_BYTES / max(size, 1))
    return max(MIN_ROW_GROUP_ROWS, min(MAX_ROW_GROUP_ROWS, rows))


def write_feature_parquet(gdf: gpd.GeoDataFrame, path: str | Path) -> None:
    """Write a feature frame Hilbert-sorted, with a bbox covering column."""
    gdf = hilbert_sorted(gdf)
    gdf.to_parquet(
        path,
        index=False,
        compression="zstd",
        write_covering_bbox=True,
        row_group_size=row_group_rows(gdf),
    )


def covering(metadata: pq.FileMetaData) -> dict | None:
    """The primary geometry column's GeoParquet ``covering``, if any."""
    raw = (metadata.metadata or {}).get(b"geo")
    if not raw:
        return None
    try:
        geo = json.loads(raw)
        return geo["columns"][geo["primary_column"]].get("covering")
    except (ValueError, KeyError, TypeError):
        return None


def is_sorted_layout(metadata: pq.FileMetaData) -> bool:
    """Whether a parquet already has the ``bbox`` covering column this
    module writes (and so was written by it)."""
    cov = covering(metadata)
    return bool(cov and cov.get("bbox", {}).get("xmin") == ["bbox", "xmin"])
