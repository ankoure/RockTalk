"""California Geological Survey: match records to the CGS map catalogs (issue #18).

112 of the 121 CGS records in NGMDB link a generic CGS page rather than
their publication: `cgs/publications` (51), `cgs/maps-data/rgm/preliminary`
(46), `cgs/rgm/preliminary` (9), `cgs/rgm/maps` (4), and one each of
`cgs/rgm`, `cgs` and `cgs/about/history`. Through `generic_html` each of
those records would get every file on the page, or nothing.

`CGSCatalogResolver` treats all of these pages as entry points into one
combined catalog, built from the three pages that list CGS geologic maps
(see `rocktalk/parsers/cgs.py`): Preliminary Geologic Maps, Regional
Geologic Maps (with the Geologic Atlas sheets), and the Geologic Map of
California. Each record is matched to one entry:

1. **series number**: NGMDB's series field (`Preliminary Geologic Map
   PGM-22-10`, `Preliminary Geologic Map 22-05`, `Regional Geologic Map
   RGM-3`, `Geologic Data Map GDM-2.2010`) against the number in the
   catalog's file names. Only accessible re-issues (`PGM_22-10-…-a11y.pdf`)
   carry a PGM number, so this covers the newer maps and the RGM/GDM series.
2. **quad name + scale**: the quadrangle named in the title (`… of the
   Dana Point 7.5-minute quadrangle`, `… of the west half of the San Luis
   Obispo 30' x 60' quadrangle`) against the link text (and file name) of
   a preliminary entry at the same scale. Quad names are unique within a
   scale on the page, so no year check is needed (Ramona is listed as
   "2006 rev. 2013" while NGMDB has 2007).

Most preliminary maps link `filerequest.conservation.ca.gov/?q=<file>`,
which mails the file to an email address entered in a form, so it can't
be downloaded automatically. Those files are still the matched entry's
files: each becomes a `skipped` filereference whose reason starts with
`login_required:`, so the record rolls up to that status (#9) and the
file it is missing stays queryable.

Two publications are on no catalog page, only in the file-request index:
Map Sheet 70 (NGMDB links the CGS home page) and the superseded east half
of the Oakdale 30' x 60' sheet. `FILE_REQUEST_ONLY` lists them by hand.

`CGSDocumentResolver` handles the records that link a PGM PDF directly.
CGS moved the 2024 PGMs from `…/regional-geologic-maps/preliminary-rgm/`
to `…/preliminary-geologic-maps/` and dropped `-v1` from the names, so
NGMDB's links for Hedges, Ogilby and Picacho Peak return 404. When the
linked file is gone, the resolver looks the PGM number up in the
preliminary catalog and emits the file listed there.
"""

import logging
import re
from functools import lru_cache
from urllib.parse import urlparse

from rocktalk.parsers.cgs import (
    FILEREQUEST_HOST,
    CgsEntry,
    file_name,
    is_email_gated,
    normalize_name,
    parse_preliminary,
    parse_series_documents,
    series_from_file,
)
from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.catalog import CatalogMatch, CatalogResolver, CatalogResult
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.resolvers.http import session

log = logging.getLogger(__name__)

_TIMEOUT = (10, 60)
_HOSTS = ("www.conservation.ca.gov", "conservation.ca.gov")

PRELIMINARY_URL = "https://www.conservation.ca.gov/cgs/rgm/preliminary"
RGM_MAPS_URL = "https://www.conservation.ca.gov/cgs/rgm/maps"
GMC_URL = "https://www.conservation.ca.gov/cgs/publications/gmc"

# Generic CGS pages that NGMDB records link instead of their publication.
# Every one is resolved against the combined catalog.
ENTRY_PATHS = frozenset(
    {
        "/cgs",
        "/cgs/publications",
        "/cgs/publications/gmc",
        "/cgs/rgm",
        "/cgs/rgm/maps",
        "/cgs/rgm/preliminary",
        "/cgs/maps-data/rgm",
        "/cgs/maps-data/rgm/preliminary",
        "/cgs/about/history",
    }
)

