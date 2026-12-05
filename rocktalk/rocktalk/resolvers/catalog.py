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
from typing import Callable, Iterable, Optional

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


class FetchedCatalogResolver(CatalogResolver):
    """A resolver whose catalog is one fetch: ``catalog()`` makes it on first
    use, and every page of the run shares the result."""

    def __init__(self, fetch: Callable):
        self._fetch = fetch
        self._catalog = None

    def catalog(self):
        if self._catalog is None:
            self._catalog = self._fetch()
        return self._catalog


def match_seeds(seeds: Iterable[SeedRecord], match_one: Callable) -> CatalogResult:
    """Rules 2 and 3 above, given a site's way to match one seed.

    ``match_one(seed)`` returns ``(CatalogMatch, files)``: the seed's match
    row, and the FileCandidates of the entry it matched (None when it
    didn't). Every seed gets its row. A file is emitted once, for the first
    seed whose entry lists it, so seeds that share an entry don't repeat its
    files.
    """
    matches, candidates, seen = [], [], set()
    for seed in seeds:
        match, files = match_one(seed)
        matches.append(match)
        if match.catalog_key is None:
            continue
        for c in files or ():
            if c.url not in seen:
                seen.add(c.url)
                candidates.append(c)
    return CatalogResult(matches=matches, candidates=candidates)


def candidates_for(key: str, urls: Iterable[tuple], resolver: str) -> list:
    """Build FileCandidates for one matched entry from (file_type, url)."""
    return [
        FileCandidate(url=url, file_type=file_type, resolver=resolver, catalog_key=key)
        for file_type, url in urls
    ]
