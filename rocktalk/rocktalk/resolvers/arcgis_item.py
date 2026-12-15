"""Resolver for ArcGIS Online items, Hub pages and apps (issue #10).

Matches URLs on *.arcgis.com that name an item:
    <org>.maps.arcgis.com/home/item.html?id=<id>
    <org>.maps.arcgis.com/sharing/rest/content/items/<id>[/data]
    <site>.hub.arcgis.com/(documents|datasets)/<id>[/about]
    <site>.hub.arcgis.com/(documents|datasets|maps|apps)/<slug>[/about]
    experience.arcgis.com/experience/<id>
    <org>.maps.arcgis.com/apps/<app>/index.html?appid=<id>  (also id=, webmap=)

It fetches the public item JSON and branches on `type`:
    - file items (PDF, File Geodatabase, Shapefile, ...) -> the item's
      `/data` URL, with file_type taken from the item's file name;
    - `Document Link` -> the linked file, or (for a landing page) the
      linked URL is handed back to the resolver chain (`FollowUrl`);
    - Feature/Map Service -> one `arcgis_service` row per layer and table
      (download_worker exports each to GeoJSON). Services bigger than
      ARCGIS_SERVICE_MAX_BYTES (default 1 GiB) are national/regional
      compilations, not one publication's data: recorded as skipped
      `out_of_scope` (the USGS Cooperative National Geologic Map items);
    - Web Map / Web Scene -> the services behind `operationalLayers` and
      `tables`, as above (the LGS app's `LGS_24k_geology_links` table);
    - apps (Web Mapping Application incl. Instant apps, Web Experience,
      Dashboard) -> the items their `/data` references, as above.
A sharing-API error (CONT_0001: deleted or private) is a classified
`Unresolvable` (dead_link / login_required).

Every form of an item URL resolves to one canonical `/data` URL on
www.arcgis.com, so the unique index on filereference.url dedupes them.

Hub slugs aren't stored on most items: Hub derives them from the title.
`find_hub_item` searches the site's org for items whose slugified title
is the slug.
"""

import logging
import os
import re
from urllib.parse import unquote, urlparse

import requests

from rocktalk import arcgis_export
from rocktalk.resolvers.base import (
    FileCandidate,
    FollowUrl,
    Resolver,
    Unobtainable,
    on_domain,
)
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.resolvers.http import TIMEOUT, session
from rocktalk.triage import (
    Outcome,
    Unresolvable,
    arcgis_item_id,
    classify_arcgis_item_json,
)


log = logging.getLogger(__name__)

_SHARING_ROOT = "https://www.arcgis.com/sharing/rest"
_SHARING = _SHARING_ROOT + "/content/items/{id}"
_PORTAL_SELF = "https://{key}.maps.arcgis.com/sharing/rest/portals/self"

# Bigger hosted services are compilations (USGS DR-1210's services are
# 3.7-5.8 GB); per-publication services are a few MB.
SERVICE_MAX_BYTES = int(os.getenv("ARCGIS_SERVICE_MAX_BYTES", str(1024**3)))
# App -> web map -> service is two hops; leave one spare, avoid loops.
_MAX_DEPTH = 3

_ID = r"[0-9a-f]{32}"
_PATH_ID_RE = re.compile(
    rf"/(?:sharing/rest/content/items|documents|datasets)/({_ID})(?:[/_?#]|$)",
    re.IGNORECASE,
)
_QUERY_ID_RE = re.compile(rf"^{_ID}$", re.IGNORECASE)
_HUB_SLUG_RE = re.compile(
    r"^/(?:documents|datasets|maps|apps)/([^/]+)(?:/about)?/?$", re.I
)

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
_MAP_ITEM_TYPES = {"Web Map", "Web Scene"}
_APP_ITEM_TYPES = {"Web Mapping Application", "Web Experience", "Dashboard"}
# Keys under which app configs name the items they display.
_APP_REF_KEYS = {"itemId", "webmap", "webMap", "webscene", "mapItemCollection"}


class ArcGISItemError(Exception):
    """An item URL that can't be pinned to one item (e.g. an ambiguous Hub slug)."""


# --- URLs -------------------------------------------------------------------


def item_id_from_url(url: str):
    """Return the lower-cased item id in an ArcGIS Online item URL, or None."""
    parsed = urlparse(url)
    if not on_domain(url, "arcgis.com") or "/rest/services/" in parsed.path:
        return None
    m = _PATH_ID_RE.search(parsed.path)
    if m:
        return m.group(1).lower()
    # /experience/<id> and ?id= / ?appid= / ?webmap= / ?itemId=
    return arcgis_item_id(url)


