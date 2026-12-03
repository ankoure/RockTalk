"""Maryland Geological Survey quadrangle catalog (issue #40).

20 NGMDB records link `mgs.md.gov/publications/data_pages/quadrangle_geo.html`,
a table of every MGS quadrangle map. Each record is matched to one row:

1. **version code**: NGMDB's series field ends in the MGS version code
   (`Quadrangle Geologic Map HAGER2013.1`), which is the row's Version
   column. Compared with punctuation stripped, so `WILLI2014.1` matches
   `WILLI_2014_1`.
2. **quad name + year**: every quad named in the row (`Accident & McHenry`
   -> accident, mchenry) appears in the record title, and the row's year
   equals the record's. If several rows qualify, the one naming the most
   quads wins (so the 2019 Accident & McHenry map beats a lone Accident
   row); a remaining tie is reported as ambiguous rather than guessed.

The two MGS records that link `publications/map_pages/*` link a page for
that one publication, so `generic_html` handles them.
"""

import re
from urllib.parse import urlparse

from rocktalk.parsers.mgs import (
    normalize_name,
    normalize_version,
    parse_quadrangle_catalog,
)
from rocktalk.resolvers.catalog import (
    CatalogMatch,
    CatalogResolver,
    CatalogResult,
    candidates_for,
)
from rocktalk.resolvers.http import session


_TIMEOUT = (10, 60)
_CATALOG_PATH = "/publications/data_pages/quadrangle_geo.html"
# Trailing series token that looks like an MGS version code:
# HAGER2013.1, ACCID_McHEN2019.1.0, CECIL2023.OF, FUNKSKST2009.1
_VERSION_TOKEN_RE = re.compile(r"([A-Za-z][A-Za-z_\-]*\d{4}(?:[._][A-Za-z0-9]+)*)\s*$")


def series_version_code(series):
    if not series:
        return None
    m = _VERSION_TOKEN_RE.search(series.strip())
    return m.group(1) if m else None


def _file_type(url):
    path = urlparse(url).path.lower()
    return path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else None


def _names_all(quads, title_norm):
    return all(re.search(rf"\b{re.escape(q)}\b", title_norm) for q in quads)


def match_seed(seed, entries):
    """Return (entry, method, reason). entry is None when unmatched."""
    code = series_version_code(seed.series)
    if code:
        want = normalize_version(code)
        hits = [e for e in entries if normalize_version(e.version) == want]
        if len(hits) == 1:
            return hits[0], "version_code", None

    if not seed.title:
        return (
            None,
            None,
            "record has no title and its series code is not in the catalog",
        )
    title = normalize_name(seed.title)
    if "quadrangle" not in title:
        return None, None, "title names no quadrangle"
    if seed.year is None:
        return None, None, "record has no publication year to disambiguate editions"

    named = [e for e in entries if e.quads and _names_all(e.quads, title)]
    cands = [e for e in named if e.year == seed.year]
    if not cands:
        if named:
            years = sorted({e.year for e in named if e.year})
            return (
                None,
                None,
                (
                    f"catalog has the quad(s) only for year(s) {years}, record is {seed.year}"
                ),
            )
        return (
            None,
            None,
            f"no catalog row for the quad(s) in the title (series code {code!r})",
        )

    most = max(len(e.quads) for e in cands)
    best = [e for e in cands if len(e.quads) == most]
    if len(best) > 1:
        return None, None, "ambiguous: " + ", ".join(e.version or e.name for e in best)
    return best[0], "quad_name_year", None


def entry_key(entry):
    return entry.version or entry.name


class MGSQuadrangleCatalogResolver(CatalogResolver):
    name = "mgs_quadrangle"

    def matches(self, url: str) -> bool:
        p = urlparse(url)
        return (
            p.netloc.lower().endswith("mgs.md.gov") and p.path.lower() == _CATALOG_PATH
        )

    def fetch_entries(self, url):
        r = session().get(url, timeout=_TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        return parse_quadrangle_catalog(r.text, r.url)

    def resolve_catalog(self, url, seeds):
        return self.match_entries(self.fetch_entries(url), seeds)

    def match_entries(self, entries, seeds):
        matches, candidates, emitted = [], [], set()
        for seed in seeds:
            entry, method, reason = match_seed(seed, entries)
            if entry is None:
                matches.append(CatalogMatch(seed.seed_page_id, None, reason=reason))
                continue
            key = entry_key(entry)
            if not entry.files:
                matches.append(
                    CatalogMatch(
                        seed.seed_page_id,
                        None,
                        reason=f"catalog row {key} has no downloadable files",
                    )
                )
                continue
            matches.append(CatalogMatch(seed.seed_page_id, key, method=method))
            if key not in emitted:
                emitted.add(key)
                candidates += candidates_for(
                    key, [(_file_type(u), u) for _, u in entry.files], self.name
                )
        return CatalogResult(matches=matches, candidates=candidates)
