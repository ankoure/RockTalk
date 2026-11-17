"""Last-resort resolver: fetch an HTML page and harvest any file-ish links.

Emits one FileCandidate per outbound <a href> whose path ends in a
known data/document extension. These rows are tagged with
resolver='generic_html' so they can be audited separately from the
host-specific resolvers — expect noise (broken links, wrong files).

Never run this on shared catalog pages (see catalog_match): it would
attach every file on the page to every record that links it. The resolver
worker routes those to the catalog matcher instead.

When a page yields nothing, raises triage.Unresolvable with the reason
(HTTP error, WAF challenge, login wall, store page, robots.txt, ...) so
the worker can record it in page_status.
"""

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ngmdb.http import polite_session, robots_allowed
from ngmdb.resolvers.base import FileCandidate, Resolver
from ngmdb.resolvers.direct_file import _extension_for
from ngmdb.triage import (
    Outcome,
    Unresolvable,
    classify_http,
    classify_page_without_files,
    classify_url,
)


_TIMEOUT = (10, 60)
_MAX_BYTES = 5 * 1024 * 1024  # don't try to parse a 500 MB HTML payload


class GenericHtmlResolver(Resolver):
    name = "generic_html"

    def __init__(self, session=None):
        self.session = session or polite_session()

    def matches(self, url: str) -> bool:
        # Only applies to http(s) URLs that don't already look like a
        # direct file. The main dispatcher only reaches us when no
        # earlier resolver matched, so just guard on scheme here.
        scheme = urlparse(url).scheme.lower()
        return scheme in ("http", "https")

    def resolve(self, url: str):
        outcome = classify_url(url)
        if outcome:
            raise Unresolvable(outcome)
        if not robots_allowed(url):
            raise Unresolvable(Outcome("blocked", "robots.txt disallows our crawler", None, url))
        r = self.session.get(url, timeout=_TIMEOUT, stream=True, allow_redirects=True)
        try:
            body = r.raw.read(_MAX_BYTES, decode_content=True)
        finally:
            r.close()
        outcome = classify_http(r.url, r.status_code, r.headers, body)
        if outcome:
            raise Unresolvable(outcome)
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "html" not in ctype:
            raise Unresolvable(Outcome(
                "no_files",
                f"non-HTML response ({ctype or 'no content-type'}); extensionless download? (#8)",
                r.status_code, r.url,
            ))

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
        if not seen:
            raise Unresolvable(classify_page_without_files(url, r.url, body))
