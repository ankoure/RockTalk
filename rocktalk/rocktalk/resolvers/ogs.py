"""Oklahoma Geological Survey: Oklahoma Geologic Quadrangle maps (issue #24).

All 81 OGS records in NGMDB are OGQ maps. They link:

- `www.ou.edu/ogs` (54), the survey home page, with no files for the map
- `www.ou.edu/ogs/maps/ogq` (21, plus 1 with a trailing slash), the OGQ
  catalog: a `GIS` zip and a `Color` PDF per series number
- a single `OGQ-NN_<Name>_<scale>.pdf` (5)

The first two go through `OgsOgqCatalogResolver`, which always reads the
catalog page and matches each linking record to one OGQ entry:

1. **series number**: NGMDB's series is `Oklahoma Geologic Quadrangle OGQ-96`
   (sometimes a bare `105`, once the typo `OGC-87`). The entry with that
   number is accepted when its quad name (and size, when both say) agrees
   with the record title.
2. **quad name**: otherwise, the one entry whose quad name and size agree
   with the title. NGMDB swaps OGQ-61 and OGQ-62 (Collinsville / Sperry);
   the publisher's zips (`OGQ-61_Sperry_24K/`) confirm the catalog, so
   the title wins. Several entries share a name (Woodward 30x60 and the
   Woodward 2-degree sheet), so a name that still fits more than one entry
   is reported as ambiguous rather than guessed.

Direct PDF links go through `OgsOgqFileResolver`: it keeps the PDF and
adds the GIS zip from the same catalog entry, which `direct_file` would
miss (OGQ-98, 104 and 105 have one).

Per entry we take every `GIS` zip plus the `Color` PDF; the black-and-white
scans are only used when there is no color PDF (OGQ-13 to 16).
"""

import logging
import re
from urllib.parse import urlparse

from rocktalk.parsers.ogs import normalize_number, parse_ogq_catalog, quad_name
from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.catalog import (
    CatalogMatch,
    CatalogResolver,
    CatalogResult,
    candidates_for,
)
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.resolvers.http import TIMEOUT, session


log = logging.getLogger(__name__)

CATALOG_URL = "https://www.ou.edu/ogs/maps/ogq"
_HOSTS = ("ou.edu", "www.ou.edu")
_HOME_PATH = "/ogs"
_CATALOG_PATHS = ("/ogs/maps/ogq", "/ogs/maps/ogq.html")

# "Oklahoma Geologic Quadrangle OGQ-96", "... 105", "... OGC-87" (typo).
_SERIES_RE = re.compile(
    r"oklahoma\s+geologic(?:al)?\s+quadrangle\s+(?:OG[QC][\s-]*)?(\d+[A-Z]?)\s*$",
    re.IGNORECASE,
)
# OGQ-96_Miami_NW_24K.pdf, OGQ-93-GIS.zip, OGQ-50.zip, OGQ-18S1-bw.pdf
_FILE_RE = re.compile(r"^OGQ-(\d+[A-Z]?)(?=[-_.S])", re.IGNORECASE)


def series_number(series):
    """OGQ number from an NGMDB series string, or None."""
    m = _SERIES_RE.search((series or "").strip())
    return normalize_number(m.group(1)) if m else None


def select_files(entry):
    """(role, url) to download for an entry: GIS + color, else the BW scans."""
    gis = [f for f in entry.files if f[0] == "gis"]
    color = [f for f in entry.files if f[0] == "color"]
    bw = [f for f in entry.files if f[0].endswith("bw")]
    return gis + (color or bw)


def _same_quad(title_name, entry):
    """True when the title's (name, kind) fits the entry's citation."""
    name, kind = title_name
    e_name, e_kind = quad_name(entry.description)
    if not name or name != e_name:
        return False
    return kind is None or e_kind is None or kind == e_kind