def hub_slug_from_url(url: str):
    """(host, slug) for a Hub page named by slug instead of item id, or None."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if not host.endswith(".hub.arcgis.com"):
        return None
    m = _HUB_SLUG_RE.match(parsed.path)
    if not m or item_id_from_url(url):
        return None
    return host, unquote(m.group(1)).lower()


def data_url(item_id: str) -> str:
    return _SHARING.format(id=item_id) + "/data"


# --- Sharing API ----------------------------------------------------------------


def _get(url, params):
    r = session().get(url, params=params, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def fetch_item(item_id: str) -> dict:
    """Item JSON; a deleted/private item raises a classified Unresolvable."""
    item = _get(_SHARING.format(id=item_id), {"f": "json"})
    outcome = classify_arcgis_item_json(item_id, item)
    if outcome:
        raise Unresolvable(outcome)
    return item


def fetch_item_data(item_id: str) -> dict:
    """An app's or web map's JSON definition (`/data`)."""
    data = _get(data_url(item_id), {"f": "json"})
    if not isinstance(data, dict):
        return {}
    outcome = classify_arcgis_item_json(item_id, data)
    if outcome:
        raise Unresolvable(outcome)
    return data


def slugify(title: str) -> str:
    """Hub's slug for a title: lowercase alphanumerics joined by '-'."""
    return re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")


def _org_id(org_key: str):
    """Org id for a `<key>.maps.arcgis.com` url key; None if unknown."""
    try:
        return _get(_PORTAL_SELF.format(key=org_key), {"f": "json"}).get("id")
    except Exception as e:  # a guessed key may not exist: search globally
        log.info("no ArcGIS org for url key %r: %s", org_key, e)
        return None


def match_hub_slug(results: list, slug: str, org_id=None):
    """The item among search `results` whose Hub slug is `slug`. Pure.

    Exact slug wins over one with Hub's de-duplicating `-<n>` suffix
    removed; within either, an item of `org_id` wins.
    """
    stripped = re.sub(r"-\d+$", "", slug)
    for wanted in dict.fromkeys((slug, stripped)):
        hits = [
            r
            for r in results
            if slugify(r.get("title")) == wanted
            or f"slug|{wanted}" in (r.get("typeKeywords") or [])
        ]
        if org_id and len(hits) > 1:
            hits = [r for r in hits if r.get("orgId") == org_id] or hits
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            ids = ", ".join(r["id"] for r in hits)
            raise ArcGISItemError(f"Hub slug {slug!r} matches several items: {ids}")
    return None


def find_hub_item(host: str, slug: str) -> dict:
    """Item JSON for a Hub `/documents/<slug>` page.

    The org comes from an `<orgkey>::<slug>` prefix, else from the site's
    host: Hub sites are `<site>-<orgkey>.hub.arcgis.com`.
    """
    org_key, _, bare = slug.rpartition("::")
    org_key = org_key or host.split(".")[0].rsplit("-", 1)[-1]
    org_id = _org_id(org_key)
    q = bare.replace("-", " ") + (f" orgid:{org_id}" if org_id else "")
    body = _get(_SHARING_ROOT + "/search", {"q": q, "num": 100, "f": "json"})
    hit = match_hub_slug(body.get("results") or [], bare, org_id)
    if hit is None:
        evidence = f"https://{host}/documents/{slug}"
        raise Unresolvable(
            Outcome(
                "dead_link",
                f"no public ArcGIS item has Hub slug {bare!r} (org {org_key})",
                None,
                evidence,
            )
        )
    return fetch_item(hit["id"])


# --- Item -> candidates ----------------------------------------------------------


def _service(url, resolver_name, **kw):
    return FileCandidate(
        url=url, file_type="arcgis_service", resolver=resolver_name, **kw
    )


def _service_candidates(item, resolver_name):
    item_id = item["id"]
    url = arcgis_export.normalize_service_url(item.get("url") or "")
    if not url:
        raise Unresolvable(
            Outcome(
                "no_files",
                f"ArcGIS item {item_id}: {item.get('type')} has no REST URL",
                None,
                data_url(item_id),
            )
        )
    size = item.get("size") or 0
    if size > SERVICE_MAX_BYTES:
        return [
            _service(
                url,
                resolver_name,
                status="skipped",
                reason=(
                    f"out_of_scope: {item.get('title') or item_id!r} is a {size / 1e9:.1f} GB ArcGIS "
                    f"service (a compilation, not one publication's data); over ARCGIS_SERVICE_MAX_BYTES"
                ),
            )
        ]
    layers = arcgis_export.service_layer_urls(url)
    if not layers:
        return [
            _service(
                url,
                resolver_name,
                status="skipped",
                reason=f"webmap_only: ArcGIS {item.get('type')} has no queryable layers",
            )
        ]
    return [_service(u, resolver_name) for u in layers]


