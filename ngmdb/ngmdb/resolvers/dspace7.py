"""Resolver for DSpace 7 repositories (AZGS, UMN Conservancy, UMass ScholarWorks).

DSpace 7 serves an Angular shell (`<ds-app></ds-app>`) with no files in
the HTML, so we use its REST API under `/server/api` instead:

1. Find the item:
   - `/handle/<prefix>/<suffix>`: `pid/find?id=hdl:<handle>` redirects to
     `core/items/<uuid>`.
   - `/items/<uuid>` or `/entities/<type>/<uuid>`: `core/items/<uuid>`.
2. `core/items/<uuid>/bundles` lists the bundles. We keep:
   - `ORIGINAL`: the deposited files (AZGS ships `ncgmp09.zip` here,
     plus shapefile/KMZ zips and plate/report PDFs).
   - `TEXT`: DSpace's extracted `*.pdf.txt`, a free text layer for unit
     descriptions when no database is attached.
   `THUMBNAIL`, `LICENSE` and the rest are dropped.
3. `core/bundles/<uuid>/bitstreams` pages through each kept bundle. Each
   bitstream's `_links.content.href` (`core/bitstreams/<uuid>/content`) is
   the download URL. It has no extension, but DSpace sends
   `Content-Disposition: filename=...`, which the download worker uses.

hdl.handle.net links reach this resolver through `follow_handle`.

Unknown handles (404), withdrawn items, and items with nothing in the
kept bundles raise `DSpaceItemUnavailable` with a reason.
"""

import re
from urllib.parse import urlparse

import requests

from ngmdb.resolvers.base import FileCandidate, Resolver


# Hosts known to run DSpace 7. Matching on host keeps the resolver from
# claiming arbitrary `/handle/` URLs on DSpace 6 or other software.
DSPACE7_HOSTS = {
    "repository.arizona.edu",  # Arizona Geological Survey (handle prefix 10150)
    "conservancy.umn.edu",  # Minnesota Geological Survey (11299)
    "scholarworks.umass.edu",  # Massachusetts State Geologist
}

# Bundles to download, in output order.
KEEP_BUNDLES = ("ORIGINAL", "TEXT")

_HANDLE_RE = re.compile(r"/handle/(\d+(?:\.\d+)*/[^/?#]+)")
_UUID_RE = re.compile(
    r"/(?:items|entities/[^/]+)/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE,
)
_TIMEOUT = (10, 60)
_PAGE_SIZE = 100


class DSpaceItemUnavailable(Exception):
    """The item can't be found or has no downloadable files."""


def _extension_of(name):
    if not name or "." not in name:
        return None
    return name.rsplit(".", 1)[-1].lower()[:32]


def parse_item_ref(url: str):
    """Return ("handle", "10150/630944") or ("uuid", "<uuid>"), else None."""
    path = urlparse(url).path
    m = _HANDLE_RE.search(path)
    if m:
        return "handle", m.group(1)
    m = _UUID_RE.search(path)
    if m:
        return "uuid", m.group(1).lower()
    return None


def api_base(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme or 'https'}://{p.netloc}/server/api"


def select_bitstreams(bundles):
    """Pick downloadable bitstreams from {bundle name: [bitstream dicts]}.

    Returns bitstream dicts in KEEP_BUNDLES order, then DSpace's order
    within each bundle. Bitstreams without a content link are dropped.
    """
    chosen = []
    for bundle in KEEP_BUNDLES:
        for bs in bundles.get(bundle) or []:
            href = ((bs.get("_links") or {}).get("content") or {}).get("href")
            if href:
                chosen.append(bs)
    return chosen


class DSpace7Resolver(Resolver):
    name = "dspace7"

    def __init__(self, hosts=None):
        self.hosts = {h.lower() for h in (hosts or DSPACE7_HOSTS)}

    def matches(self, url: str) -> bool:
        host = urlparse(url).netloc.lower()
        return host in self.hosts and parse_item_ref(url) is not None

    def _get_json(self, url, **params):
        r = requests.get(url, params=params or None, timeout=_TIMEOUT, allow_redirects=True)
        if r.status_code in (401, 403, 404):
            return None, r.status_code
        r.raise_for_status()
        return r.json(), r.status_code

    def _item(self, base, kind, ref):
        if kind == "handle":
            return self._get_json(f"{base}/pid/find", id=f"hdl:{ref}")
        return self._get_json(f"{base}/core/items/{ref}")

    def _paged(self, url, key):
        """Yield `_embedded[key]` entries, following `_links.next`."""
        params = {"size": _PAGE_SIZE}
        while url:
            data, _ = self._get_json(url, **params)
            if not data:
                return
            yield from (data.get("_embedded") or {}).get(key) or []
            url = ((data.get("_links") or {}).get("next") or {}).get("href")
            params = {}  # the next link carries its own query string

    def resolve(self, url: str):
        parsed = parse_item_ref(url)
        if parsed is None:
            return
        kind, ref = parsed
        base = api_base(url)

        item, status = self._item(base, kind, ref)
        if not item:
            raise DSpaceItemUnavailable(f"{kind} {ref} not found (HTTP {status})")
        if item.get("withdrawn"):
            raise DSpaceItemUnavailable(f"item {item.get('uuid')} is withdrawn")

        bundles_href = (item.get("_links") or {}).get("bundles", {}).get("href")
        if not bundles_href:
            bundles_href = f"{base}/core/items/{item['uuid']}/bundles"

        bundles = {}
        for b in self._paged(bundles_href, "bundles"):
            name = b.get("name")
            if name not in KEEP_BUNDLES:
                continue
            bs_href = (b.get("_links") or {}).get("bitstreams", {}).get("href")
            if bs_href:
                bundles.setdefault(name, []).extend(self._paged(bs_href, "bitstreams"))

        chosen = select_bitstreams(bundles)
        if not chosen:
            raise DSpaceItemUnavailable(
                f"item {item.get('uuid')} has no files in {'/'.join(KEEP_BUNDLES)}"
            )

        for bs in chosen:
            yield FileCandidate(
                url=bs["_links"]["content"]["href"],
                file_type=_extension_of(bs.get("name")),
                resolver=self.name,
            )
