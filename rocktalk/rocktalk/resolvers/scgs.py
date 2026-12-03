"""South Carolina Geological Survey publications catalog (issue #31).

34 NGMDB records link `dnr.sc.gov/geology/publications.html`, SCGS's
catalog of every publication. Each record is matched to one row by series
number: NGMDB's series field (`Open-File Report OFR-30`, `Open-File Report
257`, `Geologic Quadrangle Map GQM-5`) becomes the same key as the row's
Product column (`OFR-30`, `OFR-257`, `GQM-5`).

As a guard against a wrong series number, when the record's title names a
quadrangle the matched row's title must name it too.

Most rows are print-only: the row has a price and no file link. Those
records are matched to their row but recorded as unmatched with a reason
led by a #9 status word, which triage_status.py uses as the record's
status instead of `needs_catalog_match`:

- `paywalled`: the row is sold in print (`$2.50`, `Please Call`), or it
  is out of print and names a replacement that is sold in print
  (OFP-02-04 "Out-of-Print, please see OFR-150").
- `no_files`: the row has neither a file nor a price, or the record's
  series number is newer than any row in its series (OFR-267..270, 2024:
  the catalog ends at OFR-266).

Any other miss (no series number, a number the catalog skips, a quad
name that disagrees) keeps a bare reason and stays `needs_catalog_match`.
Only rows that link a PDF emit FileCandidates.

`digital-data.html` (quad GIS zips) is not used: its files sit on
`ftp://ftpdata.dnr.sc.gov`, which refused connections when probed
(2026-11-17), and its rows are 2006-2008 compilation projects rather than
the OFR/GQM publications NGMDB lists.
"""

import re
from urllib.parse import urlparse

from rocktalk.parsers.scgs import parse_publications_catalog, series_key
from rocktalk.resolvers.catalog import (
    CatalogMatch,
    CatalogResolver,
    CatalogResult,
    candidates_for,
)
from rocktalk.resolvers.http import TIMEOUT, session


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
            rest = s[len(name) :].strip()
            rest = re.sub(rf"^{prefix}[\s\-]*(?=\d)", "", rest, flags=re.IGNORECASE)
            return series_key(prefix, rest)
    m = re.fullmatch(r"([A-Za-z]+)[\s\-]*(\d.*)", s)
    return series_key(m.group(1), m.group(2)) if m else None


# NGMDB writes "New Ellenton SE" where the catalog writes "Southeast".
_ABBREVIATIONS = {
    "ne": "northeast",
    "nw": "northwest",
    "se": "southeast",
    "sw": "southwest",
    "st": "saint",
    "mt": "mount",
}


def _normalize(s):
    words = re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).split()
    return " ".join(_ABBREVIATIONS.get(w, w) for w in words)


def title_quad(title):
    """The quadrangle a title names, normalised; None if it names none."""
    m = _QUAD_RE.search(title or "")
    return _normalize(m.group("name")) if m else None


def _number(key):
    """`OFR-269` -> ("OFR", 269); None when the key has no leading number."""
    m = re.match(r"([A-Z]+)-(\d+)", key or "")
    return (m.group(1), int(m.group(2))) if m else None


def _not_in_catalog(key, entries):
    """Reason for a series number with no row; `no_files` if it is newer than the series."""
    n = _number(key)
    if n:
        in_series = [
            x[1] for x in map(_number, (e.key for e in entries)) if x and x[0] == n[0]
        ]
        if in_series and n[1] > max(in_series):
            return (
                f"no_files: series number {key} is newer than the catalog, whose highest "
                f"{n[0]} is {n[0]}-{max(in_series)}"
            )
    return f"series number {key} is not in the catalog"


def match_seed(seed, entries):
    """Return (entry, method, reason). entry is None when unmatched."""
    key = seed_series_key(seed.series)
    if key is None:
        return None, None, f"series {seed.series!r} has no SCGS series number"
    hits = [e for e in entries if e.key == key]
    if not hits:
        return None, None, _not_in_catalog(key, entries)
    if len(hits) > 1:
        return None, None, f"ambiguous: {len(hits)} catalog rows numbered {key}"
    entry = hits[0]

    quad = title_quad(seed.title)
    if quad and quad not in _normalize(entry.title):
        return (
            None,
            None,
            (
                f"catalog row {entry.product} is titled {entry.title[:80]!r}, "
                f"which does not name the record's quadrangle {quad!r}"
            ),
        )
    return entry, "series_number", None


# OFP-02-04: "... Out-of-Print, please see OFR-150".
_SEE_RE = re.compile(
    r"out[\s-]+of[\s-]+print\b.*?\bsee\s+(?P<ref>[A-Za-z]+[\s-]*\d[\w-]*)", re.I
)


def _price(entry):
    """`$2.50`, `price: Please Call`, or None when the row has no price."""
    price = (entry.price or "").strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", price):
        return f"${price}"
    return f"price: {price}" if price else None


def _replacement(entry, entries):
    """The row an out-of-print row points to, if it names exactly one."""
    m = _SEE_RE.search(entry.title or "")
    if not m:
        return None
    key = seed_series_key(m.group("ref"))
    hits = [e for e in entries if e.key == key]
    return hits[0] if len(hits) == 1 else None


def _no_file_reason(entry, entries):
    """Why a matched row gives no file, led by a #9 status word where one fits."""
    price = _price(entry)
    if price:
        return f"paywalled: catalog row {entry.product} is sold in print only ({price}), no download"
    successor = _replacement(entry, entries)
    if successor is not None and not successor.files and _price(successor):
        return (
            f"paywalled: catalog row {entry.product} is out of print; SCGS points to "
            f"{successor.product}, sold in print only ({_price(successor)}), no download"
        )
    if successor is not None:
        # The replacement has a file: worth a hand match, not a status.
        return f"catalog row {entry.product} is out of print; SCGS points to {successor.product}"
    return f"no_files: catalog row {entry.product} has no download link and no price"


class SCGSPublicationsCatalogResolver(CatalogResolver):
    name = "scgs_publications"

    def matches(self, url: str) -> bool:
        p = urlparse(url)
        return (
            p.netloc.lower().endswith("dnr.sc.gov") and p.path.lower() == _CATALOG_PATH
        )

    def fetch_entries(self, url):
        r = session().get(url, timeout=TIMEOUT, allow_redirects=True)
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
                matches.append(
                    CatalogMatch(
                        seed.seed_page_id, None, reason=_no_file_reason(entry, entries)
                    )
                )
                continue
            matches.append(CatalogMatch(seed.seed_page_id, entry.key, method=method))
            if entry.key not in emitted:
                emitted.add(entry.key)
                candidates += candidates_for(entry.key, entry.files, self.name)
        return CatalogResult(matches=matches, candidates=candidates)