def _map_layer_entries(entries):
    """Operational layers and tables, with group layers flattened."""
    for entry in entries or []:
        if entry.get("layerType") == "GroupLayer":
            yield from _map_layer_entries(entry.get("layers"))
        else:
            yield entry


def _map_candidates(item, resolver_name, depth, seen):
    data = fetch_item_data(item["id"])
    entries = list(_map_layer_entries(data.get("operationalLayers"))) + list(
        _map_layer_entries(data.get("tables"))
    )
    out = []
    for entry in entries:
        url = entry.get("url")
        if url and arcgis_export.split_service_url(url):
            out += _nested(
                lambda: [
                    _service(u, resolver_name)
                    for u in arcgis_export.service_layer_urls(url)
                ],
                url,
            )
        elif not url and entry.get("itemId"):
            out += _child_candidates(entry["itemId"], resolver_name, depth, seen)
        else:
            log.info(
                "web map %s: skipping layer %r (%s)",
                item["id"],
                entry.get("title"),
                url or "no URL",
            )
    return out


def referenced_item_ids(data) -> list:
    """Item ids an app's `/data` names under _APP_REF_KEYS, in order. Pure."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in _APP_REF_KEYS:
                    for s in v if isinstance(v, list) else [v]:
                        if isinstance(s, str) and _QUERY_ID_RE.match(s):
                            found.append(s.lower())
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return list(dict.fromkeys(found))


def _app_candidates(item, resolver_name, depth, seen):
    out = []
    for ref in referenced_item_ids(fetch_item_data(item["id"])):
        out += _child_candidates(ref, resolver_name, depth, seen)
    return out


def _nested(fn, what):
    """Run one part of a map/app; a broken part is logged, not fatal."""
    try:
        return fn()
    except (
        Unobtainable,
        ArcGISItemError,
        FollowUrl,
        requests.RequestException,
        ValueError,
    ) as e:
        log.info("skipping %s: %s", what, e)
        return []


def _child_candidates(item_id, resolver_name, depth, seen):
    if item_id in seen or depth >= _MAX_DEPTH:
        return []
    return _nested(
        lambda: candidates_for_item(
            fetch_item(item_id), resolver_name, depth + 1, seen
        ),
        f"item {item_id}",
    )


def _dedupe(candidates):
    urls, out = set(), []
    for c in candidates:
        if c.url not in urls:
            urls.add(c.url)
            out.append(c)
    return out


def candidates_for_item(item: dict, resolver_name: str, depth: int = 0, seen=None):
    """Map item JSON to FileCandidates, fetching map/app/service JSON as needed."""
    item_type = item.get("type")
    item_id = item["id"]
    seen = set() if seen is None else seen
    seen.add(item_id)

    if item_type in _FILE_ITEM_TYPES:
        name = item.get("name") or ""
        file_type = _extension_for(name) or _FILE_ITEM_TYPES[item_type]
        return [
            FileCandidate(
                url=data_url(item_id), file_type=file_type, resolver=resolver_name
            )
        ]

    if item_type == "Document Link":
        target = item.get("url")
        if not target:
            raise Unresolvable(
                Outcome(
                    "no_files",
                    f"ArcGIS item {item_id}: Document Link has no URL",
                    None,
                    data_url(item_id),
                )
            )
        ext = _extension_for(target)
        if ext:
            return [FileCandidate(url=target, file_type=ext, resolver=resolver_name)]
        raise FollowUrl(target, "arcgis_document_link")

    if item_type in _SERVICE_ITEM_TYPES:
        return _service_candidates(item, resolver_name)

    if item_type in _MAP_ITEM_TYPES | _APP_ITEM_TYPES:
        expand = _map_candidates if item_type in _MAP_ITEM_TYPES else _app_candidates
        out = _dedupe(expand(item, resolver_name, depth, seen))
        if not out and depth == 0:
            raise Unresolvable(
                Outcome(
                    "webmap_only",
                    f"ArcGIS {item_type} {item_id} shows no exportable layers or files",
                    None,
                    _SHARING.format(id=item_id) + "?f=json",
                )
            )
        return out

    raise Unresolvable(
        Outcome(
            "no_files",
            f"ArcGIS item {item_id}: item type {item_type!r} has no downloadable files",
            None,
            _SHARING.format(id=item_id) + "?f=json",
        )
    )


class ArcGISItemResolver(Resolver):
    name = "arcgis_item"

    def matches(self, url: str) -> bool:
        return item_id_from_url(url) is not None or hub_slug_from_url(url) is not None

    def resolve(self, url: str):
        item_id = item_id_from_url(url)
        item = (
            fetch_item(item_id) if item_id else find_hub_item(*hub_slug_from_url(url))
        )
        yield from candidates_for_item(item, self.name)
