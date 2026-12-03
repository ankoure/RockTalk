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
with a reason (triage status `no_files`).

robots.txt
----------
As of 2026-11-17 (rechecked 2026-11-19) both hosts ask crawlers to stay out:

    wgnhs.wisc.edu/robots.txt       Disallow: /catalog/   Disallow: /pubshare/
    data.wgnhs.wisc.edu/robots.txt  Disallow: pubshare/*

(The data host's rule has no leading slash, so Python's robotparser
would let `/pubshare/...` through; the intent is plain, so we don't
rely on a live robots check here.)

So by default this resolver claims every WGNHS URL (catalog pages, WGNHS
DOIs, direct `pubshare` files) and refuses it without touching the
network, with triage status `blocked` and the host's robots.txt as
evidence (the #9 meaning of `blocked` includes "robots.txt disallows
us"). That keeps `generic_html` and `direct_file` from fetching
disallowed paths. Set `WGNHS_CRAWL_PERMITTED=1` only once WGNHS has
granted permission; the resolver then uses the CKAN API as described
above, sending the project's identifying User-Agent. docs/sources/wgnhs.md
has the steps to run after that.
"""

import os

import re
from urllib.parse import urlparse

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.resolvers.http import TIMEOUT, session
from rocktalk.triage import Outcome, Unresolvable


_DATA_HOSTS = {"data.wgnhs.wisc.edu"}
_CATALOG_HOSTS = {
    "wgnhs.wisc.edu",
    "www.wgnhs.wisc.edu",
    "wgnhs.uwex.edu",
    "www.wgnhs.uwex.edu",
}
_DOI_HOSTS = {"doi.org", "dx.doi.org", "www.doi.org"}
# WGNHS's DataCite prefix.
_DOI_PREFIX = "/10.54915/"
_PACKAGE_RE = re.compile(r"/catalog/publication/([^/?#]+)", re.IGNORECASE)
_API = "https://wgnhs.wisc.edu/catalog/api/3/action/package_show"

# `IC66-dataset01-v2.zip` -> ("ic66-dataset01", 2); unversioned -> version 1.
_DATASET_RE = re.compile(r"^(.*?-dataset\d+)(?:[-_]v(\d+))?\.zip$", re.IGNORECASE)


ROBOTS_REASON = (
    "WGNHS robots.txt disallows /catalog/ and /pubshare/; "
    "set WGNHS_CRAWL_PERMITTED=1 once permission is granted"
)


class WgnhsPublicationUnavailable(Exception):
    """The publication has no downloadable resources."""


def crawl_permitted() -> bool:
    return os.getenv("WGNHS_CRAWL_PERMITTED", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def robots_refusal(url: str) -> Unresolvable:
    """The `blocked` outcome for a WGNHS URL we may not fetch.

    Evidence is the robots.txt of the host we'd have to fetch: the data
    host for direct pubshare links, the catalog host otherwise (WGNHS
    DOIs redirect into /catalog/).
    """
    host = (
        "data.wgnhs.wisc.edu"
        if urlparse(url).netloc.lower() in _DATA_HOSTS
        else "wgnhs.wisc.edu"
    )
    return Unresolvable(
        Outcome("blocked", ROBOTS_REASON, None, f"https://{host}/robots.txt")
    )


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
        r = session().head(url, allow_redirects=True, timeout=TIMEOUT)
        if r.status_code >= 400:
            # Some DOI targets only answer GET.
            r = session().get(url, allow_redirects=True, stream=True, timeout=TIMEOUT)
            r.close()
        r.raise_for_status()
        return r.url

    def _package(self, pkg):
        r = session().get(_API, params={"id": pkg}, timeout=TIMEOUT)
        if r.status_code in (403, 404):
            return None, r.status_code
        r.raise_for_status()
        body = r.json()
        if not body.get("success"):
            return None, r.status_code
        return body.get("result") or {}, r.status_code

    def resolve(self, url: str):
        if not self.permitted:
            raise robots_refusal(url)

        if urlparse(url).netloc.lower() in _DATA_HOSTS:
            ext = _extension_for(url)
            if not ext:
                raise WgnhsPublicationUnavailable(f"{url} is not a downloadable file")
            yield FileCandidate(url=url, file_type=ext, resolver=self.name)
            return

        target = self._follow_doi(url) if is_wgnhs_doi(url) else url
        pkg = package_id(target)
        if pkg is None:
            raise WgnhsPublicationUnavailable(
                f"{url} resolved to {target}, not a catalog publication"
            )

        package, status = self._package(pkg)
        if package is None:
            raise WgnhsPublicationUnavailable(
                f"package {pkg} not found (package_show HTTP {status})"
            )

        chosen = select_resources(package.get("resources"))
        if not chosen:
            n = len(package.get("resources") or [])
            raise WgnhsPublicationUnavailable(
                f"package {pkg} lists {n} resource(s), none downloadable"
            )

        for file_url, ext in chosen:
            yield FileCandidate(url=file_url, file_type=ext, resolver=self.name)
