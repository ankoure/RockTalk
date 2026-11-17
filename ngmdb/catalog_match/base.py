"""Catalog extractor interface.

A shared catalog page (one URL linked by many NGMDB records, e.g. the OGS
OGQ list) can't go through generic_html: every file on it would attach to
every record that links it. Instead, an extractor parses the page into one
CatalogEntry per publication, and the matcher assigns entries to records.

Per-source issues own their extractors; this module owns the framework.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

from catalog_match.normalize import places_from_title, scale_class, series_key


@dataclass
class CatalogFile:
    url: str
    file_type: str | None = None
    # What the file is: 'gis', 'map', 'pamphlet', 'text', 'image', ...
    role: str | None = None


@dataclass
class CatalogEntry:
    # Stable id within the extractor (series number, county+kind, ...).
    key: str
    title: str
    series: str | None = None  # normalised with series_key()
    places: tuple[str, ...] = ()  # normalised with norm_place()
    scale: str | None = None  # '24k', '100k', '250k'
    files: list[CatalogFile] = field(default_factory=list)


@dataclass
class Record:
    """The ngmdb_item fields the matcher needs."""

    ngmdb_id: int
    title: str | None
    series: str | None = None
    map_scale: str | None = None


_FILE_EXT_RE = re.compile(r"\.(zip|pdf|tif|tiff|jpg|jpeg|png|e00|gdb|kmz|xml|txt|csv)$", re.I)


def file_type_for(url: str, default: str | None = None) -> str | None:
    """Extension from the path, or from a `?q=<name>.pdf` style query."""
    parts = urlsplit(url)
    m = _FILE_EXT_RE.search(parts.path)
    if m:
        return m.group(1).lower()
    for values in parse_qs(parts.query).values():
        for v in values:
            m = _FILE_EXT_RE.search(v)
            if m:
                return m.group(1).lower()
    return default


class CatalogExtractor:
    name: str = ""
    # Page to fetch and parse.
    catalog_url: str = ""
    # NGMDB destination URLs this extractor answers for (regexes, searched
    # case-insensitively against the full URL).
    url_patterns: tuple[str, ...] = ()

    def handles(self, url: str) -> bool:
        return any(re.search(p, url or "", re.I) for p in self.url_patterns)

    def parse(self, html: str, base_url: str) -> list[CatalogEntry]:
        raise NotImplementedError

    # --- how to read an ngmdb_item; override per source --------------------

    def record_series(self, record: Record) -> str | None:
        return None

    def record_places(self, record: Record) -> tuple[str, ...]:
        return tuple(places_from_title(record.title))

    def record_scale(self, record: Record) -> str | None:
        return scale_class(record.title, record.map_scale)

    def compatible(self, record: Record, entry: CatalogEntry) -> bool:
        """Extra veto for place/title matches (e.g. bedrock vs unconsolidated)."""
        rs, es = self.record_scale(record), entry.scale
        return rs is None or es is None or rs == es


def series_from(pattern: str, text: str | None, fmt=lambda m: m.group(0)) -> str | None:
    m = re.search(pattern, text or "", re.I)
    return series_key(fmt(m)) if m else None
