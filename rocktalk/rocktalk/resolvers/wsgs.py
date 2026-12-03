"""Wyoming State Geological Survey publications (issue #43).

NGMDB links WSGS maps two ways:

    https://www.wsgs.wyo.gov/pubs-maps/publication-search.aspx?PubID=MS-110
    https://sales.wsgs.wyo.gov/<title-slug>/      (BigCommerce store, "$25.00")

Neither page has static file links. The publication-search page is a
DataTables app (`DataMaster.js`) that reads one public Google Sheet with a
row per publication: Pub ID, SKU, the store URL ("Link Print") and the
free downloads:

    Link PDF          https://www.wsgs.wyo.gov/products/wsgs-2025-ms-110.pdf
    Link Geodatabase  .../wsgs-2025-ms-110-gdb.zip
    Link Shapefile    .../wsgs-2025-ms-110-shp.zip
    Link Geotiff      .../wsgs-2025-ms-110.tif       (raster, skipped)
    Link KMLZ         .../wsgs-2025-ms-110.kmz       (Google Earth overlay, skipped)

The store page is only the print copy: each store item also has a "Free
Download" button to its publication-search permalink. So both link kinds
resolve to the same sheet row, by Pub ID or by store URL (falling back
to the store page's Free Download PubID, then its SKU). The sheet is read through its public CSV export
(no API key) once per run. A store item missing from the sheet is
`paywalled`, with its SKU and price as evidence.
"""

import csv
import io
import re
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver, Unobtainable
from rocktalk.resolvers.direct_file import file_type_for
from rocktalk.resolvers.http import TIMEOUT, session


SHEET_ID = "1W5Xudmz4T57JGkmjm6OHK4FnMHgftRl205mqEQO7gWY"
SHEET_CSV_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv"
SEARCH_HOST = "www.wsgs.wyo.gov"
SALES_HOST = "sales.wsgs.wyo.gov"
SEARCH_PATH = "/pubs-maps/publication-search.aspx"

# (sheet column, skip reason or None). Order is the order files are emitted.
FILE_COLUMNS = (
    ("Link Geodatabase", None),
    ("Link Shapefile", None),
    ("Link PDF", None),
    ("Link Supplemental Data", None),
    ("Link Geotiff", "raster_only: GeoTIFF of the map plate"),
    ("Link KMLZ", "raster_only: Google Earth KMZ overlay"),
)


class WsgsPubUnavailable(Exception):
    """The publication isn't in the WSGS sheet, or lists no downloads."""


def _norm_url(url):
    p = urlparse((url or "").strip())
    return f"{(p.hostname or '').lower()}{p.path.rstrip('/').lower()}"


def _norm_id(pub_id):
    return re.sub(r"\s+", "", (pub_id or "")).upper()


def pub_id_from_url(url):
    p = urlparse(url)
    if (p.hostname or "").lower() not in (SEARCH_HOST, "wsgs.wyo.gov"):
        return None
    if p.path.lower() != SEARCH_PATH.lower():
        return None
    for k, v in parse_qs(p.query).items():
        if k.lower() == "pubid" and v and v[0].strip():
            return v[0].strip()
    return None


def is_sales_item(url):
    p = urlparse(url)
    return (p.hostname or "").lower() == SALES_HOST and p.path.strip("/") != ""


class Sheet:
    """The WSGS publication sheet, indexed by Pub ID, SKU and store URL."""

    def __init__(self, rows):
        self.rows = rows
        self.by_id = {_norm_id(r.get("Pub ID")): r for r in rows if r.get("Pub ID")}
        self.by_sku = {
            (r.get("SKU") or "").strip().lower(): r for r in rows if r.get("SKU")
        }
        self.by_store = {
            _norm_url(r["Link Print"]): r for r in rows if r.get("Link Print")
        }

    @classmethod
    def from_csv(cls, text):
        return cls(list(csv.DictReader(io.StringIO(text))))


def fetch_sheet():
    r = session().get(SHEET_CSV_URL, timeout=TIMEOUT)
    r.raise_for_status()
    r.encoding = "utf-8"
    return Sheet.from_csv(r.text)


def parse_sales_item(html):
    """SKU, free-download PubID and price from a BigCommerce store item."""
    soup = BeautifulSoup(html, "html.parser")
    sku_el = soup.find(attrs={"itemprop": "sku"})
    sku = sku_el.get_text(strip=True) if sku_el else None
    pub_id = None
    for a in soup.find_all("a", href=True):
        pub_id = pub_id_from_url(a["href"].strip())
        if pub_id:
            break
    price_el = soup.select_one(".ProductPrice")
    price = price_el.get_text(strip=True) if price_el else None
    return {"sku": sku or None, "pub_id": pub_id, "price": price or None}


def fetch_sales_item(url):
    r = session().get(url, timeout=TIMEOUT)
    r.raise_for_status()
    return parse_sales_item(r.text)


def candidates_from_row(row, resolver="wsgs"):
    seen, out = set(), []
    for column, skip_reason in FILE_COLUMNS:
        url = (row.get(column) or "").strip()
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        out.append(
            FileCandidate(
                url=url,
                file_type=file_type_for(url),
                resolver=resolver,
                status="skipped" if skip_reason else "pending",
                reason=skip_reason,
            )
        )
    return out


class WsgsResolver(Resolver):
    name = "wsgs"

    def __init__(self, fetch_sheet=fetch_sheet, fetch_item=fetch_sales_item):
        self._fetch_sheet = fetch_sheet
        self._fetch_item = fetch_item
        self._sheet = None

    def sheet(self):
        if self._sheet is None:
            self._sheet = self._fetch_sheet()
        return self._sheet

    def matches(self, url: str) -> bool:
        return pub_id_from_url(url) is not None or is_sales_item(url)

    def row_for(self, url):
        sheet = self.sheet()
        pub_id = pub_id_from_url(url)
        if pub_id is not None:
            row = sheet.by_id.get(_norm_id(pub_id))
            if row is None:
                raise WsgsPubUnavailable(
                    f"PubID {pub_id} is not in the WSGS publication sheet"
                )
            return row
        row = sheet.by_store.get(_norm_url(url))
        if row is not None:
            return row
        # Store URL not in the sheet (slug changed?): read the item page.
        item = self._fetch_item(url)
        row = (
            sheet.by_id.get(_norm_id(item["pub_id"])) if item["pub_id"] else None
        ) or sheet.by_sku.get((item["sku"] or "").lower())
        if row is None:
            raise Unobtainable(
                "paywalled",
                f"WSGS store item (SKU {item['sku'] or '?'}, price {item['price'] or '?'}) "
                "has no free download in the WSGS publication sheet",
                evidence_url=url,
            )
        return row

    def resolve(self, url: str):
        row = self.row_for(url)
        found = candidates_from_row(row, self.name)
        if not any(c.status == "pending" for c in found):
            raise WsgsPubUnavailable(
                f"WSGS sheet row {row.get('Pub ID')} lists no free PDF/GIS download"
            )
        yield from found
