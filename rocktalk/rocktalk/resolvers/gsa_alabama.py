"""Geological Survey of Alabama quadrangle maps (issue #43).

NGMDB links 10 GSA Quadrangle Series records to one page:

    https://www.ogb.state.al.us/gsa/geologic/mapping   (8 records)
    https://www.gsa.state.al.us/gsa/geologic/mapping   (2 records)

That page is an AngularJS app shell with no static links. The app's
`GeologicMappingController` loads `/GeoJson/geo_maps.json`: one entry per
quadrangle,

    {"PubID": "QS46", "quad": "Cottondale", "title": "...",
     "map": "QS46_Plate 1.pdf", "explanation": "QS46_Plate 2.pdf",
     "geodb": "QS46_DB.zip", "shapefiles": "QS46_SHP.zip",
     "metadata": "QS46-metadata.txt", "readme": "QS46_readme.pdf"}

and the template links each file as `/img/Geological/Quads/<PubID>/<file>`.
Missing files are filled with a placeholder, `QS.txt` ("The GIS for this
map is still under construction") or `Explanation.txt`, which we skip.

`GsaAlabamaCatalogResolver` matches each linking record by the number in
its series ("Quadrangle Series 46" / "Quadrangle Map Series 70" -> QS46 /
QS70) and checks that the catalog's quad name appears in the record title.
Both hosts serve the same files; candidates use www.gsa.state.al.us.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import quote, urlparse

from rocktalk.resolvers.base import FileCandidate
from rocktalk.resolvers.catalog import CatalogMatch, CatalogResolver, CatalogResult
from rocktalk.resolvers.direct_file import file_type_for
from rocktalk.resolvers.http import TIMEOUT, session


CATALOG = "gsa_alabama_quads"
BASE = "https://www.gsa.state.al.us"
CATALOG_JSON_URL = f"{BASE}/GeoJson/geo_maps.json"
FILE_URL = BASE + "/img/Geological/Quads/{pub_id}/{name}"

_HOSTS = {
    "www.gsa.state.al.us",
    "gsa.state.al.us",
    "www.ogb.state.al.us",
    "ogb.state.al.us",
}
_PATH_RE = re.compile(r"^/gsa/geologic/mapping/?$", re.I)
_SERIES_RE = re.compile(r"quadrangle\s+(?:map\s+)?series\s*(?:no\.?\s*)?(\d+)", re.I)
# Emitted in this order; duplicates (explanation == map) are dropped.
ROLES = ("geodb", "shapefiles", "map", "explanation", "metadata", "readme")
PLACEHOLDERS = frozenset({"qs.txt", "explanation.txt"})


def is_catalog_url(url) -> bool:
    p = urlparse(url)
    return (p.hostname or "").lower() in _HOSTS and _PATH_RE.match(p.path) is not None


def pub_id_from_series(series):
    m = _SERIES_RE.search(series or "")
    return f"QS{int(m.group(1))}" if m else None


def _quad_key(name):
    return re.sub(r"[^a-z0-9]", "", (name or "").lower().replace("mount", "mt"))


@dataclass
class QuadEntry:
    pub_id: str
    quad: str
    title: str
    files: list = field(default_factory=list)  # [(role, url)]

    def candidates(self):
        return [
            FileCandidate(
                url=url,
                file_type=file_type_for(url),
                resolver=CATALOG,
                catalog_key=self.pub_id,
            )
            for _role, url in self.files
        ]


def parse_catalog(entries):
    """geo_maps.json payload -> {PubID (upper): QuadEntry}."""
    out = {}
    for e in entries or []:
        pub_id = (e.get("PubID") or "").strip()
        if not pub_id:
            continue
        files, seen = [], set()
        for role in ROLES:
            name = (e.get(role) or "").strip()
            if not name or name.lower() in PLACEHOLDERS or name in seen:
                continue
            seen.add(name)
            files.append(
                (role, FILE_URL.format(pub_id=quote(pub_id), name=quote(name)))
            )
        out[pub_id.upper()] = QuadEntry(
            pub_id, (e.get("quad") or "").strip(), (e.get("title") or "").strip(), files
        )
    return out


def fetch_catalog():
    r = session().get(CATALOG_JSON_URL, timeout=TIMEOUT)
    r.raise_for_status()
    r.encoding = "utf-8-sig"  # served with a BOM
    return parse_catalog(r.json())


def match_record(series, title, catalog):
    """(entry or None, method, reason)."""
    pub_id = pub_id_from_series(series)
    if pub_id is None:
        return None, None, f"no Quadrangle Series number in series {series!r}"
    entry = catalog.get(pub_id.upper())
    if entry is None:
        return None, None, f"{pub_id} is not in geo_maps.json"
    if not entry.files:
        return None, None, f"{pub_id} lists no files in geo_maps.json"
    reason = None
    if entry.quad and _quad_key(entry.quad) not in _quad_key(title):
        reason = f"catalog quad {entry.quad!r} not in record title {title!r}"
    return entry, "series_number", reason


class GsaAlabamaCatalogResolver(CatalogResolver):
    name = CATALOG

    def __init__(self, fetch=fetch_catalog):
        self._fetch = fetch
        self._catalog = None

    def matches(self, url: str) -> bool:
        return is_catalog_url(url)

    def catalog(self):
        if self._catalog is None:
            self._catalog = self._fetch()
        return self._catalog

    def resolve_catalog(self, url, seeds) -> CatalogResult:
        catalog = self.catalog()
        matches, candidates, seen = [], [], set()
        for seed in seeds:
            entry, method, reason = match_record(seed.series, seed.title, catalog)
            if entry is None:
                matches.append(CatalogMatch(seed.seed_page_id, None, reason=reason))
                continue
            matches.append(
                CatalogMatch(
                    seed.seed_page_id, entry.pub_id, method=method, reason=reason
                )
            )
            for c in entry.candidates():
                if c.url not in seen:
                    seen.add(c.url)
                    candidates.append(c)
        return CatalogResult(matches=matches, candidates=candidates)
