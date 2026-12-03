"""ArcGIS REST helpers: layer enumeration, table reads and GeoJSON export.

A service URL looks like
    <host>/arcgis/rest/services/<folder>/<name>/FeatureServer
and each of its layers and tables is `<service>/<id>`.

- `service_layer_urls()` lists a service's exportable layers and tables
  (resolvers emit one `arcgis_service` filereference per layer).
- `query_rows()` reads every row's attributes from a layer or table
  (e.g. the LGS `LGS_24k_geology_links` index).
- `export_layer_geojson()` streams one layer to a GeoJSON file
  (download_worker).

The REST API reports errors as HTTP 200 with an `error` body; those are
raised as `Unresolvable` with a triage status (login_required for token
errors, dead_link for missing services).
"""

import json
import re
from urllib.parse import urlsplit

import requests
from requests.utils import requote_uri

from rocktalk.resolvers.http import session
from rocktalk.triage import Unresolvable, classify_arcgis_error


_SERVICE_RE = re.compile(
    r"^(?P<service>.*?/rest/services/.+?/(?P<kind>FeatureServer|MapServer|ImageServer))"
    r"(?:/(?P<layer>\d+))?(?:/.*)?$",
    re.IGNORECASE,
)
_LAYER_RE = re.compile(
    r"/rest/services/.+?/(?:FeatureServer|MapServer)/(\d+)/?$",
    re.IGNORECASE,
)
_TIMEOUT = (15, 180)
_PAGE_SIZE = 2000  # capped below by server's maxRecordCount

# Layer types the query endpoint can export. Group layers have no rows;
# raster layers in a MapServer can't be queried.
_QUERYABLE_TYPES = {None, "Feature Layer", "Table", "Annotation Layer"}


class NotALayerUrl(ValueError):
    pass


def split_service_url(url: str):
    """(service_url, kind, layer_id or None) for a REST service URL, else None.

    The service URL is normalised (no query, no trailing slash, spaces
    percent-encoded) so every link form of one layer dedupes to one row:
    `.../LA 24k Quads/FeatureServer/0/query?where=1=1` ->
    (`.../LA%2024k%20Quads/FeatureServer`, "FeatureServer", 0).
    """
    parts = urlsplit(url.strip())
    if not parts.scheme or not parts.netloc:
        return None
    m = _SERVICE_RE.match(parts.path)
    if not m:
        return None
    service = requote_uri(f"{parts.scheme}://{parts.netloc}{m['service']}")
    layer = int(m["layer"]) if m["layer"] is not None else None
    return service, m["kind"], layer


def normalize_service_url(url: str) -> str | None:
    """Canonical service or layer URL, or None if `url` isn't one."""
    split = split_service_url(url)
    if not split:
        return None
    service, _, layer = split
    return service if layer is None else f"{service}/{layer}"


def is_layer_url(url: str) -> bool:
    return bool(_LAYER_RE.search(url))


def _layer_base(url: str) -> str:
    return url.rstrip("/")


def _get_json(url: str, params: dict):
    r = session().get(url, params=params, timeout=_TIMEOUT)
    r.raise_for_status()
    body = r.json()
    if isinstance(body, dict) and "error" in body:
        raise Unresolvable(
            classify_arcgis_error(f"ArcGIS service {url}", body["error"], url)
        )
    return body


def layers_from_service_json(service_url: str, meta: dict) -> list:
    """Exportable `<service>/<id>` URLs from a service's `?f=json`. Pure."""
    urls = []
    for entry in (meta.get("layers") or []) + (meta.get("tables") or []):
        if entry.get("subLayerIds") or entry.get("type") not in _QUERYABLE_TYPES:
            continue
        if entry.get("id") is None:
            continue
        urls.append(f"{service_url}/{entry['id']}")
    return urls


def service_layer_urls(url: str) -> list:
    """Every exportable layer and table URL of the service behind `url`.

    A layer URL is returned as-is (normalised). Image services have no
    queryable layers and return [].
    """
    split = split_service_url(url)
    if not split:
        raise NotALayerUrl(url)
    service, kind, layer = split
    if layer is not None:
        return [f"{service}/{layer}"]
    if kind.lower() == "imageserver":
        return []
    return layers_from_service_json(service, _get_json(service, {"f": "json"}))


def query_rows(layer_url: str, where: str = "1=1", out_fields: str = "*") -> list:
    """Attributes of every row in a layer or table, paging by resultOffset."""
    base = _layer_base(layer_url)
    rows = []
    offset = 0
    while True:
        page = _get_json(
            f"{base}/query",
            {
                "where": where,
                "outFields": out_fields,
                "returnGeometry": "false",
                "resultOffset": offset,
                "f": "json",
            },
        )
        features = page.get("features") or []
        rows.extend(f.get("attributes") or {} for f in features)
        if not page.get("exceededTransferLimit") or not features:
            return rows
        offset += len(features)


def _is_overload(exc: Exception) -> bool:
    """A query the server failed on, not a missing or locked layer.

    ArcGIS answers a page whose response is too large or slow to build with
    HTTP 5xx ("Error performing query operation"), or not at all before the
    read timeout. FGS_PUBLIC/MapServer/6 does this for its 37 full-resolution
    statewide polygons while serving 5 at a time (#25).
    """
    if isinstance(exc, requests.Timeout):
        return True
    if isinstance(exc, requests.HTTPError):
        resp = exc.response
        return resp is not None and resp.status_code >= 500
    if isinstance(exc, Unresolvable):
        code = exc.outcome.http_status
        return isinstance(code, int) and code >= 500
    return False


def _query_features(query_url: str, oid_field: str, oids: list) -> list:
    """GeoJSON features for a sorted run of OIDs, halving the run on overload."""
    params = {
        "where": f"{oid_field} >= {oids[0]} AND {oid_field} <= {oids[-1]}",
        "outFields": "*",
        "f": "geojson",
        "outSR": "4326",
    }
    try:
        return _get_json(query_url, params).get("features") or []
    except Exception as e:
        if len(oids) == 1 or not _is_overload(e):
            raise
    mid = len(oids) // 2
    return _query_features(query_url, oid_field, oids[:mid]) + _query_features(
        query_url, oid_field, oids[mid:]
    )


def export_layer_geojson(url: str, out_path: str) -> int:
    """Download every feature in the layer to `out_path` as GeoJSON.

    Pages by OBJECTID, at most maxRecordCount per query. A page the server
    can't build (5xx or a read timeout) is split in half and retried, down
    to single features.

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
    ids_resp = _get_json(
        query_url, {"where": "1=1", "returnIdsOnly": "true", "f": "json"}
    )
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
            for feat in _query_features(query_url, oid_field, chunk):
                if not first:
                    f.write(",")
                else:
                    first = False
                json.dump(feat, f)
                count += 1
        f.write("]}")
    return count
