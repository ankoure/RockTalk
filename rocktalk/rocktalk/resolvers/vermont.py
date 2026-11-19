"""Resolver for Vermont Geological Survey landing pages (issue #30).

VGS files (`anrmaps.vermont.gov/websites/geology/*.zip`,
`anrweb.vt.gov/PubDocs/DEC/GEO/...pdf`, `dec.vermont.gov/sites/dec/files/
geo/...pdf`) end in an extension, so `direct_file` handles them; this
resolver only matches VGS pages without one.

- Shared catalog pages (the Open File Report list and the anrmaps
  directory index) raise `NeedsCatalogMatch`. `generic_html` would
  otherwise attach every file on them (about 400 on the OFR page, 60
  zips on the index) to every record that links them. The per-record
  match lives in `catalog_match/vermont.py`, to be wired in by #9.
- Other dec.vermont.gov pages (`groundwater/town-gw/<town>`) are
  per-publication. We harvest the PDFs and zips in the page body only,
  so site navigation and footer links are left out.
"""

from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.settings import USER_AGENT


_HOSTS = ("dec.vermont.gov", "anrmaps.vermont.gov", "anrweb.vt.gov")
_TIMEOUT = (10, 60)
_SHARED_PATHS = (
    "/geological-survey/publications-gis/open-file-reports",
    "/geological-survey/publication-gis/ofr",
    "/websites/geology",
)


class NeedsCatalogMatch(Exception):
    """The URL is a catalog shared by many records; match per record instead."""


def _host(url):
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def is_shared_catalog(url):
    return urlparse(url).path.rstrip("/").lower() in _SHARED_PATHS


def harvest_body_files(html, base_url):
    """(url, ext) for each file linked from the page body, in order."""
    soup = BeautifulSoup(html, "html.parser")
    # Drupal layout-builder pages split the body over several blocks.
    bodies = soup.find_all("div", class_="field--name-body") or [soup.find("main") or soup]
    seen = []
    for a in (a for body in bodies for a in body.find_all("a", href=True)):
        url = urljoin(base_url, a["href"].strip())
        ext = _extension_for(url)
        if ext and url not in {u for u, _ in seen}:
            seen.append((url, ext))
    return seen


class VermontResolver(Resolver):
    name = "vermont"

    def matches(self, url):
        p = urlparse(url)
        return p.scheme in ("http", "https") and _host(url) in _HOSTS and _extension_for(url) is None

    def resolve(self, url):
        if is_shared_catalog(url):
            raise NeedsCatalogMatch(f"shared VGS catalog page, match per record (#9): {url}")
        r = requests.get(url, timeout=_TIMEOUT, headers={"User-Agent": USER_AGENT})
        r.raise_for_status()
        for file_url, ext in harvest_body_files(r.text, r.url):
            yield FileCandidate(url=file_url, file_type=ext, resolver=self.name)
