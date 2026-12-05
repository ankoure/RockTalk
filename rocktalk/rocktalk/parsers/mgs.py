"""Parser for the Maryland Geological Survey quadrangle catalog page.

`publications/data_pages/quadrangle_geo.html` is one shared page that 20
NGMDB records link to. It holds a single `<table class="quad">` with one
row per published quadrangle map:

    <th>  quad name(s) (+ optional <span class="note">)
    <td>  topic | author(s), year | topo index
          | PDF | JPG scan | print price | GIS zip | CD price
          | version code | release date

The version code (e.g. `HAGER2013.1`) is what NGMDB records in the
"Series and Number" field, so it is the primary match key.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from rocktalk.parsers.links import NOT_A_LINK


# Column indexes into the row's <td> cells (the quad name is the <th>).
_COL_AUTHORS = 1
_COL_PDF = 3
_COL_JPG = 4
_COL_GIS = 6
_COL_VERSION = 8
_COL_RELEASED = 9
_MIN_CELLS = 10

_YEAR_RE = re.compile(r"\b(1[89]\d{2}|20\d{2})\b")


@dataclass
class QuadEntry:
    """One row of the quadrangle catalog."""

    name: str  # display name, e.g. "Accident & McHenry"
    quads: list  # normalised quad names, e.g. ["accident", "mchenry"]
    version: str  # catalog version code, e.g. "ACCID_McHEN2019.1.0"
    year: int | None
    authors: str
    # (role, absolute url) pairs; role is one of "pdf", "jpg", "gis".
    files: list = field(default_factory=list)


def normalize_name(s: str) -> str:
    s = s.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def normalize_version(code: str) -> str:
    """`WILLI2014.1` and `WILLI_2014_1` both become `WILLI20141`."""
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def split_quads(name: str) -> list:
    """`Keedysville & parts of Shepherdstown, Harpers Ferry & Charles Town`
    -> ["keedysville", "shepherdstown", "harpers ferry", "charles town"]."""
    n = re.sub(r"\(.*?\)", " ", name)
    n = re.sub(r"\bparts? of\b", ",", n, flags=re.I)
    parts = re.split(r",|&|\band\b", n, flags=re.I)
    return [q for q in (normalize_name(p) for p in parts) if q]


def _year(authors: str, released: str):
    m = _YEAR_RE.search(authors or "")
    if m:
        return int(m.group(1))
    # Release dates look like "07/13" or "2023".
    m = _YEAR_RE.search(released or "")
    if m:
        return int(m.group(1))
    m = re.fullmatch(r"\d{1,2}/(\d{2})", (released or "").strip())
    if m:
        yy = int(m.group(1))
        return 2000 + yy if yy < 50 else 1900 + yy
    return None


def _cell_href(cell, base_url):
    a = cell.find("a", href=True)
    if not a:
        return None
    href = a["href"].strip()
    if not href or href.startswith(NOT_A_LINK):
        return None
    # A few hrefs carry a doubled slash ("/maps//UNION2024.1_ArcPro.zip").
    href = re.sub(r"(?<!:)/{2,}", "/", href)
    return urljoin(base_url, href)


def parse_quadrangle_catalog(html: str, base_url: str) -> list:
    soup = BeautifulSoup(html, "html.parser")
    entries = []
    for table in soup.select("table.quad"):
        for tr in table.find_all("tr"):
            th = tr.find("th")
            cells = tr.find_all("td", recursive=False)
            if th is None or len(cells) < _MIN_CELLS:
                continue
            for note in th.select("span.note"):
                note.extract()
            name = th.get_text(" ", strip=True)
            if not name:
                continue

            files = []
            for role, col in (("pdf", _COL_PDF), ("jpg", _COL_JPG), ("gis", _COL_GIS)):
                url = _cell_href(cells[col], base_url)
                if url:
                    files.append((role, url))

            authors = cells[_COL_AUTHORS].get_text(" ", strip=True)
            entries.append(
                QuadEntry(
                    name=name,
                    quads=split_quads(name),
                    version=cells[_COL_VERSION].get_text(strip=True),
                    year=_year(authors, cells[_COL_RELEASED].get_text(strip=True)),
                    authors=authors,
                    files=files,
                )
            )
    return entries
