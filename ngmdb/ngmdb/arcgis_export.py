"""Export an ArcGIS REST layer to GeoJSON.

Given a layer URL like
    <host>/arcgis/rest/services/<folder>/<name>/FeatureServer/<layerId>

pages through `query?f=geojson` honoring the service's
`maxRecordCount` / `exceededTransferLimit` and streams a single
GeoJSON FeatureCollection into `out_path`.

Service-level URLs (no trailing `/<layerId>`) are not handled here —
the caller should skip them or enumerate layers first.
"""

import json
import re

import requests


_LAYER_RE = re.compile(
    r"/rest/services/.+?/(?:FeatureServer|MapServer)/(\d+)/?$",
    re.IGNORECASE,
)
_TIMEOUT = (15, 180)
_PAGE_SIZE = 2000  # capped below by server's maxRecordCount


class NotALayerUrl(ValueError):
    pass


def is_layer_url(url: str) -> bool:
    return bool(_LAYER_RE.search(url))


def _layer_base(url: str) -> str:
    return url.rstrip("/")


def _get_json(url: str, params: dict):
    r = requests.get(url, params=params, timeout=_TIMEOUT)
    r.raise_for_status()
    return r.json()


def export_layer_geojson(url: str, out_path: str) -> int:
    """Download every feature in the layer to `out_path` as GeoJSON.

    Returns the feature count written.
    """
    if not is_layer_url(url):
        raise NotALayerUrl(url)

    base = _layer_base(url)
    meta = _get_json(base, {"f": "json"})
    max_rec = min(_PAGE_SIZE, int(meta.get("maxRecordCount") or _PAGE_SIZE))

    # Resolve OBJECTID field so we can paginate deterministically rather
    # than relying on resultOffset (some servers cap it).
    oid_field = meta.get("objectIdField") or "OBJECTID"

    query_url = f"{base}/query"
    # First fetch: all OIDs, then iterate in chunks. This is the most
    # reliable pagination across FeatureServer/MapServer versions.
    ids_resp = _get_json(query_url, {"where": "1=1", "returnIdsOnly": "true", "f": "json"})
    oids = sorted(ids_resp.get("objectIds") or [])
    if not oids:
        with open(out_path, "w") as f:
            json.dump({"type": "FeatureCollection", "features": []}, f)
        return 0

    count = 0
    with open(out_path, "w") as f:
        f.write('{"type":"FeatureCollection","features":[')
        first = True
        for chunk_start in range(0, len(oids), max_rec):
            chunk = oids[chunk_start : chunk_start + max_rec]
            params = {
                "where": f"{oid_field} >= {chunk[0]} AND {oid_field} <= {chunk[-1]}",
                "outFields": "*",
                "f": "geojson",
                "outSR": "4326",
            }
            page = _get_json(query_url, params)
            for feat in page.get("features") or []:
                if not first:
                    f.write(",")
                else:
                    first = False
                json.dump(feat, f)
                count += 1
        f.write("]}")
    return count
