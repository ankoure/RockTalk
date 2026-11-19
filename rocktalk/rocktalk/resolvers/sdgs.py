"""Resolver for South Dakota Geological Survey links on the dead host.

NGMDB links 28 of the 31 SDGS records to `www.sdgs.usd.edu/pubs/...`,
which now returns 404 for every file. The files moved to
`sddenr.net/pubs/`, which serves IIS directory listings:

    https://sddenr.net/pubs/pdf/        GQ24K-01_2006.pdf, AM-37_2019.pdf, ...
    https://sddenr.net/pubs/gisfiles/   GQ24K-01_2006.zip, UR-92.zip, ...

They were renamed in the move, so the old path doesn't map straight across:

- PDFs: `pubs/pdf/GQ24K-01_20060814.pdf` is now `GQ24K-01_2006.pdf`. The
  publication ID (`GQ24K-01`) is the stable part, so we parse it out and
  find the listing entry with the same ID.
- GIS zips: `pubs/other/Rapid_City_West.zip` is now
  `gisfiles/GQ24K-01_2006.zip`. The old names are quad names with no ID, so
  `_OTHER_ZIP_IDS` maps them. Each entry comes from an NGMDB fact page that
  links the zip next to its ID-named PDF. The dead host is a closed set:
  new records link `sddenr.net` directly, and those go to
  DirectFileResolver.

The ID can carry a different year on the PDF and the zip (`GQ24K-35_2022.pdf`
but `GQ24K-35_2020.zip`), so we match on ID only. When an ID has several
entries we skip `*old` copies and take the last one in sorted order.

A URL we can't map raises `SdgsFileUnavailable` with a reason. Examples are
`UR-92-Plates.pdf`, which has no separate counterpart, or an ID missing from
the listing. The resolver worker logs the reason.
"""

import re
from urllib.parse import unquote, urljoin, urlparse

import requests

from rocktalk.resolvers.base import FileCandidate, Resolver


_DEAD_HOSTS = {"www.sdgs.usd.edu", "sdgs.usd.edu"}
_INDEX = {
    "pdf": "https://sddenr.net/pubs/pdf/",
    "zip": "https://sddenr.net/pubs/gisfiles/",
}
_TIMEOUT = (10, 60)

# Publication IDs: GQ24K-01, GQ250K-2, AM-37, UR-92, B-41, G-11.
_ID_RE = r"(?:GQ24K|GQ250K|GQ62K|AM|UR|B|G)-\d+"
# Old PDF names: the ID, then an optional `_<date>`, and nothing else.
# `UR-92-Plates.pdf` has an extra suffix, so it doesn't match.
_OLD_PDF_RE = re.compile(rf"^({_ID_RE})(?:_\d+)?\.pdf$", re.IGNORECASE)
_HREF_RE = re.compile(r'href="([^"]+)"', re.IGNORECASE)

# `pubs/other/<name>.zip` (lowercased stem) -> publication ID, taken from
# the PDF each NGMDB fact page links next to the zip. The superseded
# Deadwood South (107417) and Spearfish (107419) records link the same zip
# URL as their replacements, so they map to the current ID.
_OTHER_ZIP_IDS = {
    "rapid_city_west": "GQ24K-01",     # 61593
    "rockerville": "GQ24K-03",         # 61595
    "custer": "GQ24K-04",              # 61596
    "blackhawk": "GQ24K-05",           # 96362
    "maurice": "GQ24K-07",             # 96363
    "pactola_dam": "GQ24K-08",         # 96364
    "jewel_cave": "GQ24K-09",          # 96365
    "piedmont": "GQ24K-10",            # 96366, 114407
    "deadwood_south": "GQ24K-13",      # 107417, 114409
    "hermosa": "GQ24K-17",             # 107416
    "spearfish": "GQ24K-21",           # 107419, 114408
    "tilford": "GQ24K-22",             # 107420
    "rapid_city_east": "GQ24K-28",     # 114395
    "signal_hill": "GQ24K-29",         # 114396
    "pringle": "GQ24K-30",             # 114398
    "nemo": "GQ24K-31",                # 114399
    "fourmile": "GQ24K-32",            # 114402
    "deerfield": "GQ24K-33",           # 114404
    "nahant": "GQ24K-34",              # 114403
    "minnesota_ridge": "GQ24K-35",     # 114401
    "deadman_mountain": "GQ24K-36",    # 114405
    "martin_250k": "GQ250K-2",         # 114400
    "mcintosh_250k": "GQ250K-3",       # 114406
    "mccook_aquifer_materials": "AM-37",  # 114397
    "ur-92-gis": "UR-92",              # 107457
}


class SdgsFileUnavailable(Exception):
    """The dead-host URL has no counterpart on sddenr.net."""


def _basename(url):
    return unquote(urlparse(url).path.rsplit("/", 1)[-1])


def publication_id(url):
    """Return (publication ID, kind) for an old SDGS URL, or (None, kind).

    kind is "pdf" or "zip", from the old path; None if neither.
    """
    path = urlparse(url).path.lower()
    name = _basename(url)
    if path.startswith("/pubs/pdf/") and name.lower().endswith(".pdf"):
        m = _OLD_PDF_RE.match(name)
        return (m.group(1).upper() if m else None), "pdf"
    if path.startswith("/pubs/other/") and name.lower().endswith(".zip"):
        return _OTHER_ZIP_IDS.get(name[:-4].lower()), "zip"
    return None, None


def parse_index(html, base_url):
    """Absolute file URLs from an IIS directory listing (subdirs dropped)."""
    urls = []
    for href in _HREF_RE.findall(html):
        url = urljoin(base_url, href)
        if url.startswith(base_url) and not url.endswith("/"):
            urls.append(url)
    return urls


def pick(listing, pub_id, ext):
    """The listing URL for `pub_id` with extension `ext`, or None."""
    pattern = re.compile(rf"^{re.escape(pub_id)}(?:_[^.]*)?\.{ext}$", re.IGNORECASE)
    hits = [u for u in listing if pattern.match(_basename(u))]
    current = [u for u in hits if not _basename(u).rsplit(".", 1)[0].lower().endswith("old")]
    hits = current or hits
    return sorted(hits, key=lambda u: _basename(u).lower())[-1] if hits else None


class SdgsResolver(Resolver):
    name = "sdgs"

    def __init__(self):
        self._listings = {}

    def matches(self, url: str) -> bool:
        return urlparse(url).netloc.lower() in _DEAD_HOSTS

    def _listing(self, kind):
        if kind not in self._listings:
            r = requests.get(_INDEX[kind], timeout=_TIMEOUT)
            r.raise_for_status()
            self._listings[kind] = parse_index(r.text, _INDEX[kind])
        return self._listings[kind]

    def resolve(self, url: str):
        pub_id, kind = publication_id(url)
        if kind is None:
            raise SdgsFileUnavailable(f"{url}: not a pubs/pdf or pubs/other file on the dead SDGS host")
        if pub_id is None:
            raise SdgsFileUnavailable(f"{url}: no known sddenr.net publication ID for {_basename(url)}")

        found = pick(self._listing(kind), pub_id, kind)
        if found is None:
            raise SdgsFileUnavailable(f"{url}: {pub_id} not listed in {_INDEX[kind]}")
        yield FileCandidate(url=found, file_type=kind, resolver=self.name)
