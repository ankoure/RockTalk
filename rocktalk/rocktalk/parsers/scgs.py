"""Parser for the South Carolina Geological Survey publications catalog.

`dnr.sc.gov/geology/publications.html` is one shared page that 34 NGMDB
records link to. It holds a single `<table>` with one row per publication:

    Type | Product | Preview | Title and Description | Year | Size | Price

e.g. `Open-File Report (OFR) | OFR-30 | | Geologic map of Oakwood
quadrangle ... | 1983 | | 2.50`.

Most rows are a print price list: the Preview cell links a thumbnail
(`images/publications/*.gif`), and there is no file. A few rows (GGMS,
GGC, some Bulletins and Circulars) link a PDF under `pdfs/Publications/`.

The Product code (`OFR-30`, `GQM-5`, `OFP-02-04`, `Bulletin 16A`) is what
NGMDB records in its series field, so it is the match key.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from requests.utils import requote_uri


_COL_TYPE = 0
_COL_PRODUCT = 1
_COL_TITLE = 3
_COL_YEAR = 4
_COL_PRICE = 6
_MIN_CELLS = 7

_FILE_EXTENSIONS = ("pdf", "zip")
_YEAR_RE = re.compile(r"\b(1[89]\d{2}|20\d{2})\b")


@dataclass
class PublicationEntry:
    """One row of the publications table."""

    product: str  # as printed, e.g. "OFR-30", "Bulletin 16A"
    key: str  # normalised series key, e.g. "OFR-30", "B-16A", "OFP-2-4"
    type: str  # e.g. "Open-File Report (OFR)"
    title: str
    year: int | None
    price: str  # e.g. "2.50", "Please Call", "" (empty when free or unknown)
    # (file_type, absolute url) pairs.
    files: list = field(default_factory=list)


def series_key(prefix: str, number: str) -> str | None:
    """`("OFR", "030")` -> `OFR-30`; `("OFP", "02-04")` -> `OFP-2-4`.

    Leading zeros are dropped from each numeric part, so NGMDB's
    `Open-File Report 257` and the catalog's `OFR-257` agree, and so do
    `Map Compilation 01` and `MC-1`.
    """
    prefix = (prefix or "").strip().upper()
    number = (number or "").strip().upper()
    if not prefix or not number:
        return None
    parts = [p for p in re.split(r"[\s\-_.]+", number) if p]
    if not parts or not parts[0][0].isdigit():
        return None
    parts = [re.sub(r"^0+(?=\d)", "", p) for p in parts]
    return f"{prefix}-{'-'.join(parts)}"


def _type_prefix(type_text: str, product: str) -> str | None:
    """Prefix from the Type column's `(OFR)`; else the product's leading letters."""
    m = re.search(r"\(([A-Za-z]+)\)\s*$", type_text or "")
    if m:
        return m.group(1)
    m = re.match(r"([A-Za-z]+)", product or "")
    return m.group(1) if m else None


def _product_number(product: str) -> str:
    """`OFR-30` -> `30`; `Bulletin 16A` -> `16A`; `OFP-02-04` -> `02-04`."""
    return re.sub(r"^[A-Za-z][A-Za-z ]*?[\s\-]*(?=\d)", "", (product or "").strip())


def _file_type(url: str) -> str | None:
    name = urlparse(url).path.rsplit("/", 1)[-1]
    if "." not in name:
        return None
    ext = name.rsplit(".", 1)[-1].lower()
    return ext if ext in _FILE_EXTENSIONS else None


def _row_files(tr, base_url):
    files, seen = [], set()
    for a in tr.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        url = requote_uri(urljoin(base_url, href))
        ftype = _file_type(url)
        if ftype and url not in seen:
            seen.add(url)
            files.append((ftype, url))
    return files


def parse_publications_catalog(html: str, base_url: str) -> list:
    soup = BeautifulSoup(html, "html.parser")
    entries = []
    for tr in soup.select("tbody tr"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < _MIN_CELLS:
            continue
        product = cells[_COL_PRODUCT].get_text(" ", strip=True)
        type_text = cells[_COL_TYPE].get_text(" ", strip=True)
        key = series_key(_type_prefix(type_text, product), _product_number(product))
        if not key:
            continue
        year = _YEAR_RE.search(cells[_COL_YEAR].get_text(strip=True))
        entries.append(
            PublicationEntry(
                product=product,
                key=key,
                type=type_text,
                title=cells[_COL_TITLE].get_text(" ", strip=True),
                year=int(year.group(1)) if year else None,
                price=cells[_COL_PRICE].get_text(" ", strip=True),
                files=_row_files(tr, base_url),
            )
        )
    return entries
