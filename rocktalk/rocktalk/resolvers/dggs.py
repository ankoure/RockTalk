"""Resolver for Alaska Division of Geological & Geophysical Surveys pages.

NGMDB links DGGS publications three ways, all ending at one publication
page:

    https://dggs.alaska.gov/pubs/id/<id>
    https://dggs.alaska.gov/pubs/pubs?reqtype=citation&ID=<id>
    https://doi.org/10.14509/<id>   (302 -> /pubs/id/<id>)

The page's "Publication Products" section has:

- a `table.pubs-data-download` with one row per data zip
  (`/webpubs/data/*.zip`) and a "Data File Format" column;
- report text and plates as `//dggs.alaska.gov/webpubs/dggs/<series>/
  {text,oversized}/*.pdf`;
- sometimes a pointer to another page: "This publication has been
  superseded by <a>" or "This publication is part of a larger work.
  Please see <a>".

Most mapped publications from about 2010 on ship the same GeMS database
three or four times: `*_ak_gems*` (AK-extended), the federal GeMS gdb
(`*_fed_gems*`, `*_gems_db*`, or just `*_gems.zip`), `*_gems_shp*` /
`*_gems_shapefile*`, and sometimes `*_gems_geopackage`. We keep one,
preferring federal GeMS gdb > geopackage > shapefile > AK GeMS.

Pages without GeMS keep their vector data (format Shapefile, Vector data
or Database files). We skip rasters, LAS point clouds, images, hypack and
tabular files (lidar/photogrammetry RDFs run to tens of GB) and numbered
data supplements (`pr123_E5_*`, `*_Appendix_*`). A page with more than
`_MAX_DATA_FILES` vector zips is a data catalog (DDS 21 lists 94 tsunami
shapefiles), not a map, so we take its PDFs only.

If a page has no usable data but points elsewhere (superseded, or part of
a larger work), we follow that link once. A page that yields nothing at
all raises `DggsNoFiles` with a reason.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.resolvers.http import session


_TIMEOUT = (10, 60)
_DGGS_HOSTS = {"dggs.alaska.gov", "www.dggs.alaska.gov"}
_DOI_HOSTS = {"doi.org", "dx.doi.org"}
_DOI_PREFIX = "/10.14509/"

_MAX_DATA_FILES = 10

_VECTOR_FORMATS = {"shapefile", "vector data", "database files"}
_SUPPLEMENT_RE = re.compile(r"_e\d+_|appendix", re.IGNORECASE)
_PDF_PATH_RE = re.compile(r"^/webpubs/dggs/[^/]+/(text|oversized)/[^/]+\.pdf$", re.IGNORECASE)

# GeMS variant ranks; lower wins.
_GEMS_FED, _GEMS_GPKG, _GEMS_SHP, _GEMS_AK = range(4)


class DggsNoFiles(Exception):
    """The publication page lists nothing we can download."""


@dataclass
class DataProduct:
    url: str
    format: str = ""


@dataclass
class PublicationPage:
    url: str
    data: list = field(default_factory=list)  # [DataProduct]
    pdfs: list = field(default_factory=list)  # [url]
    see_also: str | None = None  # superseded-by / larger-work page
    see_also_reason: str | None = None  # "superseded" | "larger work"


def _basename(url):
    return urlparse(url).path.rsplit("/", 1)[-1].lower()


def parse_publication(html, base_url):
    soup = BeautifulSoup(html, "html.parser")
    page = PublicationPage(url=base_url)

    seen = set()
    for table in soup.select("table.pubs-data-download"):
        for tr in table.find_all("tr"):
            tds = tr.find_all("td")
            if not tds:
                continue
            a = tds[0].find("a", href=True)
            if not a:
                continue
            url = urljoin(base_url, a["href"].strip())
            if url in seen or _extension_for(url) is None:
                continue
            seen.add(url)
            fmt = tds[1].get_text(" ", strip=True) if len(tds) > 1 else ""
            page.data.append(DataProduct(url=url, format=fmt))

    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"].strip())
        parsed = urlparse(url)
        if parsed.netloc.lower() in _DGGS_HOSTS and _PDF_PATH_RE.match(parsed.path):
            if url not in seen:
                seen.add(url)
                page.pdfs.append(url)

    for strong in soup.find_all("strong"):
        text = strong.get_text(" ", strip=True).lower()
        if "superseded by" in text:
            reason = "superseded"
        elif "part of a larger work" in text:
            reason = "larger work"
        else:
            continue
        a = strong.find("a", href=True)
        if a:
            page.see_also = urljoin(base_url, a["href"].strip())
            page.see_also_reason = reason
            break

    return page


def gems_variant(name):
    """Rank a GeMS zip name, or None if it isn't a GeMS product."""
    name = name.lower()
    if "gems" not in name:
        return None
    if re.search(r"(^|_)ak_gems", name):
        return _GEMS_AK
    if "shp" in name or "shapefile" in name:
        return _GEMS_SHP
    if "geopackage" in name or "gpkg" in name:
        return _GEMS_GPKG
    return _GEMS_FED


def select_data(products):
    """Pick the data zips worth downloading. Returns (chosen, note)."""
    products = [p for p in products if not _SUPPLEMENT_RE.search(_basename(p.url))]

    ranked = [(gems_variant(_basename(p.url)), p) for p in products]
    ranked = [(r, p) for r, p in ranked if r is not None]
    if ranked:
        best = min(r for r, _ in ranked)
        # Keep the first of the best rank; pages list each variant once.
        return [next(p for r, p in ranked if r == best)], None

    vector = [p for p in products if p.format.strip().lower() in _VECTOR_FORMATS]
    if len(vector) > _MAX_DATA_FILES:
        return [], f"{len(vector)} vector data files (data catalog, not a map)"
    if not vector and products:
        formats = sorted({p.format or "?" for p in products})
        return [], f"only non-vector data ({', '.join(formats)})"
    return vector, None


def _candidates(page):
    data, note = select_data(page.data)
    return [p.url for p in data] + page.pdfs, note


class DggsResolver(Resolver):
    name = "dggs"

    def matches(self, url: str) -> bool:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        if host in _DGGS_HOSTS:
            return parsed.path.startswith("/pubs/")
        if host in _DOI_HOSTS:
            return parsed.path.startswith(_DOI_PREFIX)
        return False

    def _fetch(self, url):
        r = session().get(url, timeout=_TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        return parse_publication(r.text, r.url)

    def resolve(self, url: str):
        page = self._fetch(url)
        urls, note = _candidates(page)
        has_data = any(u not in page.pdfs for u in urls)

        if not has_data and page.see_also and page.see_also != page.url:
            other = self._fetch(page.see_also)
            other_urls, other_note = _candidates(other)
            urls += [u for u in other_urls if u not in urls]
            note = note or (f"{page.see_also_reason} {other.url}: {other_note}" if other_note else None)

        if not urls:
            reason = note or "no data files or report PDFs on the publication page"
            raise DggsNoFiles(f"{reason} ({page.url})")

        for u in urls:
            yield FileCandidate(url=u, file_type=_extension_for(u), resolver=self.name)
