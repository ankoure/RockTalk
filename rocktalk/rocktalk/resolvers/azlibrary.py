"""Resolver for the AZGS Document Repository (AZLibrary).

NGMDB links newer Arizona Geological Survey maps as
    https://library.azgs.arizona.edu/item/<collection id>
e.g. `ADGM-1726675994158-938`. That page is a React app; the data
comes from `https://data.azgs.arizona.edu/api/v1`:

- `metadata/<collection id>` returns JSON with
  `data.metadata.files = [{"name": ..., "type": ...}]`. Types seen:
  `gisdata:gems2` (`*.gdb.zip`, a GeMS file geodatabase),
  `gisdata:layers` (`*.kmz`), `documents` (map and pamphlet PDFs),
  `metadata` (`*-metadata.xml`). Unknown ids return 404.
- `collections/<collection id>/<file name>` downloads one file. This is
  the URL the site's file list uses, and it responds in about a second.
  The whole-collection gzip (`collections/<collection id>`) can take
  over 40 s just to answer, so we don't use it.

We yield every listed file: GIS data first, then documents, then the
rest. Private, unknown, or empty collections raise
`AZLibraryItemUnavailable` with a reason.
"""

import re
from urllib.parse import quote, urlparse

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.http import session


API = "https://data.azgs.arizona.edu/api/v1"
_HOSTS = {"library.azgs.arizona.edu"}
_ITEM_RE = re.compile(r"/item/([^/?#]+)")
_TIMEOUT = (10, 60)


class AZLibraryItemUnavailable(Exception):
    """The collection can't be found or has no downloadable files."""


def collection_id(url: str):
    m = _ITEM_RE.search(urlparse(url).path)
    return m.group(1) if m else None


def file_url(coll_id: str, name: str) -> str:
    return f"{API}/collections/{quote(coll_id, safe='')}/{quote(name, safe='')}"


def _extension_of(name):
    if not name or "." not in name:
        return None
    return name.rsplit(".", 1)[-1].lower()[:32]


def _rank(f):
    t = (f.get("type") or "").lower()
    if t.startswith("gisdata"):
        return 0
    if t == "documents":
        return 1
    return 2


def select_files(files):
    """Order the file list GIS-first; drop entries without a name."""
    usable = [f for f in files or [] if f.get("name")]
    return sorted(usable, key=_rank)  # stable: keeps API order within a rank


class AZLibraryResolver(Resolver):
    name = "azlibrary"

    def matches(self, url: str) -> bool:
        host = urlparse(url).netloc.lower()
        return host in _HOSTS and collection_id(url) is not None

    def resolve(self, url: str):
        coll_id = collection_id(url)
        if coll_id is None:
            return

        r = session().get(f"{API}/metadata/{quote(coll_id, safe='')}", timeout=_TIMEOUT)
        if r.status_code == 404:
            raise AZLibraryItemUnavailable(f"collection {coll_id} not found (HTTP 404)")
        r.raise_for_status()
        meta = ((r.json() or {}).get("data") or {}).get("metadata") or {}

        if meta.get("private"):
            raise AZLibraryItemUnavailable(f"collection {coll_id} is private")
        chosen = select_files(meta.get("files"))
        if not chosen:
            raise AZLibraryItemUnavailable(f"collection {coll_id} lists no files")

        for f in chosen:
            yield FileCandidate(
                url=file_url(coll_id, f["name"]),
                file_type=_extension_of(f["name"]),
                resolver=self.name,
            )
