"""Oklahoma Geological Survey: Oklahoma Geologic Quadrangles (OGQ) list.

https://www.ou.edu/ogs/maps/ogq is a two-column table with one row per
file: `<a>OGQ-105 GIS</a>` (zip) / `OGQ-105 Color` (pdf) / `OGQ-1 BW`, and
the citation in the second column. Rows are grouped by OGQ number.

Records link either this page (21) or the OGS home page (54); both are
handled here. Series in ngmdb_item look like "Oklahoma Geologic Quadrangle
OGQ-34".
"""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from catalog_match.base import CatalogEntry, CatalogExtractor, CatalogFile, file_type_for, series_from
from catalog_match.normalize import places_from_title, scale_class, series_key


_LABEL_RE = re.compile(r"^\s*(OGQ-\s*\d+)\s*(.*)$", re.I)
_ROLES = {"gis": "gis", "color": "map", "bw": "map_bw"}


class OGSExtractor(CatalogExtractor):
    name = "ogs_ogq"
    catalog_url = "https://www.ou.edu/ogs/maps/ogq"
    url_patterns = (r"^https?://(?:www\.)?ou\.edu/ogs/?$", r"^https?://(?:www\.)?ou\.edu/ogs/maps/ogq(?:\.html)?/?$")

    def parse(self, html, base_url):
        soup = BeautifulSoup(html, "html.parser")
        entries: dict[str, CatalogEntry] = {}
        for row in soup.find_all("tr"):
            cells = row.find_all("td")
            if len(cells) < 2:
                continue
            a = cells[0].find("a", href=True)
            if not a:
                continue
            m = _LABEL_RE.match(a.get_text(" ", strip=True))
            if not m:
                continue
            label = re.sub(r"\s+", "", m.group(1)).upper()
            title = cells[1].get_text(" ", strip=True)
            entry = entries.get(label)
            if entry is None:
                entry = entries[label] = CatalogEntry(
                    key=label,
                    title=title,
                    series=series_key(label),
                    places=tuple(places_from_title(title)),
                    scale=scale_class(title),
                )
            url = urljoin(base_url, a["href"])
            if any(f.url == url for f in entry.files):
                continue
            role = _ROLES.get(m.group(2).strip().lower(), m.group(2).strip().lower() or None)
            entry.files.append(CatalogFile(url, file_type_for(url), role))
        return list(entries.values())

    def record_series(self, record):
        return series_from(r"OGQ[\s-]*\d+", record.series)
