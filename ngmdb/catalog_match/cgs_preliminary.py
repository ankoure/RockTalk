"""California Geological Survey: preliminary geologic maps page.

/cgs/maps-data/rgm/preliminary has no tables. Each `<ul class="links-list">`
sits under a section heading: "Preliminary 30-by-60 Minute Quadrangles"
(100k; one <ul> per sheet with `[map]` and `[pamphlet]` links) or a region
such as "Healdsburg-Napa Region" (24k; one link per quadrangle). Most links
go through `filerequest.conservation.ca.gov/?q=<file>`, some without an
extension; `<li class="pdf">` says what they are.

Newer files carry the series in the name (`PGM_22-10-Merced-100k-Map.pdf`);
older ones match on quadrangle name + scale. Records linking the generic
/cgs/publications page are mostly PGMs too, so it's handled here as well.
"""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from catalog_match.base import CatalogEntry, CatalogExtractor, CatalogFile, file_type_for, series_from
from catalog_match.normalize import fold, norm_place


_PGM_RE = r"PGM[\s_-]*(\d{2})[\s_-](\d{2})"
_ANCHOR_RE = re.compile(r"^(?P<place>.+?)\s*(?:\[(?P<role>[^\]]+)\])?\s*$")


def _pgm(m):
    return f"PGM-{m.group(1)}-{m.group(2)}"


class CGSPreliminaryExtractor(CatalogExtractor):
    name = "cgs_preliminary"
    catalog_url = "https://www.conservation.ca.gov/cgs/maps-data/rgm/preliminary"
    url_patterns = (
        r"conservation\.ca\.gov/cgs/maps-data/rgm/preliminary/?$",
        r"conservation\.ca\.gov/cgs/rgm/preliminary/?$",
        r"conservation\.ca\.gov/cgs/publications/?$",
    )

    def parse(self, html, base_url):
        soup = BeautifulSoup(html, "html.parser")
        entries: dict[str, CatalogEntry] = {}
        for ul in soup.select("ul.links-list"):
            heading = ul.find_previous(["h2", "h3", "h4"])
            heading_text = fold(heading.get_text(" ", strip=True)) if heading else ""
            scale = "100k" if re.search(r"30.{0,8}60", heading_text) else "24k"
            for li in ul.find_all("li"):
                a = li.find("a", href=True)
                if not a:
                    continue
                url = urljoin(base_url, a["href"])
                is_file = "filerequest.conservation.ca.gov" in url or file_type_for(url)
                if not is_file:
                    continue
                m = _ANCHOR_RE.match(a.get_text(" ", strip=True))
                place = m.group("place")
                role = (m.group("role") or "map").lower()
                default_type = "pdf" if "pdf" in (li.get("class") or []) else None
                key = f"{scale}/{norm_place(place)}"
                entry = entries.get(key)
                if entry is None:
                    entry = entries[key] = CatalogEntry(
                        key=key,
                        title=a.get("title") or f"Preliminary geologic map of the {place} quadrangle",
                        places=(norm_place(place),),
                        scale=scale,
                    )
                entry.series = entry.series or series_from(_PGM_RE, url, _pgm)
                entry.files.append(CatalogFile(url, file_type_for(url, default_type), role))
        return list(entries.values())

    def record_series(self, record):
        series = record.series or ""
        found = series_from(_PGM_RE, series, _pgm)
        if found:
            return found
        # "Preliminary Geologic Map 22-09" (no PGM prefix)
        if re.search(r"preliminary geologic map", series, re.I):
            return series_from(r"\b(\d{2})-(\d{2})\b", series, _pgm)
        return None
