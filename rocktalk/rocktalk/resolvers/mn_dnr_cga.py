"""Minnesota DNR County Geologic Atlas, Part B (issue #43).

NGMDB's three MN DNR records (County Atlas Series C-11, C-14, C-15
[Part B]: Mower, Wabasha, Pope) all link one index page:

    https://www.dnr.state.mn.us/waters/groundwater_section/mapping/county-geo-atlas.html

Part B is the DNR's hydrogeology volume (Part A, the geology, is the
Minnesota Geological Survey's and lives in the UMN Conservancy). These
records are in scope for now, like Indiana DNR (#21); their map units are
hydrostratigraphic (#3).

The page has one `<h3>Mower, C-11</h3>` per county, followed by a `<ul>`
whose "Part B Groundwater/Hydrogeology" item holds a nested list:

    Plate 7 - Bedrock hydrogeology            .../c11_mower/pdf_files/plate07.pdf
    ...
    Technical Appendix - ...                  .../pdf_files/mower_techapp.pdf
    GIS files                                 .../c11_mower/c11b_met.html

The "GIS files" link is an FGDC metadata page whose download section
links the shapefile zip (`c11b_shape.zip`); it is fetched for matched
counties only. Those pages are UTF-16 (with a BOM, no charset header).

`MnDnrCgaCatalogResolver` matches records by atlas number (series
"County Atlas Series C-11 [Part B]"), checking the county name in the
title. Records that aren't Part B are left unmatched.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate
from rocktalk.resolvers.catalog import CatalogMatch, CatalogResolver, CatalogResult
from rocktalk.resolvers.direct_file import file_type_for
from rocktalk.resolvers.http import TIMEOUT, session


CATALOG = "mn_dnr_cga"
CATALOG_URL = "https://www.dnr.state.mn.us/waters/groundwater_section/mapping/county-geo-atlas.html"

_PATH_RE = re.compile(
    r"^/waters/groundwater_section/mapping/county-geo-atlas\.html$", re.I
)
_HEADING_RE = re.compile(r"^(?P<county>.+?),\s*C-(?P<num>\d+)\s*$")
_SERIES_RE = re.compile(r"\bC-(\d+)\b", re.I)
_PART_B_RE = re.compile(r"\[?\bpart\s+b\b", re.I)
_TITLE_COUNTY_RE = re.compile(r"atlas of (.+?) county", re.I)


def is_catalog_url(url) -> bool:
    p = urlparse(url)
    host = (p.hostname or "").lower()
    return (
        host in ("www.dnr.state.mn.us", "dnr.state.mn.us")
        and _PATH_RE.match(p.path) is not None
    )


def _county_key(name):
    return re.sub(r"[^a-z]", "", (name or "").lower().replace("saint", "st"))


@dataclass
class AtlasEntry:
    number: int
    county: str
    pdfs: list = field(default_factory=list)  # [(label, url)]
    gis_page: str | None = None

    @property
    def key(self):
        return f"C-{self.number}B"


def parse_catalog(html, base_url=CATALOG_URL):
    """Index page -> {atlas number: AtlasEntry} for counties with a Part B file list."""
    soup = BeautifulSoup(html, "html.parser")
    out = {}
    for h3 in soup.find_all("h3"):
        m = _HEADING_RE.match(h3.get_text(" ", strip=True))
        if not m:
            continue
        ul = h3.find_next_sibling()
        if ul is None or ul.name != "ul":
            continue
        entry = AtlasEntry(int(m.group("num")), m.group("county").strip())
        for li in ul.find_all("li", recursive=False):
            if not li.get_text(" ", strip=True).lower().startswith("part b"):
                continue
            for a in li.select("ul a[href]"):
                label = a.get_text(" ", strip=True)
                url = urljoin(base_url, a["href"].strip())
                if label.lower().startswith("gis"):
                    entry.gis_page = url
                elif file_type_for(url):
                    entry.pdfs.append((label, url))
        if entry.pdfs or entry.gis_page:
            out[entry.number] = entry
    return out


def parse_gis_page(html, base_url):
    """Data zips linked from a Part B FGDC metadata page."""
    soup = BeautifulSoup(html, "html.parser")
    urls = []
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"].strip())
        if file_type_for(url) == "zip" and url not in urls:
            urls.append(url)
    return urls


def _get(url):
    """(body bytes, final url). Bytes, so BeautifulSoup can sniff the
    encoding: the metadata pages are UTF-16 with a BOM and no charset."""
    r = session().get(url, timeout=TIMEOUT)
    r.raise_for_status()
    return r.content, r.url or url


def fetch_catalog():
    html, url = _get(CATALOG_URL)
    return parse_catalog(html, url)


def fetch_gis_zips(gis_page):
    html, url = _get(gis_page)
    return parse_gis_page(html, url)


def match_record(series, title, catalog):
    """(entry or None, reason)."""
    text = f"{series or ''} {title or ''}"
    if not _PART_B_RE.search(text):
        return None, f"not a Part B (hydrogeology) record: {series!r}"
    m = _SERIES_RE.search(series or "")
    if not m:
        return None, f"no County Atlas number (C-NN) in series {series!r}"
    entry = catalog.get(int(m.group(1)))
    if entry is None:
        return None, f"C-{m.group(1)} Part B has no file list on the county atlas page"
    tm = _TITLE_COUNTY_RE.search(title or "")
    if tm and _county_key(tm.group(1)) != _county_key(entry.county):
        return (
            None,
            f"title county {tm.group(1)!r} disagrees with C-{entry.number} ({entry.county})",
        )
    return entry, None


class MnDnrCgaCatalogResolver(CatalogResolver):
    name = CATALOG

    def __init__(self, fetch=fetch_catalog, fetch_gis=fetch_gis_zips):
        self._fetch = fetch
        self._fetch_gis = fetch_gis
        self._catalog = None

    def matches(self, url: str) -> bool:
        return is_catalog_url(url)

    def catalog(self):
        if self._catalog is None:
            self._catalog = self._fetch()
        return self._catalog

    def candidates(self, entry):
        urls = self._fetch_gis(entry.gis_page) if entry.gis_page else []
        urls += [u for _label, u in entry.pdfs]
        seen, out = set(), []
        for url in urls:
            if url not in seen:
                seen.add(url)
                out.append(
                    FileCandidate(
                        url=url,
                        file_type=file_type_for(url),
                        resolver=CATALOG,
                        catalog_key=entry.key,
                    )
                )
        return out

    def resolve_catalog(self, url, seeds) -> CatalogResult:
        catalog = self.catalog()
        matches, candidates, done = [], [], set()
        for seed in seeds:
            entry, reason = match_record(seed.series, seed.title, catalog)
            if entry is None:
                matches.append(CatalogMatch(seed.seed_page_id, None, reason=reason))
                continue
            matches.append(
                CatalogMatch(seed.seed_page_id, entry.key, method="atlas_number")
            )
            if entry.key not in done:
                done.add(entry.key)
                candidates.extend(self.candidates(entry))
        return CatalogResult(matches=matches, candidates=candidates)