def match_seed(seed, entries):
    """Return (entry, method, reason). entry is None when unmatched."""
    by_number = {e.number: e for e in entries}
    number = series_number(seed.series)
    title_name = quad_name(seed.title or "")
    numbered = by_number.get(number) if number else None

    if numbered is not None:
        if title_name[0] is None:
            # Nothing to check against; the series number is all we have.
            return numbered, "series_number_unverified", None
        if _same_quad(title_name, numbered):
            return numbered, "series_number", None

    if title_name[0] is None:
        if number:
            return (
                None,
                None,
                f"OGQ-{number} is not in the catalog and the title names no quadrangle",
            )
        return (
            None,
            None,
            f"series {seed.series!r} has no OGQ number and the title names no quadrangle",
        )

    named = [e for e in entries if _same_quad(title_name, e)]
    if len(named) == 1:
        if numbered is not None:
            log.info(
                "OGQ-%s is %r in the catalog; matched %r by title to %s instead",
                number,
                quad_name(numbered.description)[0],
                title_name[0],
                named[0].key,
            )
            return named[0], "quad_name_series_conflict", None
        return named[0], "quad_name", None
    if len(named) > 1:
        return None, None, "ambiguous: " + ", ".join(e.key for e in named)

    if numbered is not None:
        return (
            None,
            None,
            (
                f"catalog OGQ-{number} is {quad_name(numbered.description)[0]!r}, "
                f"title names {title_name[0]!r}, and no entry has that name"
            ),
        )
    if number:
        return (
            None,
            None,
            f"OGQ-{number} is not in the catalog and no entry is named {title_name[0]!r}",
        )
    return (
        None,
        None,
        f"series {seed.series!r} is not an OGQ number and no entry is named {title_name[0]!r}",
    )


def _fetch_entries(url=CATALOG_URL):
    r = session().get(url, timeout=TIMEOUT, allow_redirects=True)
    r.raise_for_status()
    return parse_ogq_catalog(r.text, r.url)


def _host_path(url):
    p = urlparse(url)
    return p.netloc.lower(), p.path.rstrip("/").lower()


def _file_identity(url):
    """Compare file URLs across http/https and www/bare hosts."""
    p = urlparse(url)
    host = p.netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    return host, p.path


class OgsOgqCatalogResolver(CatalogResolver):
    """The OGS home page and the OGQ catalog page -> one OGQ entry per record."""

    name = "ogs_ogq"

    def matches(self, url: str) -> bool:
        host, path = _host_path(url)
        return host in _HOSTS and (path == _HOME_PATH or path in _CATALOG_PATHS)

    def resolve_catalog(self, url, seeds):
        # The home page has no file links, so both URLs read the catalog.
        return self.match_entries(_fetch_entries(), seeds)

    def match_entries(self, entries, seeds):
        matches, candidates, emitted = [], [], set()
        for seed in seeds:
            entry, method, reason = match_seed(seed, entries)
            if entry is None:
                matches.append(CatalogMatch(seed.seed_page_id, None, reason=reason))
                continue
            files = select_files(entry)
            if not files:
                matches.append(
                    CatalogMatch(
                        seed.seed_page_id,
                        None,
                        reason=f"catalog entry {entry.key} has no downloadable files",
                    )
                )
                continue
            matches.append(CatalogMatch(seed.seed_page_id, entry.key, method=method))
            if entry.key not in emitted:
                emitted.add(entry.key)
                candidates += candidates_for(
                    entry.key, [(_extension_for(u), u) for _, u in files], self.name
                )
        return CatalogResult(matches=matches, candidates=candidates)


class OgsOgqFileResolver(Resolver):
    """A direct OGQ file link -> that file plus the rest of its catalog entry.

    The linked file is always emitted. The catalog lookup only adds
    siblings, so if it fails the record still gets what NGMDB linked.
    """

    name = "ogs_ogq_file"

    def __init__(self, fetch_entries=_fetch_entries):
        self._fetch_entries = fetch_entries
        self._entries = None

    @staticmethod
    def _number(url):
        p = urlparse(url)
        host = p.netloc.lower()
        if not (host in _HOSTS or host == "ogs.ou.edu"):
            return None
        m = _FILE_RE.match(p.path.rsplit("/", 1)[-1])
        return normalize_number(m.group(1)) if m else None

    def matches(self, url: str) -> bool:
        return _extension_for(url) is not None and self._number(url) is not None

    def _entry(self, number):
        if self._entries is None:
            self._entries = {e.number: e for e in self._fetch_entries()}
        return self._entries.get(number)

    def resolve(self, url: str):
        yield FileCandidate(url=url, file_type=_extension_for(url), resolver=self.name)

        number = self._number(url)
        try:
            entry = self._entry(number)
        except Exception as e:
            log.warning("OGQ catalog unavailable, keeping only %s: %s", url, e)
            return
        if entry is None:
            log.info("OGQ-%s not in the catalog; keeping only %s", number, url)
            return

        linked = _file_identity(url)
        for _, sibling in select_files(entry):
            if _file_identity(sibling) != linked:
                yield FileCandidate(
                    url=sibling, file_type=_extension_for(sibling), resolver=self.name
                )
