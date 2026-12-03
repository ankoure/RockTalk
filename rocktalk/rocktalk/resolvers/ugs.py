"""Resolver for Utah Geological Survey publications (issue #16).

NGMDB links UGS maps two ways:
    https://geology.utah.gov/publication-details/?pub=<id>
    https://doi.org/10.34191/<id>    (302 -> the page above)

The publication-details page is WordPress shell around an iframe app
(`apps/pubs_landing/index.html`) and has no file links. That app reads
`apps/pubs_landing/data.php?pub=<id>`, which returns JSON with a
`downloads` map of label -> URL on ugspub.nr.utah.gov:

    "Report"            -> PDF (map plate or booklet)
    "GIS Data - Zip"    -> FGDB + shapefiles + *_GeoUnitsAttributes.csv
    "GeoTiff - Zip"     -> georeferenced plate scan (raster)
    "Cross Section"     -> JPG/PNG
    "Lithologic Column" -> JPG/PNG
    ...plus occasional one-offs ("Table 1 - Excel", "Google Earth Overlay")

The UGS DOI suffix *is* the pub id, so DOIs are resolved without a
redirect hop. Unknown ids make data.php return the literal `null`.

Raster-only entries (GeoTIFF zips, image files) are emitted with a
`status='skipped'` and a `reason` so they're recorded but not downloaded: the GeoTIFF zips
run to hundreds of MB and carry no unit attributes.
"""

import re
from urllib.parse import parse_qs, unquote, urlparse

from requests.utils import requote_uri

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.http import session


DATA_URL = "https://geology.utah.gov/apps/pubs_landing/data.php"
UGS_DOI_PREFIX = "10.34191/"
_DOI_HOSTS = {"doi.org", "dx.doi.org", "www.doi.org"}
_TIMEOUT = (10, 60)
_IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "tif", "tiff"}
_RASTER_LABEL_RE = re.compile(r"geo\s*tiff?", re.IGNORECASE)


class UgsPubUnavailable(Exception):
    """data.php has no record (or no downloads) for the pub id."""


def pub_id(url: str):
    """Extract the UGS pub id from a publication-details URL or UGS DOI."""
    p = urlparse(url)
    host = p.netloc.lower()
    if host in _DOI_HOSTS:
        path = unquote(p.path).lstrip("/")
        if path.lower().startswith(UGS_DOI_PREFIX):
            return path[len(UGS_DOI_PREFIX) :].strip("/") or None
        return None
    if host.endswith("geology.utah.gov") and "publication-details" in p.path:
        values = parse_qs(p.query).get("pub")
        if values and values[0].strip():
            return values[0].strip()
    return None


def _extension_of(url):
    name = urlparse(url).path.rsplit("/", 1)[-1]
    if "." not in name:
        return None
    return name.rsplit(".", 1)[-1].lower()[:32] or None


def is_raster_only(label: str, url: str) -> bool:
    return (
        bool(_RASTER_LABEL_RE.search(label or "")) or _extension_of(url) in _IMAGE_EXTS
    )


def candidates_from_data(data, resolver_name="ugs"):
    """Turn a data.php payload into FileCandidates (deduped by URL)."""
    downloads = (data or {}).get("downloads") or {}
    if isinstance(downloads, list):
        downloads = {str(i): v for i, v in enumerate(downloads)}
    seen = set()
    out = []
    for label, raw in downloads.items():
        if not isinstance(raw, str) or not raw.strip():
            continue
        # Several entries carry trailing spaces; a few have spaces inside
        # the filename (`..._AntelopeIsland_ plate1.zip`).
        url = requote_uri(raw.strip())
        if url in seen:
            continue
        seen.add(url)
        raster = is_raster_only(label, url)
        out.append(
            FileCandidate(
                url=url,
                file_type=_extension_of(url),
                resolver=resolver_name,
                status="skipped" if raster else "pending",
                reason=f"raster_only: {label}" if raster else None,
            )
        )
    return out


class UgsPubsResolver(Resolver):
    name = "ugs"

    def matches(self, url: str) -> bool:
        return pub_id(url) is not None

    def fetch(self, pub):
        r = session().get(DATA_URL, params={"pub": pub}, timeout=_TIMEOUT)
        r.raise_for_status()
        return r.json()

    def resolve(self, url: str):
        pub = pub_id(url)
        if pub is None:
            return
        data = self.fetch(pub)
        if not data:
            raise UgsPubUnavailable(f"data.php has no record for pub={pub}")
        found = candidates_from_data(data, self.name)
        if not found:
            raise UgsPubUnavailable(f"data.php lists no downloads for pub={pub}")
        yield from found
