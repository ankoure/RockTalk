"""Resolver for Arizona Geological Survey repository item pages.

Replaces the old standalone azgs_spider. The landing page lives at
`repository.arizona.edu/items/...` (often reached via an hdl.handle.net
redirect) and exposes a `<div class="file-list">` of attached files
with Download links. We reuse the existing BeautifulSoup parser.
"""

from urllib.parse import urljoin, urlparse

import requests

from ngmdb.parsers.azgs import extract_azgs_metadata
from ngmdb.resolvers.base import FileCandidate, Resolver


_TIMEOUT = (10, 60)


class AZGSResolver(Resolver):
    name = "azgs"

    def matches(self, url: str) -> bool:
        return urlparse(url).netloc.lower().endswith("repository.arizona.edu")

    def resolve(self, url: str):
        r = requests.get(url, timeout=_TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        meta = extract_azgs_metadata(r.text)
        for ds in meta.get("datasets") or []:
            href = ds.get("download")
            if not href:
                continue
            download_url = urljoin(r.url, href)
            ext = (ds.get("format") or "").strip().lower() or None
            yield FileCandidate(
                url=download_url,
                file_type=ext,
                resolver=self.name,
            )
