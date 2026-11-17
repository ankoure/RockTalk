"""Maryland Geological Survey: quadrangle geologic maps table.

quadrangle_geo.html is one table; each row is
    <th>Quadrangle name(s)</th> Topic | Author | Topo index | format cells... | Version | Release date
The format cells hold the PDF / GIS zip / GeMS zip links. The Version cell
(e.g. `ACCID_McHEN2019.1.0`) is the same string NGMDB stores as the series
number ("Quadrangle Geologic Map ACCID_McHEN2019.1.0"), so most records
match exactly; rows without one fall back to quadrangle names.
"""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from catalog_match.base import CatalogEntry, CatalogExtractor, CatalogFile, file_type_for
from catalog_match.normalize import fold, series_key, split_places


def _role(url):
    u = url.lower()
    if "gems" in u:
        return "gems"
    if u.endswith(".zip"):
        return "gis"
    if u.endswith((".jpg", ".jpeg", ".png", ".tif")):
        return "image"
    return "map"


def _clean_quad(text):
    """Quad cell minus parentheticals and trailing notes, original case."""
    text = re.sub(r"\(.*?\)", " ", text)
    return " ".join(re.split(r"\b(?:Geologic|Karst|Surficial|Bedrock)\b", text)[0].split())


def _quad_names(text):
    # "Hagerstown (Maryland portion only) Geologic and karst features combine"
    text = re.sub(r"\(.*?\)", " ", fold(text))
    text = re.split(r"\b(?:geologic|karst|surficial|bedrock)\b", text)[0]
    return tuple(split_places(text))


class MarylandExtractor(CatalogExtractor):
    name = "maryland_quads"
    catalog_url = "http://www.mgs.md.gov/publications/data_pages/quadrangle_geo.html"
    url_patterns = (r"mgs\.md\.gov/publications/data_pages/quadrangle_geo\.html",)

    def parse(self, html, base_url):
        soup = BeautifulSoup(html, "html.parser")
        entries = []
        seen = set()
        for row in soup.find_all("tr"):
            th = row.find("th")
            cells = row.find_all("td")
            if th is None or len(cells) < 4:
                continue
            quad = th.get_text(" ", strip=True)
            version = cells[-2].get_text(" ", strip=True)
            if not version or version == "---":
                version = None
            files = []
            for a in row.find_all("a", href=True):
                url = urljoin(base_url, a["href"])
                if file_type_for(url) and all(f.url != url for f in files):
                    files.append(CatalogFile(url, file_type_for(url), _role(url)))
            if not files:
                continue
            key = version or f"{quad}|{cells[1].get_text(' ', strip=True)}"
            if key in seen:
                continue
            seen.add(key)
            places = _quad_names(quad)
            topic = cells[0].get_text(" ", strip=True)  # "Geologic" / "Geologic and karst"
            authors = cells[1].get_text(" ", strip=True)
            entries.append(
                CatalogEntry(
                    key=key,
                    # Built from parsed parts: the quad cell can carry notes
                    # ("...karst features included on one CD-ROM").
                    title=f"{topic} map of the {_clean_quad(quad)} quadrangle, {authors}",
                    series=series_key(version),
                    places=places,
                    scale="24k",
                    files=files,
                )
            )
        return entries

    def record_series(self, record):
        # "Quadrangle Geologic Map ACCID_McHEN2019.1.0" -> last token
        tokens = (record.series or "").split()
        if not tokens or not re.search(r"\d{4}", tokens[-1]):
            return None
        return series_key(tokens[-1])

    def record_scale(self, record):
        return "24k"

    def compatible(self, record, entry):
        # A karst-only record ("Karst Features of the Funkstown Quadrangle")
        # must not take the geologic map of the same quad.
        return _topics(record.title) <= _topics(entry.title)


def _topics(text):
    t = fold(text)
    return {k for k in ("geologic", "karst") if k in t}
