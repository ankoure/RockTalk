"""Resolver for Nebraska Conservation and Survey Division STATEMAP quads.

NGMDB links CSD quads in three ways, and none of them gets the GIS:
- the map sheet itself, in either of two trees on snr.unl.edu:
      .../geologysoils/digitalgeologicmaps/<Quad>_Files/<Quad>_Quad.pdf   (old: now 404)
      .../geologysoils/digitalgeologicmapscleaned/<Quad>/<Quad>_Quad.jpg  (current)
- the retired STATEMAP search page `snr.unl.edu/data/geologysoils/STATEMAP/quadsearch.aspx`
  (404), or no link at all. For those, `link_nebraska_csd.py` adds a link to the quad's
  folder in the current tree, `.../digitalgeologicmapscleaned/<Quad>/`.

CSD's STATEMAP web app (csd.unl.edu/geology/statemap/) is driven by the
`StatemapQuads` map service, whose attribute table is the real catalog.
Each row lists the quad's products as site-relative paths:
    Geo_Map    map sheet (PDF, or a JPG scan for older quads)
    Shapefile  zipped shapefile; the unit code column is `Geology`
    MapUnits   description of map units (PDF/DOC/DOCX)
    Supp_PDF   supplement / pamphlet
    Stack_Quad, Stack_Sha, Stack_Unit  the same three for stack maps, in a `<Quad>_Stk` folder

So this resolver maps any URL in either tree to its quad folder and emits
every product the catalog lists for that folder. Each URL is checked with
HEAD first, because the catalog has typos (`Roca/Roc_Quad.jpg`,
`Valley_Stk/Valley_Stk_Shapfile.zip`). On a 404 we try the folder-name
prefix and the Shapfile/Shapefile spelling. A folder that isn't in the
catalog (e.g. `Ashland_East_Stk`) is probed for CSD's usual file names.

The Image_File/World_File/Metadata fields are USGS topographic DRGs, not
geology, and are ignored.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional
from urllib.parse import urlparse

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.http import TIMEOUT, session


log = logging.getLogger(__name__)

SITE = "https://snr.unl.edu"
CLEANED_TREE = SITE + "/csd-esic/download/geologysoils/digitalgeologicmapscleaned/"
CATALOG_LAYER = (
    "https://csdgis2.unl.edu/csdgis2/rest/services/STATEMAP/StatemapQuads/MapServer/1"
)

PLAIN_FIELDS = ("Geo_Map", "Shapefile", "MapUnits", "Supp_PDF")
STACK_FIELDS = ("Stack_Quad", "Stack_Sha", "Stack_Unit")
PRODUCT_FIELDS = PLAIN_FIELDS + STACK_FIELDS

# File names CSD uses inside a quad folder, for folders the catalog doesn't list.
CONVENTIONAL_SUFFIXES = (
    "_Quad.pdf",
    "_Quad.jpg",
    "_Shapefile.zip",
    "_Geologic_Units.pdf",
    "_Geologic_Units.docx",
    "_Geologic_Units.doc",
    "_Supplement.pdf",
)

_TREE_RE = re.compile(
    r"^/csd-esic/download/geologysoils/"
    r"(?P<tree>digitalgeologicmaps|digitalgeologicmapscleaned)/"
    r"(?P<folder>[^/]+)/(?P<file>[^/]*)$",
    re.I,
)
# The product part of a CSD file name, so a wrong quad prefix can be swapped
# for the folder name ("Roc_Quad.jpg" in folder Roca -> "Roca_Quad.jpg").
_ROLE_SUFFIX_RE = re.compile(
    r"_(?:Quad|Shapefile|Shapfile|Geologic_Units|Units|Supplement)\.[A-Za-z0-9]+$",
    re.I,
)
_TIMEOUT = (10, 30)


class NebraskaCsdNotFound(Exception):
    """No file could be found for a quad folder (reason starts with a #9 status word)."""


@dataclass
class QuadFolder:
    folder: str
    quadid: str
    quadname: str
    stack: bool
    # (catalog field, site-relative path), in PRODUCT_FIELDS order
    products: list = field(default_factory=list)


def parse_url(url: str) -> Optional[tuple]:
    """Return (folder, filename) for a URL in either CSD map tree, else None.

    The old tree's `<Quad>_Files` folder becomes `<Quad>`, which is the
    folder name in the current tree. `filename` is '' for a folder URL.
    """
    p = urlparse(url)
    host = p.netloc.lower()
    if host not in ("snr.unl.edu", "www.snr.unl.edu"):
        return None
    m = _TREE_RE.match(p.path)
    if not m:
        return None
    folder = m.group("folder")
    if m.group("tree").lower() == "digitalgeologicmaps":
        folder = re.sub(r"_files$", "", folder, flags=re.I)
    if not folder:
        return None
    return folder, m.group("file")


def folder_url(folder: str) -> str:
    return CLEANED_TREE + folder + "/"


def _usable(value) -> bool:
    return bool(value) and str(value).strip() not in ("", "None")


def build_index(rows: Iterable[dict]) -> dict:
    """Index catalog rows by lower-cased folder name.

    A row can point into another quad's folder (the Whiteclay SW row's
    MapUnits is `Whiteclay_SE/Whiteclay_SE_Geologic_Units.doc`). So a
    folder is named after the row whose quad name matches the folder name,
    and only falls back to the first row that references it.
    """
    index = {}
    for row in rows:
        quadid = (row.get("QUADID") or "").strip()
        quadname = (row.get("QUADNAME") or "").strip()
        for fname in PRODUCT_FIELDS:
            path = row.get(fname)
            if not _usable(path):
                continue
            path = str(path).strip()
            parts = path.rstrip("/").split("/")
            if len(parts) < 2:
                continue
            folder = parts[-2]
            entry = index.get(folder.lower())
            if entry is None:
                entry = index[folder.lower()] = QuadFolder(
                    folder=folder,
                    quadid=quadid,
                    quadname=quadname,
                    stack=fname in STACK_FIELDS,
                )
            elif _folder_is_named(folder, quadname) and not _folder_is_named(
                folder, entry.quadname
            ):
                entry.quadid, entry.quadname = quadid, quadname
            if path not in (p for _, p in entry.products):
                entry.products.append((fname, path))
    return index


def _folder_is_named(folder: str, quadname: str) -> bool:
    base = re.sub(r"_stk$", "", folder, flags=re.I)
    return normalize_name(base) == normalize_name(quadname)


def fetch_catalog() -> list:
    """Return the StatemapQuads rows that list at least one product."""
    params = {
        "where": "1=1",
        "outFields": "QUADID,QUADNAME," + ",".join(PRODUCT_FIELDS),
        "returnGeometry": "false",
        "f": "json",
    }
    r = session().get(CATALOG_LAYER + "/query", params=params, timeout=TIMEOUT)
    r.raise_for_status()
    body = r.json()
    if "error" in body:
        raise RuntimeError(f"StatemapQuads query failed: {body['error']}")
    if body.get("exceededTransferLimit"):
        # 1,482 rows today against maxRecordCount 2000; page if this ever trips.
        raise RuntimeError("StatemapQuads query exceeded the transfer limit")
    rows = [f["attributes"] for f in body.get("features", [])]
    return [r for r in rows if any(_usable(r.get(f)) for f in PRODUCT_FIELDS)]


def _alternates(folder: str, filename: str) -> list:
    """The catalog's file name first, then typo repairs."""
    names = [filename]
    m = _ROLE_SUFFIX_RE.search(filename)
    if m:
        names.append(folder + m.group(0))
    for n in list(names):
        if re.search("shapfile", n, re.I):
            names.append(re.sub("shapfile", "Shapefile", n, flags=re.I))
    seen, out = set(), []
    for n in names:
        if n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def _is_live(url: str) -> bool:
    r = session().head(url, allow_redirects=True, timeout=_TIMEOUT)
    if r.status_code != 200:
        return False
    # A 200 HTML page here is an error page, not a product.
    return "text/html" not in (r.headers.get("Content-Type") or "").lower()


def _file_type(url: str) -> Optional[str]:
    name = urlparse(url).path.rsplit("/", 1)[-1]
    if "." not in name:
        return None
    return name.rsplit(".", 1)[-1].lower()


class NebraskaCsdResolver(Resolver):
    name = "nebraska_csd"

    def __init__(self, catalog_rows: Optional[list] = None):
        self._rows = catalog_rows
        self._index = None

    def index(self) -> dict:
        if self._index is None:
            rows = self._rows if self._rows is not None else fetch_catalog()
            self._index = build_index(rows)
        return self._index

    def matches(self, url: str) -> bool:
        return parse_url(url) is not None

    def _candidates(self, folder: str, filename: str) -> list:
        """[(folder, filename)] to try, catalog products first."""
        entry = self.index().get(folder.lower())
        if entry is not None:
            folder = entry.folder
            wanted = [tuple(p.rsplit("/", 2)[-2:]) for _, p in entry.products]
        else:
            wanted = [(folder, folder + s) for s in CONVENTIONAL_SUFFIXES]
        if filename and filename.lower() not in {f.lower() for _, f in wanted}:
            wanted.append((folder, filename))
        return wanted

    def resolve(self, url: str):
        parsed = parse_url(url)
        if parsed is None:
            return
        folder, filename = parsed
        emitted = set()
        for f_folder, f_name in self._candidates(folder, filename):
            for name in _alternates(f_folder, f_name):
                candidate = CLEANED_TREE + f_folder + "/" + name
                if candidate.lower() in emitted:
                    break
                if _is_live(candidate):
                    if name != f_name:
                        log.info(
                            "nebraska_csd: %s/%s not found; using %s",
                            f_folder,
                            f_name,
                            name,
                        )
                    emitted.add(candidate.lower())
                    yield FileCandidate(
                        url=candidate,
                        file_type=_file_type(candidate),
                        resolver=self.name,
                    )
                    break
            else:
                log.warning("nebraska_csd: no live file for %s/%s", f_folder, f_name)
        if not emitted:
            raise NebraskaCsdNotFound(
                f"dead_link: no CSD file found in quad folder {folder!r} (from {url})"
            )


# --- Matching NGMDB records to catalog quads (used by link_nebraska_csd.py) ---

_DIRECTIONS = {
    "north": "n",
    "south": "s",
    "east": "e",
    "west": "w",
    "northeast": "ne",
    "northwest": "nw",
    "southeast": "se",
    "southwest": "sw",
}
# "...of the <quad> [, Nebraska] [7.5 minute|7.5'] quadrangle..." after normalising.
_QUAD_PHRASE_RE = re.compile(
    r"\bof the (?P<quad>.+?)(?: nebraska)?(?: 75(?: minute)?)?(?: quadrangle\b|$)"
)


def normalize_name(text: str) -> str:
    """Lower-case, drop punctuation, abbreviate compass words."""
    text = text.lower().replace("’", "").replace("'", "").replace("7.5", "75")
    words = re.sub(r"[^a-z0-9]+", " ", text).split()
    return " ".join(_DIRECTIONS.get(w, w) for w in words)


def quad_phrase(title: str) -> Optional[str]:
    """The normalised quad name in an NGMDB title, e.g. 'hire sw'."""
    m = _QUAD_PHRASE_RE.search(normalize_name(title))
    return m.group("quad").strip() if m else None


def is_stack_title(title: str) -> bool:
    return normalize_name(title).startswith("stack map")


@dataclass
class QuadMatch:
    folder: Optional[str]
    method: (
        str  # 'catalog', 'stack_convention', 'no_match', 'ambiguous', 'no_quad_name'
    )
    detail: str = ""


def match_record(title: str, index: dict) -> QuadMatch:
    """Match an NGMDB title to a catalog quad folder by exact quad name.

    Stack-map records ("Stack Map of the X Quadrangle") go to the stack
    folder. If the catalog lists none, use `<plain folder>_Stk`, which is
    CSD's convention (the resolver then probes the usual file names).
    """
    phrase = quad_phrase(title)
    if not phrase:
        return QuadMatch(None, "no_quad_name", f"no quad name in title {title!r}")
    stack = is_stack_title(title)
    same_name = [e for e in index.values() if normalize_name(e.quadname) == phrase]
    hits = {e.folder for e in same_name if e.stack == stack}
    if len(hits) == 1:
        return QuadMatch(hits.pop(), "catalog", phrase)
    if len(hits) > 1:
        return QuadMatch(None, "ambiguous", f"{phrase!r} -> {sorted(hits)}")
    if stack:
        plain = {e.folder for e in same_name if not e.stack}
        if len(plain) == 1:
            return QuadMatch(plain.pop() + "_Stk", "stack_convention", phrase)
    return QuadMatch(None, "no_match", f"no catalog quad named {phrase!r}")
