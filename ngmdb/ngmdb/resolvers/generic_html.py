"""Last-resort resolver: fetch an HTML page and harvest any file-ish links.

Emits one FileCandidate per outbound <a href> whose path ends in a
known data/document extension, or that matches a known extensionless
download endpoint (sniff.looks_like_download; file_type is then left
for the downloader to work out). These rows are tagged with
resolver='generic_html' so they can be audited separately from the
host-specific resolvers — expect noise (broken links, wrong files).
"""

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ngmdb.resolvers.base import FileCandidate, Resolver
from ngmdb.resolvers.direct_file import file_type_for
from ngmdb.resolvers.http import TIMEOUT, session
from ngmdb.resolvers.sniff import looks_like_download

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
        r = session().get(url, timeout=TIMEOUT, stream=True, allow_redirects=True)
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
            file_type = file_type_for(abs_url)
            if not file_type and not looks_like_download(abs_url):
                continue
            if abs_url in seen:
                continue
            seen.add(abs_url)
            yield FileCandidate(
                url=abs_url,
                file_type=file_type,
                resolver=self.name,
            )