# Publications listed on no catalog page, found by searching the CGS
# file-request index (https://filerequest.conservation.ca.gov/?q=Daggett,
# ?q=Oakdale) on 2026-11-19: (key, name, scale, year, [(role, file)], note).
FILE_REQUEST_ONLY = (
    # NGMDB 119868 links only https://www.conservation.ca.gov/cgs.
    (
        "MS-70",
        "Daggett and Minneola",
        24000,
        2026,
        [
            ("map", "MS_70_Daggett-Minneola_24k_v1_Map.pdf"),
            ("pamphlet", "MS_70_Daggett-Minneola_24k_v1_Pamphlet.pdf"),
        ],
        None,
    ),
    # NGMDB 111838. The preliminary page now lists only the full sheet.
    (
        "PGM-21-04",
        "Oakdale east half",
        100000,
        2021,
        [
            ("map", "Preliminary-RGM-Oakdale-100k-east-v1-Map.pdf"),
            ("pamphlet", "Preliminary-RGM-Oakdale-100k-east-v1-Pamphlet.pdf"),
        ],
        "superseded by PGM-22-09, the full Oakdale 30' x 60' sheet, which is a direct download",
    ),
)

# Two-part numbers are only used by the PGM series. NGMDB writes them as
# "PGM-22-10", "Preliminary Geologic Map 22-05" or (once) "Regional
# Geologic Map 22-04"; a trailing ".2007" is a revision year.
_PGM_RE = re.compile(
    r"(?:\bPGM[-\s]?|(?:Preliminary|Regional) Geologic Map\s+)(\d{2})-(\d{2})\b",
    re.IGNORECASE,
)
_RGM_RE = re.compile(
    r"Regional Geologic Map\s+(?:RGM[-\s]?|No\.?\s*)(\d+[A-Z]?)\b", re.IGNORECASE
)
_GDM_RE = re.compile(r"Geologic Data Map\s+(?:GDM[-\s]?)?(\d+)\b", re.IGNORECASE)
_MS_RE = re.compile(r"\bMap Sheet\s+(\d+)\b", re.IGNORECASE)

# "... of the Dana Point 7.5-minute quadrangle", "... of the Boucher Hill
# 7.5' quadrangle", "... of the west half of the San Luis Obispo 30' x 60'".
_TITLE_QUAD_RE = re.compile(
    r"\bof\s+(?:the\s+)?(?:(west|east|north|south)(?:ern)?\s+half\s+of\s+(?:the\s+)?)?"
    r"(.+?)\s+(7\.5|30)\s*(?:'|-minute|\s+minute)",
    re.IGNORECASE,
)


class CgsFileUnavailable(Exception):
    """A CGS file link is dead and the catalog has no direct replacement."""


def seed_series(series):
    """Normalised CGS series number from NGMDB's series field, or None."""
    if not series:
        return None
    m = _PGM_RE.search(series)
    if m:
        return f"PGM-{m.group(1)}-{m.group(2)}"
    for prefix, rx in (("RGM", _RGM_RE), ("GDM", _GDM_RE), ("MS", _MS_RE)):
        m = rx.search(series)
        if m:
            num = re.match(r"(\d+)([A-Z]?)", m.group(1).upper())
            return f"{prefix}-{int(num.group(1))}{num.group(2)}"
    return None


def quad_from_title(title):
    """(normalised quad name, scale) named by a record title, or None."""
    if not title:
        return None
    t = re.sub(r"[‘’′]", "'", title)
    m = _TITLE_QUAD_RE.search(t)
    if not m:
        return None
    half, name, minutes = m.groups()
    name = normalize_name(name)
    if half:
        name = f"{name} {half.lower()} half"
    return name, (24000 if minutes == "7.5" else 100000)


def _file_type(url):
    ext = _extension_for(url)
    if ext:
        return ext
    name = file_name(url)  # the ?q= of a file request
    return name.rsplit(".", 1)[-1].lower() if "." in name else None


def file_request_url(name):
    return f"https://{FILEREQUEST_HOST}/?q={name}"


def file_request_entries():
    """Catalog entries for FILE_REQUEST_ONLY."""
    return [
        CgsEntry(
            key=key,
            name=name,
            scale=scale,
            series=key,
            year=year,
            files=[(role, file_request_url(f)) for role, f in files],
            note=note,
        )
        for key, name, scale, year, files, note in FILE_REQUEST_ONLY
    ]


def file_request_reason(entry, role, url):
    """Skip reason for a file CGS only emails; leads with the #9 status."""
    return (
        f"login_required: {entry.key} ({entry.name}) {role} {file_name(url)!r} is a CGS "
        f"file request: it is emailed to an address entered in a form, not served for download"
    )


