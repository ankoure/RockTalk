"""Last-resort resolver: fetch an HTML page and harvest any file-ish links.

Emits one FileCandidate per outbound <a href> whose path ends in a
known data/document extension, or that matches a known extensionless
download endpoint (sniff.looks_like_download; file_type is then left
for the downloader to work out). Links to a form that emails the file
(sniff.email_only_reason) are emitted as skipped, with the reason, so
the downloader never stores the form page. These rows are tagged with
resolver='generic_html' so they can be audited separately from the
host-specific resolvers — expect noise (broken links, wrong files).

Never run this on shared pages: it would attach every file on the page to
every record that links it. resolve_links.py routes those to catalog
resolvers, or records them as `needs_catalog_match`.

When a page yields nothing, raises triage.Unresolvable with the reason
(HTTP error, WAF challenge, login wall, store page, robots.txt, ...) so
the worker can record it in page.resolve_status.
"""

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import file_type_for
from rocktalk.resolvers.http import TIMEOUT, robots_allowed, session
from rocktalk.resolvers.sniff import email_only_reason, looks_like_download
from rocktalk.triage import (
    Outcome,
    Unresolvable,
    classify_http,
    classify_page_without_files,
    classify_url,
)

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
        outcome = classify_url(url)
        if outcome:
            raise Unresolvable(outcome)
        if not robots_allowed(url):
            raise Unresolvable(
                Outcome("blocked", "robots.txt disallows our crawler", None, url)
            )
        r = session().get(url, timeout=TIMEOUT, stream=True, allow_redirects=True)
        try:
            body = r.raw.read(_MAX_BYTES, decode_content=True)
        finally:
            r.close()
        outcome = classify_http(r.url, r.status_code, r.headers, body)
        if outcome:
            raise Unresolvable(outcome)
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "html" not in ctype:
            raise Unresolvable(
                Outcome(
                    "no_files",
                    f"non-HTML response ({ctype or 'no content-type'}); extensionless download? (#8)",
                    r.status_code,
                    r.url,
                )
            )

        soup = BeautifulSoup(body, "html.parser")
        seen = set()
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith(("#", "mailto:", "javascript:")):
                continue
            abs_url = urljoin(r.url, href)
            file_type = file_type_for(abs_url)
            email_only = email_only_reason(abs_url)
            if not file_type and not email_only and not looks_like_download(abs_url):
                continue
            if abs_url in seen:
                continue
            seen.add(abs_url)
            candidate = FileCandidate(
                url=abs_url,
                file_type=file_type,
                resolver=self.name,
            )
            if email_only:
                candidate.status, candidate.reason = "skipped", email_only
            yield candidate
        if not seen:
            raise Unresolvable(classify_page_without_files(url, r.url, body))
