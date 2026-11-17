"""Catalog matching for shared/generic destination pages (issue #9).

    EXTRACTORS        registered per-source extractors
    extractor_for()   which extractor (if any) answers for a destination URL
    is_catalog_page() whether a destination must skip generic_html

A destination is a catalog page if an extractor claims it, if at least
SHARED_MIN_RECORDS NGMDB records link it, or if it matches one of the
hand-picked GENERIC_URL_PATTERNS (generic pages linked by fewer records).
Such pages never go through generic_html: it would attach every file on
the page to every record that links it.
"""

import re

from catalog_match.cgs_preliminary import CGSPreliminaryExtractor
from catalog_match.indiana_dnr import IndianaDNRExtractor
from catalog_match.maryland import MarylandExtractor
from catalog_match.ogs import OGSExtractor


EXTRACTORS = (
    OGSExtractor(),
    IndianaDNRExtractor(),
    MarylandExtractor(),
    CGSPreliminaryExtractor(),
)

SHARED_MIN_RECORDS = 3

# Generic pages linked by fewer than SHARED_MIN_RECORDS records: the three
# hand-picked shared pages from the triage in issue #9 (the other generic
# pages there are linked by >= 3 records and caught by the count).
GENERIC_URL_PATTERNS = (
    r"^https?://(?:www\.)?gsa\.state\.al\.us/gsa/geologic/mapping/?$",  # 2 records
    r"deq\.nc\.gov/.*/ncgs-publications/?$",  # 2 records
    r"^https?://(?:www\.)?floridadep\.gov/fgs/?$",  # 1 record
)


def extractor_for(url):
    for extractor in EXTRACTORS:
        if extractor.handles(url):
            return extractor
    return None


def get_extractor(name):
    for extractor in EXTRACTORS:
        if extractor.name == name:
            return extractor
    raise KeyError(f"no catalog extractor named {name!r}")


def is_catalog_page(url, n_records):
    return (
        extractor_for(url) is not None
        or (n_records or 0) >= SHARED_MIN_RECORDS
        or any(re.search(p, url or "", re.I) for p in GENERIC_URL_PATTERNS)
    )


# Destination page -> number of distinct seed (fact) pages linking it.
LINK_COUNTS_SQL = """
    SELECT l.destination_page_id, count(DISTINCT l.source_page_id) AS n_records
      FROM link l
      JOIN page s ON s.id = l.source_page_id AND s.is_seed
     GROUP BY l.destination_page_id
"""
