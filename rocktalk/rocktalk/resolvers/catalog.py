"""Catalog resolvers: shared pages that list files for many publications.

Some publishers put every publication on one page (the MGS quadrangle
table, the OGS OGQ list, ...), and many NGMDB records link that one page.
Running such a page through `generic_html` would attach every file on it
to every linking record. A catalog resolver instead:

1. parses the page into entries (one per publication),
2. matches each seed record that links the page to at most one entry,
3. emits FileCandidates only for matched entries, tagged with
   `catalog_key` so the `dataset_file` view can keep each file with the
   records matched to its entry.

Every linking seed gets a `catalog_match` row: matched (with the method)
or unmatched (with a reason), so a record never silently ends up with no
files.
"""

from dataclasses import dataclass
from typing import Iterable, Optional

from rocktalk.resolvers.base import FileCandidate


@dataclass
class SeedRecord:
    """The bits of a fact page a catalog matcher needs."""

    seed_page_id: str
    title: Optional[str]
    series: Optional[str]
    year: Optional[int]


@dataclass
class CatalogMatch:
    seed_page_id: str
    catalog_key: Optional[str]  # None when unmatched
    method: Optional[str] = None  # how it matched, e.g. "version_code"
    reason: Optional[str] = None  # why it did not match

    @property
    def status(self) -> str:
        return "matched" if self.catalog_key else "unmatched"


@dataclass
class CatalogResult:
    matches: list
    candidates: list


class CatalogResolver:
    name: str = ""

    def matches(self, url: str) -> bool:
        raise NotImplementedError

    def resolve_catalog(self, url: str, seeds: Iterable[SeedRecord]) -> CatalogResult:
        raise NotImplementedError


def candidates_for(key: str, urls: Iterable[tuple], resolver: str) -> list:
    """Build FileCandidates for one matched entry from (file_type, url)."""
    return [
        FileCandidate(url=url, file_type=file_type, resolver=resolver, catalog_key=key)
        for file_type, url in urls
    ]
