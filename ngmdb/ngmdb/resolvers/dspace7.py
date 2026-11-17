"""Resolver for DSpace 7 repositories (replaces the AZGS HTML resolver).

DSpace 7 serves an Angular shell with no server-side file list, so the
landing page is useless; the REST API has everything:

    /server/api/pid/find?id=hdl:<handle>         → item (via redirect)
    /server/api/core/items/<uuid>                 → item
    /server/api/core/items/<uuid>/bundles?embed=bitstreams
                                                  → bundles + bitstreams

We keep the ORIGINAL bundle (the deposited files) and the TEXT bundle
(extracted full text, for unit descriptions, #5). THUMBNAIL, LICENSE
etc. are skipped.

Landing URL forms handled:
    /handle/<prefix>/<suffix>
    /items/<uuid>
    /entities/<type>/<uuid>
    /bitstreams/<uuid>/download, /server/api/core/bitstreams/<uuid>/content
    any path ending in a known file extension (e.g. DSpace 6 /bitstream/…)
"""

import re
from urllib.parse import urlparse

from ngmdb.resolvers.base import FileCandidate, Resolver
from ngmdb.resolvers.direct_file import _extension_for, file_type_for
from ngmdb.resolvers.http import TIMEOUT, session


DSPACE7_HOSTS = (
    "repository.arizona.edu",  # AZGS
    "conservancy.umn.edu",  # MGS-MN
    "scholarworks.umass.edu",  # MA State Geologist
)

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_HANDLE_RE = re.compile(r"/handle/(\d[\d.]*/[^/?#]+)")
_ITEM_RE = re.compile(rf"/(?:items|entities/[^/]+)/({_UUID})", re.IGNORECASE)
_BITSTREAM_RE = re.compile(
    rf"/(?:bitstreams/({_UUID})/download|server/api/core/bitstreams/({_UUID})/content)",
    re.IGNORECASE,
)

KEEP_BUNDLES = {"ORIGINAL": None, "TEXT": "text"}  # bundle → forced file_type
_PAGE_SIZE = 200


def _file_type(name: str):
    if not name:
        return None
    ft = file_type_for(name)
    if ft:
        return ft
    return name.rsplit(".", 1)[-1].lower()[:32] if "." in name else None


class DSpace7Resolver(Resolver):
    name = "dspace7"

    def matches(self, url: str) -> bool:
        host = urlparse(url).netloc.lower()
        return any(host == h or host.endswith("." + h) for h in DSPACE7_HOSTS)

    def _get_json(self, url, **params):
        r = session().get(url, params=params or None, timeout=TIMEOUT)
        r.raise_for_status()
        return r.json()

    def _item(self, api: str, url: str):
        path = urlparse(url).path
        m = _ITEM_RE.search(path)
        if m:
            return self._get_json(f"{api}/core/items/{m.group(1)}")
        m = _HANDLE_RE.search(path)
        if m:
            return self._get_json(f"{api}/pid/find", id=f"hdl:{m.group(1)}")
        return None

    def _bitstreams(self, bundle):
        page = bundle.get("_embedded", {}).get("bitstreams") or {}
        yield from page.get("_embedded", {}).get("bitstreams") or []
        total_pages = (page.get("page") or {}).get("totalPages") or 1
        href = (bundle.get("_links", {}).get("bitstreams") or {}).get("href")
        for n in range(1, total_pages):
            data = self._get_json(href, page=n, size=_PAGE_SIZE)
            yield from data.get("_embedded", {}).get("bitstreams") or []

    def resolve(self, url: str):
        p = urlparse(url)
        api = f"https://{p.netloc}/server/api"

        m = _BITSTREAM_RE.search(p.path)
        if m:
            uuid = m.group(1) or m.group(2)
            yield FileCandidate(
                url=f"{api}/core/bitstreams/{uuid}/content",
                resolver=self.name,
            )
            return
        if _extension_for(url):
            yield FileCandidate(url=url, file_type=file_type_for(url), resolver=self.name)
            return

        item = self._item(api, url)
        if not item:
            return
        data = self._get_json(
            f"{api}/core/items/{item['uuid']}/bundles",
            embed="bitstreams",
            **{"embed.size": f"bitstreams={_PAGE_SIZE}", "size": 50},
        )
        for bundle in data.get("_embedded", {}).get("bundles") or []:
            bname = bundle.get("name")
            if bname not in KEEP_BUNDLES:
                continue
            for bs in self._bitstreams(bundle):
                href = (bs.get("_links", {}).get("content") or {}).get("href")
                if not href:
                    href = f"{api}/core/bitstreams/{bs['uuid']}/content"
                yield FileCandidate(
                    url=href,
                    file_type=KEEP_BUNDLES[bname] or _file_type(bs.get("name")),
                    resolver=self.name,
                )
