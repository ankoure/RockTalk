"""Last-resort resolver: fetch an HTML page and harvest any file-ish links.

Emits one FileCandidate per outbound <a href> whose path ends in a
known data/document extension. These rows are tagged with
resolver='generic_html' so they can be audited separately from the
host-specific resolvers — expect noise (broken links, wrong files).
"""

from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from ngmdb.resolvers.base import FileCandidate, Resolver
from ngmdb.resolvers.direct_file import _extension_for


_TIMEOUT = (10, 60)
_MAX_BYTES = 5 * 1024 * 1024  # don't try to parse a 500 MB HTML payload


class GenericHtmlResolver(Resolver):
    name = "generic_html"

    def matches(self, url: str) -> bool:
        # Only applies to http(s) URLs that don't already look like a
        # direct file. The main dispatcher only reaches us when no
        # earlier resolver matched, so just guard on scheme here.
        scheme = urlparse(url).scheme.lower()
        return scheme in ("http", "https")

    def resolve(self, url: str):
        r = requests.get(url, timeout=_TIMEOUT, stream=True, allow_redirects=True)
        r.raise_for_status()
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "html" not in ctype:
            return
        body = r.raw.read(_MAX_BYTES, decode_content=True)
        r.close()

        soup = BeautifulSoup(body, "html.parser")
        seen = set()
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith(("#", "mailto:", "javascript:")):
                continue
            abs_url = urljoin(r.url, href)
            ext = _extension_for(abs_url)
            if not ext:
                continue
            if abs_url in seen:
                continue
            seen.add(abs_url)
            yield FileCandidate(
                url=abs_url,
                file_type=ext,
                resolver=self.name,
            )
