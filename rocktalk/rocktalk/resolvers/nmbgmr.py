"""Resolver for New Mexico Bureau of Geology and Mineral Resources pages.

NGMDB links NMBGMR publications as landing pages on geoinfo.nmt.edu:

    /publications/maps/geologic/ofgm/details.cfml?volume=268   (OF-GM)
    /publications/maps/geologic/gm/36/                          (GM)
    /publications/openfile/details.cfml?volume=52               (OFR)
    /publications/monographs/bulletins/100/                     (Bulletin)

Every page lists its files in a single `<table class="DirTable">` under a
"Downloads" heading: the map PDF, often a report PDF, and in a "GISdata:"
subsection an ArcGIS map package (`.mpk`, a 7-zip archive holding a file
geodatabase) plus sometimes `GeMSVariationReadMe.txt`. The files sit in
the publication's own downloads folder, but the folder layout differs by
series (open-file reports are bucketed: `openfile/downloads/0-99/52/`), so
we read the table instead of guessing paths.

Outside the table, every map page links a site-wide
`downloads/FGDCFonts/FGDCGeoSymFONTS.zip`, along with thumbnails and site
navigation. We skip those. The font zip is the same file for every record
and `filereference.url` is unique, so it would end up attached to just one
arbitrary page.

A page with no downloadable files raises `NmbgmrNoDownloads` with a
reason, which the resolver worker logs.
"""

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.resolvers.http import TIMEOUT, session


_HOSTS = ("geoinfo.nmt.edu",)

# ArcGIS packages aren't in direct_file's list; check them first.
_PACKAGE_EXTENSIONS = ("mpk", "mpkx", "lpk", "lpkx", "gpk", "ppkx")

# Path segments that never hold publication data.
_SKIP_SEGMENTS = ("/fgdcfonts/", "/thumbnails/")


class NmbgmrNoDownloads(Exception):
    """The landing page lists no downloadable publication files."""


def file_type(url):
    path = urlparse(url).path.lower()
    ext = path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
    if ext in _PACKAGE_EXTENSIONS:
        return ext
    return _extension_for(url)


def _keep(url):
    path = urlparse(url).path.lower()
    if "/downloads/" not in path:
        return False
    if any(seg in path for seg in _SKIP_SEGMENTS):
        return False
    return file_type(url) is not None


def extract_downloads(html, base_url):
    """Return absolute URLs of the publication files listed on the page.

    Reads the `DirTable` downloads table. If the page has no such table,
    it falls back to any `/downloads/` link on the page, with the same
    filtering.
    """
    soup = BeautifulSoup(html, "html.parser")
    tables = soup.select("table.DirTable")
    anchors = [a for t in tables for a in t.find_all("a", href=True)]
    if not anchors:
        anchors = soup.find_all("a", href=True)

    out = []
    for a in anchors:
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        url = urljoin(base_url, href)
        if urlparse(url).netloc.lower() not in _HOSTS:
            continue
        if _keep(url) and url not in out:
            out.append(url)
    return out


class NmbgmrResolver(Resolver):
    name = "nmbgmr"

    def matches(self, url: str) -> bool:
        p = urlparse(url)
        return (
            p.netloc.lower() in _HOSTS
            and p.path.lower().startswith("/publications/")
            and _extension_for(url) is None
        )

    def resolve(self, url: str):
        r = session().get(url, timeout=TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        urls = extract_downloads(r.text, r.url)
        if not urls:
            raise NmbgmrNoDownloads(f"no downloads listed on {r.url}")
        for u in urls:
            yield FileCandidate(url=u, file_type=file_type(u), resolver=self.name)
