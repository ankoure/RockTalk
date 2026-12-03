"""Polygons of an ArcInfo export (.e00) file, without GDAL's PAL reader.

GDAL's AVCE00 driver builds each PAL polygon by seeking back into the ARC
section of the text file for every arc it lists. Read time grows much faster
than file size: ~28 min for a 10 MB export, 2 h 17 min for a 25 MB one (#88).
ARC and LAB read sequentially in seconds, and the polygons can be rebuilt
from them:

* A coverage's polygons are the faces of its arc network, so the boundary
  arcs (different polygons on the left and right) are polygonized. An arc
  with the same polygon on both sides is a dangle or a bridge inside one
  polygon, so it is dropped.
* LAB carries each label point's PolyId and that polygon's PAT row, so a
  face takes the PAT row of the label inside it, as ARC/INFO BUILD assigned it.
* A face with no label strictly inside it (e.g. a label on its boundary) takes
  the polygon ID that all of its boundary arcs share.

The universe polygon (#1, outside the map) is never a face, and AVCE00 skips
it too. The columns are the PAT items, the same as AVCE00's PAL minus its
ArcIds list. Faces are returned in polygon-ID order, like PAL.
"""

from __future__ import annotations

import logging
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import shapely


log = logging.getLogger(__name__)

UNIVERSE = 1  # ArcInfo's polygon #1: everything outside the map
LAB_KEYS = ("ValueId", "PolyId")  # LAB's own fields; the rest are the PAT row


def is_pal(path: Path, layer: str | None) -> bool:
    """True for the PAL (polygon) layer of an .e00 file."""
    return Path(path).suffix.lower() == ".e00" and (layer or "").upper() == "PAL"


def read_pal(path: Path) -> gpd.GeoDataFrame:
    """The PAL layer of ``path``, rebuilt from its ARC and LAB sections."""
    arcs = pyogrio.read_dataframe(path, layer="ARC", columns=["LPOLY_", "RPOLY_"])
    layers = {str(name).upper() for name, _ in pyogrio.list_layers(path)}
    labs = pyogrio.read_dataframe(path, layer="LAB") if "LAB" in layers else None
    gdf = polygons_from_arcs(arcs, labs)
    log.info(
        "rebuilt %d polygons of %s from %d arcs and %d labels",
        len(gdf),
        Path(path).name,
        len(arcs),
        0 if labs is None else len(labs),
    )
    return gdf


def polygons_from_arcs(
    arcs: gpd.GeoDataFrame, labs: gpd.GeoDataFrame | None
) -> gpd.GeoDataFrame:
    """Polygons from ARC lines (with LPOLY_/RPOLY_) and LAB points (with
    PolyId and the PAT items). ``labs`` may be None (no labels)."""
    crs = arcs.crs if arcs.crs is not None else (labs.crs if labs is not None else None)
    lines = np.asarray(arcs.geometry.array)
    left = arcs["LPOLY_"].to_numpy(dtype=np.int64)
    right = arcs["RPOLY_"].to_numpy(dtype=np.int64)
    # Same polygon on both sides: not a boundary. Both IDs 0: no polygon
    # topology recorded for the arc, so keep it.
    boundary = (left != right) | ((left == 0) & (right == 0))
    keep = boundary & ~shapely.is_missing(lines) & ~shapely.is_empty(lines)
    lines, left, right = lines[keep], left[keep], right[keep]
    faces = np.asarray(shapely.get_parts(shapely.polygonize(lines)), dtype=object)

    if labs is None:
        labs = gpd.GeoDataFrame(
            {k: pd.Series(dtype="int64") for k in LAB_KEYS},
            geometry=gpd.GeoSeries([], crs=crs),
            crs=crs,
        )
    poly_ids = labs["PolyId"].to_numpy(dtype=np.int64)

    # face -> LAB row whose PAT row it takes (-1: none); first label wins.
    face_lab = np.full(len(faces), -1, dtype=np.int64)
    if len(faces) and len(labs):
        li, fi = shapely.STRtree(faces).query(
            np.asarray(labs.geometry.array), predicate="within"
        )
        for lab, f in zip(li[::-1], fi[::-1]):
            face_lab[f] = lab
    face_id = np.full(len(faces), -1, dtype=np.int64)
    face_id[face_lab >= 0] = poly_ids[face_lab[face_lab >= 0]]

    unlabeled = np.flatnonzero(face_lab < 0)
    universe = np.zeros(len(faces), dtype=bool)
    if len(unlabeled):
        first_lab = {int(p): i for i, p in reversed(list(enumerate(poly_ids)))}
        taken = set(face_id[face_lab >= 0].tolist())
        tree = shapely.STRtree(lines)
        for f in unlabeled:
            pid = _face_id_from_arcs(faces[f], tree, left, right, taken)
            if pid == UNIVERSE:
                universe[f] = True
            elif pid is not None:
                face_id[f] = pid
                face_lab[f] = first_lab.get(pid, -1)
        log.info(
            "%d faces without a label inside; %d got a polygon ID from their arcs",
            len(unlabeled),
            int(sum(face_id[f] > 0 for f in unlabeled)),
        )

    # Polygon-ID order, faces of unknown ID last.
    order = sorted(
        (f for f in range(len(faces)) if not universe[f]),
        key=lambda f: (face_id[f] < 0, face_id[f], f),
    )
    pat = pd.DataFrame(
        labs.drop(columns=[labs.geometry.name, *LAB_KEYS], errors="ignore")
    )
    attrs = pat.reset_index(drop=True).reindex(face_lab[order]).reset_index(drop=True)
    return gpd.GeoDataFrame(
        attrs, geometry=gpd.GeoSeries(faces[order], crs=crs), crs=crs
    )


def _face_id_from_arcs(
    face, tree: shapely.STRtree, left, right, taken: set
) -> int | None:
    """The polygon ID shared by all arcs on ``face``'s boundary.

    An island bounded only by arcs to one neighbour shares two IDs with
    them. The neighbour's ID is already taken by a labeled face, so the
    remaining one is used.
    """
    arcs = tree.query(shapely.boundary(face), predicate="covers")
    if not len(arcs):
        return None
    ids = set.intersection(*({int(left[a]), int(right[a])} for a in arcs)) - {0}
    if len(ids) > 1:
        ids = (ids - taken) or ids
    if len(ids) > 1:
        ids -= {UNIVERSE}
    return ids.pop() if len(ids) == 1 else None
