"""Relocate dead Louisiana Geological Survey 24k map links (issue #22).

NGMDB links every LGS 1:24,000 surface-geology quad to a file under
`www.lsu.edu/lgs/maps/`, e.g.

    .../24k-Geology/batonrougewestsurfacegeology.pdf        (map PDF)
    .../24k-Geology/updates/ballsurfacegeology.pdf          (revised map)
    .../24k-Geology/3109237_ball_surface_geology.zip        (shapefiles)
    .../maps/3109238_green_gables_surface_geology.zip

All of these now return 404. LGS moved the files to Box and indexes them
in a hosted table behind the "24k surface maps" ArcGIS app:

    LGS_24k_geology_links/FeatureServer/0
        region, quadrangle, map_url, shapefile_url, pamphlet_url

The resolver works from the dead URL alone. The quad name is in the
basename, so we normalise both sides to lowercase alphanumerics
("baton_rouge_west" == "batonrougewest" == "Baton Rouge West") and look
the quad up in the table. A few NGMDB basenames misspell the quad; those
go through `_ALIASES`.

Each NGMDB link maps to its own replacement, so the PDF link and the
shapefile link of one record don't race for the same filereference URL:

    *.pdf -> map_url (+ pamphlet_url when it is a link)
    *.zip -> shapefile_url

Box shared links are turned into direct downloads by `resolvers.box`.
Anything we can't relocate raises `LgsLinkUnavailable` with a reason,
which the resolver worker logs.
"""

import os
import re
from urllib.parse import urlparse

import requests

from ngmdb.resolvers import box
from ngmdb.resolvers.base import FileCandidate, Resolver


INDEX_URL = (
    "https://services2.arcgis.com/njxlOVQKvDzk10uN/arcgis/rest/services/"
    "LGS_24k_geology_links/FeatureServer/0/query"
)
_INDEX_PARAMS = {"where": "1=1", "outFields": "*", "returnGeometry": "false", "f": "json"}
_TIMEOUT = (10, 60)

_HOSTS = {"www.lsu.edu", "lsu.edu"}
_PATH_PREFIX = "/lgs/maps/"
_EXTENSIONS = (".pdf", ".zip")

# NGMDB basename key -> index quadrangle key, for spellings that differ.
_ALIASES = {
    "lacomb": "lacombe",
    "buehler": "buhler",
    "freyburg": "fryeburg",
    "pontchatoula": "ponchatoula",
    "pontchatoulane": "ponchatoulane",
}


class LgsLinkUnavailable(Exception):
    """The dead LGS link has no replacement in the LGS index."""


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def quad_key(url: str):
    """Normalised quad name from a dead LGS file URL, or None.

    `3109237_ball_surface_geology.zip` -> `ball`,
    `waldheimsurfacegeology2.pdf` -> `waldheim`, `hammond.zip` -> `hammond`.
    """
    name = os.path.basename(urlparse(url).path).lower()
    stem, ext = os.path.splitext(name)
    if ext not in _EXTENSIONS:
        return None
    stem = re.sub(r"^\d+_", "", stem)  # USGS 7.5' cell id prefix
    stem = re.sub(r"_?surface_?geology.*$", "", stem)
    key = _norm(stem)
    return _ALIASES.get(key, key) or None


def _box_link(value):
    """`pamphlet_url` sometimes holds prose ("Open File - Shapefiles not
    yet available") instead of a link."""
    return value if box.is_box_shared_link(value) else None


class LgsIndexResolver(Resolver):
    name = "lgs_index"

    def __init__(self):
        self._index = None

    def matches(self, url: str) -> bool:
        p = urlparse(url)
        return (
            p.netloc.lower() in _HOSTS
            and p.path.lower().startswith(_PATH_PREFIX)
            and p.path.lower().endswith(_EXTENSIONS)
        )

    def _load_index(self):
        """{quad key: attributes}. Fetched once per resolver instance."""
        if self._index is None:
            r = requests.get(INDEX_URL, params=_INDEX_PARAMS, timeout=_TIMEOUT)
            r.raise_for_status()
            body = r.json()
            if "error" in body:
                raise RuntimeError(f"LGS index query failed: {body['error']}")
            self._index = {
                _norm(f["attributes"].get("quadrangle")): f["attributes"]
                for f in body.get("features", [])
                if f.get("attributes", {}).get("quadrangle")
            }
        return self._index

    def lookup(self, url: str):
        key = quad_key(url)
        row = self._load_index().get(key) if key else None
        if row is None:
            raise LgsLinkUnavailable(f"no LGS index row for quad {key!r} (from {url})")
        return row

    def resolve(self, url: str):
        row = self.lookup(url)
        quad = row["quadrangle"]
        if urlparse(url).path.lower().endswith(".zip"):
            wanted = [_box_link(row.get("shapefile_url"))]
            if not wanted[0]:
                note = row.get("pamphlet_url") if not _box_link(row.get("pamphlet_url")) else None
                raise LgsLinkUnavailable(
                    f"LGS index has no shapefile for {quad}" + (f": {note}" if note else "")
                )
        else:
            wanted = [_box_link(row.get("map_url")), _box_link(row.get("pamphlet_url"))]
            if not wanted[0]:
                raise LgsLinkUnavailable(f"LGS index has no map PDF for {quad}")

        for shared in filter(None, wanted):
            f = box.resolve_shared_link(shared)
            yield FileCandidate(url=f.download_url, file_type=f.extension, resolver=self.name)
