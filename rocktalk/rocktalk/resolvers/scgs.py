"""South Carolina Geological Survey publications catalog (issue #31).

34 NGMDB records link `dnr.sc.gov/geology/publications.html`, SCGS's
catalog of every publication. Each record is matched to one row by series
number: NGMDB's series field (`Open-File Report OFR-30`, `Open-File Report
257`, `Geologic Quadrangle Map GQM-5`) becomes the same key as the row's
Product column (`OFR-30`, `OFR-257`, `GQM-5`).

As a guard against a wrong series number, when the record's title names a
quadrangle the matched row's title must name it too.

Most rows are print-only: the row has a price and no file link. Those
records are matched to their row but recorded as unmatched with a
"print only" reason, so they carry an explicit status instead of zero
files and no explanation. Only rows that link a PDF emit FileCandidates.

`digital-data.html` (quad GIS zips) is not used: its files sit on
`ftp://ftpdata.dnr.sc.gov`, which refused connections when probed
(2026-11-17), and its rows are 2006-2008 compilation projects rather than
the OFR/GQM publications NGMDB lists.
"""

import re
from urllib.parse import urlparse

import requests

from rocktalk.parsers.scgs import parse_publications_catalog, series_key
from rocktalk.resolvers.catalog import (
    CatalogMatch,
    CatalogResolver,
    CatalogResult,
    candidates_for,
)


_TIMEOUT = (10, 60)
_CATALOG_PATH = "/geology/publications.html"

# NGMDB series name -> catalog Product prefix.
_SERIES_PREFIXES = {
    "open-file report": "OFR",
    "open-file poster": "OFP",
    "geologic quadrangle map": "GQM",
    "general geologic map series": "GGMS",
    "general geologic chart": "GGC",
    "map series": "MS",
    "map compilation": "MC",
    "mineral resources series": "MR",
    "bulletin": "B",
    "circular": "C",
    "field trip guidebook": "FTG",
}

_QUAD_RE = re.compile(
    r"\b(?:of|the)\s+(?:the\s+)?(?P<name>.+?)\s+(?:\d+(?:\.\d+)?-minute\s+)?quadrangles?\b",
    re.IGNORECASE,
)


def seed_series_key(series):
    """`Open-File Report OFR-126` -> `OFR-126`; `Open-File Report 257` -> `OFR-257`."""
    if not series:
        return None
    s = re.sub(r"\s+", " ", series).strip()
    lowered = s.lower()
    for name, prefix in _SERIES_PREFIXES.items():
        if lowered.startswith(name):
            rest = s[len(name):].strip()
            rest = re.sub(rf"^{prefix}[\s\-]*(?=\d)", "", rest, flags=re.IGNORECASE)
            return series_key(prefix, rest)
    m = re.fullmatch(r"([A-Za-z]+)[\s\-]*(\d.*)", s)
    return series_key(m.group(1), m.group(2)) if m else None


# NGMDB writes "New Ellenton SE" where the catalog writes "Southeast".
_ABBREVIATIONS = {
    "ne": "northeast", "nw": "northwest", "se": "southeast", "sw": "southwest",
    "st": "saint", "mt": "mount",
}


def _normalize(s):
    words = re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).split()
    return " ".join(_ABBREVIATIONS.get(w, w) for w in words)


def title_quad(title):
    """The quadrangle a title names, normalised; None if it names none."""
    m = _QUAD_RE.search(title or "")
    return _normalize(m.group("name")) if m else None


def match_seed(seed, entries):
    """Return (entry, method, reason). entry is None when unmatched."""
    key = seed_series_key(seed.series)
    if key is None:
        return None, None, f"series {seed.series!r} has no SCGS series number"
    hits = [e for e in entries if e.key == key]
    if not hits:
        return None, None, f"series number {key} is not in the catalog"
    if len(hits) > 1:
        return None, None, f"ambiguous: {len(hits)} catalog rows numbered {key}"
    entry = hits[0]

    quad = title_quad(seed.title)
    if quad and quad not in _normalize(entry.title):
        return None, None, (
            f"catalog row {entry.product} is titled {entry.title[:80]!r}, "
            f"which does not name the record's quadrangle {quad!r}"
        )
    return entry, "series_number", None


def _no_file_reason(entry):
    price = (entry.price or "").strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", price):
        return f"print only: catalog row {entry.product} has no download (sold in print, ${price})"
    if price:
        return f"print only: catalog row {entry.product} has no download (price: {price})"
    return f"catalog row {entry.product} has no download link and no price"


class SCGSPublicationsCatalogResolver(CatalogResolver):
    name = "scgs_publications"

    def matches(self, url: str) -> bool:
        p = urlparse(url)
        return p.netloc.lower().endswith("dnr.sc.gov") and p.path.lower() == _CATALOG_PATH

    def fetch_entries(self, url):
        r = requests.get(url, timeout=_TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        return parse_publications_catalog(r.text, r.url)

    def resolve_catalog(self, url, seeds):
        return self.match_entries(self.fetch_entries(url), seeds)

    def match_entries(self, entries, seeds):
        matches, candidates, emitted = [], [], set()
        for seed in seeds:
            entry, method, reason = match_seed(seed, entries)
            if entry is None:
                matches.append(CatalogMatch(seed.seed_page_id, None, reason=reason))
                continue
            if not entry.files:
                matches.append(CatalogMatch(seed.seed_page_id, None, reason=_no_file_reason(entry)))
                continue
            matches.append(CatalogMatch(seed.seed_page_id, entry.key, method=method))
            if entry.key not in emitted:
                emitted.add(entry.key)
                candidates += candidates_for(entry.key, entry.files, self.name)
        return CatalogResult(matches=matches, candidates=candidates)
