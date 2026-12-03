"""Resolver for NPS IRMA DataStore references (Geologic Resources Inventory).

NGMDB links GRI digital maps as DataStore profile pages:
    https://irma.nps.gov/DataStore/Reference/Profile/<reference id>

The profile HTML is a JS app, so we go through the public REST API
(no key needed):

1. `ReferenceCodeSearch?q=<id>` returns reference metadata, including
   `mostRecentVersion`. NGMDB often links a 2013-era reference that GRI
   has since superseded (e.g. DINO 1038936 -> 2302704), so we follow it.
2. `Reference/<id>/DigitalFiles` lists the attached files, each with a
   `downloadLink` (`irma.nps.gov/DataStore/DownloadFile/<resource id>`).
   This is the v7 path; the v4 equivalent returns 404.

From the file list we keep one vector package and the two PDFs that matter
for unit descriptions:

- the GIS package: `*_gdb_pro.zip`, then `*_gdb.zip`, `*_gpkg.zip`,
  `*_shp.zip`. All hold the same GRI data (`<park>glg` polygons plus the
  non-spatial `<park>unit` table), so one is enough.
- `*_geology.pdf`, the "Ancillary Map Information Document" with the
  full unit descriptions (the gdb has no description column)
- `*_gis_readme.pdf`, which documents the GRI schema

PDF names don't always share the GIS prefix (`blca-cure_geology.pdf`
next to `blca_cure_geology_gdb.zip`, `grsa_geology.pdf` on the GSAM
reference), so we match on suffix rather than park code.

References that are withdrawn or not public (search returns `[]`,
DigitalFiles returns 403) raise `NpsReferenceUnavailable` with a reason,
which the resolver worker logs.
"""

import re
from urllib.parse import urlparse

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.http import TIMEOUT, session


_PROFILE_RE = re.compile(r"/DataStore/Reference/Profile/(\d+)", re.IGNORECASE)
_API = "https://irmaservices.nps.gov/datastore/v7/rest"

# Preference order for the single vector package we keep.
_VECTOR_SUFFIXES = ("_gdb_pro.zip", "_gdb.zip", "_gpkg.zip", "_shp.zip")
_PDF_SUFFIXES = ("_geology.pdf", "_gis_readme.pdf")


class NpsReferenceUnavailable(Exception):
    """The reference has no publicly downloadable files."""


def _extension_of(name):
    if not name or "." not in name:
        return None
    return name.rsplit(".", 1)[-1].lower()[:32]


def reference_id(url: str):
    m = _PROFILE_RE.search(urlparse(url).path)
    return int(m.group(1)) if m else None


def select_files(files):
    """Pick the vector package and GRI PDFs out of a DigitalFiles list.

    Returns the chosen file dicts in a stable order (vector first). If
    nothing matches the GRI naming conventions, returns every file with a
    download link, because some files beat a silent zero.
    """
    usable = [f for f in files or [] if f.get("downloadLink") and f.get("fileName")]

    def name(f):
        return f["fileName"].lower()

    chosen = []
    for suffix in _VECTOR_SUFFIXES:
        hit = next((f for f in usable if name(f).endswith(suffix)), None)
        if hit:
            chosen.append(hit)
            break
    for suffix in _PDF_SUFFIXES:
        chosen.extend(f for f in usable if name(f).endswith(suffix))

    return chosen or usable


class NpsDataStoreResolver(Resolver):
    name = "nps_datastore"

    def matches(self, url: str) -> bool:
        host = urlparse(url).netloc.lower()
        return host.endswith("irma.nps.gov") and reference_id(url) is not None

    def _get_json(self, path):
        r = session().get(f"{_API}/{path}", timeout=TIMEOUT)
        if r.status_code in (401, 403, 404):
            return None, r.status_code
        r.raise_for_status()
        return r.json(), r.status_code

    def _latest_version(self, ref_id):
        """Return (most recent reference id, search hit or None)."""
        data, _ = self._get_json(f"ReferenceCodeSearch?q={ref_id}")
        hits = [h for h in data or [] if h.get("referenceId") == ref_id]
        if not hits:
            return ref_id, None
        hit = hits[0]
        return hit.get("mostRecentVersion") or hit.get("newVersion") or ref_id, hit

    def _digital_files(self, ref_id):
        data, status = self._get_json(f"Reference/{ref_id}/DigitalFiles")
        return (data or []), status

    def resolve(self, url: str):
        ref_id = reference_id(url)
        if ref_id is None:
            return

        target, hit = self._latest_version(ref_id)
        files, status = self._digital_files(target)
        if not files and target != ref_id:
            # Newest version unreadable or empty: fall back to the linked one.
            files, status = self._digital_files(ref_id)

        chosen = select_files(files)
        if not chosen:
            if hit is None:
                reason = f"reference {ref_id} not found by ReferenceCodeSearch"
            else:
                reason = f"reference {target} lists no public files"
            raise NpsReferenceUnavailable(f"{reason} (DigitalFiles HTTP {status})")

        for f in chosen:
            yield FileCandidate(
                url=f["downloadLink"],
                file_type=(
                    f.get("extension") or _extension_of(f["fileName"]) or ""
                ).lower()
                or None,
                resolver=self.name,
            )
