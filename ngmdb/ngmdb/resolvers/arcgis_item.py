"""Resolver for ArcGIS Online items (first slice of #10).

Matches item URLs on *.arcgis.com that carry a 32-hex item id:
    <org>.maps.arcgis.com/home/item.html?id=<id>
    <org>.maps.arcgis.com/sharing/rest/content/items/<id>[/data]
    <site>.hub.arcgis.com/documents/<id>[/about]
    <site>.hub.arcgis.com/datasets/<id>[/about]

It fetches the public item JSON and branches on `type`:
    - file items (PDF, File Geodatabase, Shapefile, ...) -> the item's
      `/data` URL, with file_type taken from the item's file name;
    - `Document Link` -> the linked URL, if it points at a file;
    - Feature/Map/Image Service -> the service URL as `arcgis_service`
      (layer enumeration is still #10's job).
Anything else raises, so the resolve worker logs the item type.

Every form of an item URL resolves to one canonical `/data` URL on
www.arcgis.com, so the unique index on filereference.url dedupes them.

Hub URLs with a slug instead of an id (`/documents/pico-peak/about`) are
not matched; they need the Hub API (#10).
"""

import re
from urllib.parse import parse_qs, urlparse

import requests

from ngmdb.resolvers.base import FileCandidate, Resolver
from ngmdb.resolvers.direct_file import _extension_for


_TIMEOUT = (10, 60)
_SHARING = "https://www.arcgis.com/sharing/rest/content/items/{id}"

_ID = r"[0-9a-f]{32}"
_PATH_ID_RE = re.compile(
    rf"/(?:sharing/rest/content/items|documents|datasets)/({_ID})(?:[/_?#]|$)",
    re.IGNORECASE,
)
_QUERY_ID_RE = re.compile(rf"^{_ID}$", re.IGNORECASE)

# Item types whose /data is the file itself. Value is the fallback
# file_type when the item's `name` has no usable extension.
_FILE_ITEM_TYPES = {
    "PDF": "pdf",
    "File Geodatabase": "zip",
    "Shapefile": "zip",
    "GeoPackage": "gpkg",
    "GeoJson": "geojson",
    "CSV": "csv",
    "Microsoft Excel": "xlsx",
    "KML": "kml",
}

_SERVICE_ITEM_TYPES = {"Feature Service", "Map Service", "Image Service"}


class ArcGISItemError(Exception):
    """The sharing API returned an error (e.g. CONT_0001: deleted/private)."""


def item_id_from_url(url: str):
    """Return the lower-cased item id in an ArcGIS Online item URL, or None."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if not host.endswith("arcgis.com"):
        return None
    if parsed.path.lower().endswith("/home/item.html"):
        ids = parse_qs(parsed.query).get("id") or []
        if ids and _QUERY_ID_RE.match(ids[0]):
            return ids[0].lower()
        return None
    m = _PATH_ID_RE.search(parsed.path)
    return m.group(1).lower() if m else None


def data_url(item_id: str) -> str:
    return _SHARING.format(id=item_id) + "/data"


def fetch_item(item_id: str) -> dict:
    r = requests.get(_SHARING.format(id=item_id), params={"f": "json"}, timeout=_TIMEOUT)
    r.raise_for_status()
    item = r.json()
    if "error" in item:
        err = item["error"]
        raise ArcGISItemError(
            f"item {item_id}: {err.get('messageCode') or err.get('code')} {err.get('message')}"
        )
    return item


def candidates_for_item(item: dict, resolver_name: str):
    """Map item JSON to FileCandidates. Pure; split out for tests."""
    item_type = item.get("type")
    item_id = item["id"]

    if item_type in _FILE_ITEM_TYPES:
        name = item.get("name") or ""
        file_type = _extension_for(name) or _FILE_ITEM_TYPES[item_type]
        return [FileCandidate(url=data_url(item_id), file_type=file_type, resolver=resolver_name)]

    if item_type == "Document Link":
        target = item.get("url")
        ext = _extension_for(target or "")
        if not ext:
            raise ArcGISItemError(
                f"item {item_id}: Document Link to non-file URL {target!r} (not followed yet, #10)"
            )
        return [FileCandidate(url=target, file_type=ext, resolver=resolver_name)]

    if item_type in _SERVICE_ITEM_TYPES and item.get("url"):
        return [FileCandidate(
            url=item["url"].rstrip("/"), file_type="arcgis_service", resolver=resolver_name,
        )]

    raise ArcGISItemError(f"item {item_id}: unsupported item type {item_type!r} (#10)")


class ArcGISItemResolver(Resolver):
    name = "arcgis_item"

    def matches(self, url: str) -> bool:
        return item_id_from_url(url) is not None

    def resolve(self, url: str):
        item = fetch_item(item_id_from_url(url))
        yield from candidates_for_item(item, self.name)