def match_seed(seed, entries):
    """Return (entry, method, reason). entry is None when unmatched."""
    series = seed_series(seed.series)
    by_key = {e.key: e for e in entries}
    if series and series in by_key:
        return by_key[series], "series_number", None

    quad = quad_from_title(seed.title)
    if quad is None:
        if series:
            return (
                None,
                None,
                f"no catalog entry for {series}, and the title names no quadrangle",
            )
        return None, None, "no series number and the title names no quadrangle"
    name, scale = quad

    hits = [e for e in entries if e.scale == scale and name in e.aliases]
    if len(hits) > 1:
        return None, None, "ambiguous: " + ", ".join(e.key for e in hits)
    if hits:
        entry = hits[0]
        if series and entry.series and entry.series != series:
            return (
                None,
                None,
                (f"quad name matches {entry.key}, but the record's series is {series}"),
            )
        return entry, "quad_name", None

    scale_label = "1:24,000" if scale == 24000 else "1:100,000"
    reason = f"no {scale_label} catalog entry named {name!r}"
    base = re.sub(r" (west|east|north|south) half$", "", name)
    if base != name and any(e.scale == scale and base in e.aliases for e in entries):
        reason += f" (the catalog lists only the full {base!r} sheet)"
    if series:
        reason += f"; series {series} not in the catalog"
    return None, None, reason


def _get(url):
    r = session().get(url, timeout=_TIMEOUT, allow_redirects=True)
    r.raise_for_status()
    return r


@lru_cache(maxsize=1)
def load_catalog():
    """Fetch and parse the three CGS catalog pages (once per process), plus
    the FILE_REQUEST_ONLY entries."""
    entries = []
    r = _get(PRELIMINARY_URL)
    entries += parse_preliminary(r.text, r.url)
    for url in (RGM_MAPS_URL, GMC_URL):
        r = _get(url)
        entries += parse_series_documents(r.text, r.url)
    return tuple(entries + file_request_entries())


def _is_cgs(url):
    return urlparse(url).netloc.lower() in _HOSTS


class CGSCatalogResolver(CatalogResolver):
    name = "cgs_catalog"

    def __init__(self, loader=load_catalog):
        self._load = loader

    def matches(self, url: str) -> bool:
        path = urlparse(url).path.rstrip("/").lower()
        return _is_cgs(url) and path in ENTRY_PATHS

    def resolve_catalog(self, url, seeds):
        return self.match_entries(list(self._load()), seeds)

    def match_entries(self, entries, seeds):
        matches, candidates, emitted = [], [], set()
        for seed in seeds:
            entry, method, reason = match_seed(seed, entries)
            if entry is None:
                matches.append(CatalogMatch(seed.seed_page_id, None, reason=reason))
                continue
            matches.append(
                CatalogMatch(
                    seed.seed_page_id, entry.key, method=method, reason=entry.note
                )
            )
            if entry.key not in emitted:
                emitted.add(entry.key)
                candidates += self.candidates_for_entry(entry)
        return CatalogResult(matches=matches, candidates=candidates)

    def candidates_for_entry(self, entry):
        """Every file of an entry; email-only ones are recorded as skipped."""
        out = []
        for role, url in entry.files:
            c = FileCandidate(
                url=url,
                file_type=_file_type(url),
                resolver=self.name,
                catalog_key=entry.key,
            )
            if is_email_gated(url):
                c.status, c.reason = "skipped", file_request_reason(entry, role, url)
            out.append(c)
        return out


class CGSDocumentResolver(Resolver):
    """Direct links to CGS PGM PDFs, relocated through the catalog when dead."""

    name = "cgs_document"

    def __init__(self, loader=load_catalog):
        self._load = loader

    def matches(self, url: str) -> bool:
        p = urlparse(url)
        return (
            _is_cgs(url)
            and "/cgs/documents/" in p.path.lower()
            and (series_from_file(url) or "").startswith("PGM-")
        )

    def _status(self, url):
        r = session().head(url, timeout=_TIMEOUT, allow_redirects=True)
        return r.status_code

    def resolve(self, url: str):
        status = self._status(url)
        if status < 400:
            yield FileCandidate(url=url, file_type=_file_type(url), resolver=self.name)
            return
        yield from self.relocate(url, status, self._load())

    def relocate(self, url, status, entries):
        series = series_from_file(url)
        entry = next((e for e in entries if e.series == series), None)
        direct = [u for _, u in entry.files if not is_email_gated(u)] if entry else []
        if not direct:
            where = (
                "is not in the catalog"
                if entry is None
                else "has no direct file in the catalog"
            )
            raise CgsFileUnavailable(f"{url} returned HTTP {status}; {series} {where}")
        log.info("cgs: %s returned HTTP %s, relocated to %s", url, status, direct)
        for u in direct:
            yield FileCandidate(url=u, file_type=_file_type(u), resolver=self.name)
