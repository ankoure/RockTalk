"""Indiana DNR aquifer-systems maps: one county index page.

The page has a `<div class="county_<name> county-intro-content">` per county,
each holding a Bedrock and an Unconsolidated block:

    <p><strong>Unconsolidated Aquifer Systems of Adams County, Indiana</strong></p>
    <ul><li><a href=".../53_Adams_County_UNC_AQSYS_map.pdf">PDF Format</a></li>
        <li><a href="..._AQSYS_shapefiles.zip">Shape Files</a></li> ...</ul>

(LaPorte has the heading as plain <p> text.) Each block becomes one entry
keyed `<county>/<kind>`. All 90 NGMDB records are "Unconsolidated aquifer
systems of X County, Indiana", so they match on county + kind.

43 records link the index page; 47 link per-county subpages that now 404.
Both URL shapes are handled here, which relocates the dead ones too.
"""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from catalog_match.base import CatalogEntry, CatalogExtractor, CatalogFile, file_type_for
from catalog_match.normalize import county_from_title, fold


_HEADING_RE = re.compile(r"\b(bedrock|unconsolidated)\s+aquifer\s+systems\s+of\s+(.+?)\s+county\b", re.I)
_ROLES = {
    "pdf format": "map",
    "image": "image",
    "shape files": "gis",
    "shapefiles": "gis",
    "additional text": "text",
}


def _kind(text):
    t = fold(text)
    if "unconsolidated" in t:
        return "unconsolidated"
    if "bedrock" in t:
        return "bedrock"
    return None


class IndianaDNRExtractor(CatalogExtractor):
    name = "indiana_dnr_aquifer"
    catalog_url = (
        "https://www.in.gov/dnr/water/ground-water-wells/assessment-maps-and-publications/"
        "aquifer-systems-mapping-148000/"
    )
    url_patterns = (r"in\.gov/dnr/water/.*aquifer-systems-mapping-148000/",)

    def parse(self, html, base_url):
        soup = BeautifulSoup(html, "html.parser")
        entries = []
        for div in soup.select("div.county-intro-content"):
            for ul in div.find_all("ul"):
                heading = ul.find_previous_sibling("p")
                text = heading.get_text(" ", strip=True) if heading else ""
                m = _HEADING_RE.search(text)
                if not m:
                    continue
                kind = m.group(1).lower()
                county = county_from_title(f"of {m.group(2)} County")
                files = []
                for a in ul.find_all("a", href=True):
                    url = urljoin(base_url, a["href"])
                    role = _ROLES.get(a.get_text(" ", strip=True).lower())
                    files.append(CatalogFile(url, file_type_for(url), role))
                entries.append(
                    CatalogEntry(
                        key=f"{county}/{kind}",
                        title=text,
                        places=(county,),
                        files=files,
                    )
                )
        return entries

    def record_places(self, record):
        county = county_from_title(record.title)
        return (county,) if county else ()

    def compatible(self, record, entry):
        return _kind(record.title) == _kind(entry.title)
