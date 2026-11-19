"""Resolver for Wisconsin Geological and Natural History Survey catalog pages.

NGMDB links WGNHS publications in two shapes:

    https://wgnhs.wisc.edu/catalog/publication/<package>
    https://doi.org/10.54915/<suffix>   (redirects to .../publication/<package>/resource/<rid>)

The catalog is a CKAN site, so we skip the HTML and ask CKAN directly:
`/catalog/api/3/action/package_show?id=<package>` lists every resource
on the publication, each with a static `data.wgnhs.wisc.edu/pubshare/...`
URL. That covers the "GIS Data" resources that only appear on
`/resource/<x>dataset01` sub-pages in the HTML view.

From the resource list we keep:

- every dataset zip (`*-datasetNN*.zip`). These hold a GeMS file
  geodatabase plus `-open` CSV/shapefile exports, including
  `DescriptionOfMapUnits.csv`. When a package lists several versions of
  the same dataset (`IC66-dataset01.zip`, `IC66-dataset01-v2.zip`), only
  the newest is kept.
- every PDF (report, plates, supplements): for pre-GeMS publications the
  unit descriptions only exist in the PDF.
- any other resource whose URL has a known file extension.

Packages with no downloadable resources raise `WgnhsPublicationUnavailable`
with a reason, which the resolver worker logs.

robots.txt
----------
As of 2026-11-17 both hosts ask crawlers to stay out:

    wgnhs.wisc.edu/robots.txt       Disallow: /catalog/   Disallow: /pubshare/
    data.wgnhs.wisc.edu/robots.txt  Disallow: pubshare/*

So by default this resolver claims every WGNHS URL (catalog pages, WGNHS
DOIs, direct `pubshare` files) and raises `WgnhsPublicationUnavailable`
without touching the network. That keeps `generic_html` and
`direct_file` from fetching disallowed paths, and leaves a logged reason
for each record. Set `WGNHS_CRAWL_PERMITTED=1` only once WGNHS has
granted permission; the resolver then uses the CKAN API as described above.
"""

import os

import re
from urllib.parse import urlparse

import requests

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for


_DATA_HOSTS = {"data.wgnhs.wisc.edu"}
_CATALOG_HOSTS = {"wgnhs.wisc.edu", "www.wgnhs.wisc.edu", "wgnhs.uwex.edu", "www.wgnhs.uwex.edu"}
_DOI_HOSTS = {"doi.org", "dx.doi.org", "www.doi.org"}
# WGNHS's DataCite prefix.
_DOI_PREFIX = "/10.54915/"
_PACKAGE_RE = re.compile(r"/catalog/publication/([^/?#]+)", re.IGNORECASE)
_API = "https://wgnhs.wisc.edu/catalog/api/3/action/package_show"
_TIMEOUT = (10, 60)

# `IC66-dataset01-v2.zip` -> ("ic66-dataset01", 2); unversioned -> version 1.
_DATASET_RE = re.compile(r"^(.*?-dataset\d+)(?:[-_]v(\d+))?\.zip$", re.IGNORECASE)


ROBOTS_REASON = (
    "WGNHS robots.txt disallows /catalog/ and /pubshare/; "
    "set WGNHS_CRAWL_PERMITTED=1 once permission is granted"
)


class WgnhsPublicationUnavailable(Exception):
    """The publication has no downloadable resources, or we may not fetch them."""


def crawl_permitted() -> bool:
    return os.getenv("WGNHS_CRAWL_PERMITTED", "").strip().lower() in ("1", "true", "yes")


def package_id(url: str):
    """Return the CKAN package name from a catalog URL, or None."""
    m = _PACKAGE_RE.search(urlparse(url).path)
    return m.group(1) if m else None


def is_wgnhs_doi(url: str) -> bool:
    p = urlparse(url)
    return p.netloc.lower() in _DOI_HOSTS and p.path.startswith(_DOI_PREFIX)


def _basename(url):
    return urlparse(url).path.rsplit("/", 1)[-1]


def select_resources(resources):
    """Pick the downloadable resources out of a CKAN resource list.

    Returns (url, file_type) pairs in catalog order, with superseded
    dataset versions dropped and duplicate URLs collapsed.
    """
    usable = []
    for res in resources or []:
        url = (res.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            continue
        ext = _extension_for(url)
        if not ext:
            continue
        usable.append((url, ext))

    # Newest version per dataset stem.
    newest = {}
    for url, _ in usable:
        m = _DATASET_RE.match(_basename(url))
        if not m:
            continue
        stem, version = m.group(1).lower(), int(m.group(2) or 1)
        if stem not in newest or version > newest[stem][0]:
            newest[stem] = (version, url)
    keep_datasets = {url for _, url in newest.values()}

    chosen, seen = [], set()
    for url, ext in usable:
        if _DATASET_RE.match(_basename(url)) and url not in keep_datasets:
            continue
        if url in seen:
            continue
        seen.add(url)
        chosen.append((url, ext))
    return chosen


class WgnhsResolver(Resolver):
    name = "wgnhs"

    def __init__(self, permitted=None):
        # None: read WGNHS_CRAWL_PERMITTED at resolve time.
        self._permitted = permitted

    @property
    def permitted(self):
        return crawl_permitted() if self._permitted is None else self._permitted

    def matches(self, url: str) -> bool:
        if is_wgnhs_doi(url):
            return True
        host = urlparse(url).netloc.lower()
        if host in _DATA_HOSTS:
            # Direct pubshare links: claimed so direct_file doesn't fetch
            # them while robots.txt disallows it.
            return True
        return host in _CATALOG_HOSTS and package_id(url) is not None

    def _follow_doi(self, url):
        r = requests.head(url, allow_redirects=True, timeout=_TIMEOUT)
        if r.status_code >= 400:
            # Some DOI targets only answer GET.
            r = requests.get(url, allow_redirects=True, stream=True, timeout=_TIMEOUT)
            r.close()
        r.raise_for_status()
        return r.url

    def _package(self, pkg):
        r = requests.get(_API, params={"id": pkg}, timeout=_TIMEOUT)
        if r.status_code in (403, 404):
            return None, r.status_code
        r.raise_for_status()
        body = r.json()
        if not body.get("success"):
            return None, r.status_code
        return body.get("result") or {}, r.status_code

    def resolve(self, url: str):
        if not self.permitted:
            raise WgnhsPublicationUnavailable(f"{ROBOTS_REASON} ({url})")

        if urlparse(url).netloc.lower() in _DATA_HOSTS:
            ext = _extension_for(url)
            if not ext:
                raise WgnhsPublicationUnavailable(f"{url} is not a downloadable file")
            yield FileCandidate(url=url, file_type=ext, resolver=self.name)
            return

        target = self._follow_doi(url) if is_wgnhs_doi(url) else url
        pkg = package_id(target)
        if pkg is None:
            raise WgnhsPublicationUnavailable(f"{url} resolved to {target}, not a catalog publication")

        package, status = self._package(pkg)
        if package is None:
            raise WgnhsPublicationUnavailable(f"package {pkg} not found (package_show HTTP {status})")

        chosen = select_resources(package.get("resources"))
        if not chosen:
            n = len(package.get("resources") or [])
            raise WgnhsPublicationUnavailable(
                f"package {pkg} lists {n} resource(s), none downloadable"
            )

        for file_url, ext in chosen:
            yield FileCandidate(url=file_url, file_type=ext, resolver=self.name)
