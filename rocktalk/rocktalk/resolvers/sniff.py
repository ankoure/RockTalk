"""Content-type sniffing for URLs whose path has no file extension.

Many real download endpoints are extensionless: MBMG
`FileDirector.asp?fn=3848&`, DSpace `/bitstreams/<uuid>/content`, NPS
`DataStore/DownloadFile/<id>`, bepress `viewcontent.cgi?article=…`,
Box shared links, ArcGIS `items/<id>/data`, … The only way to tell
them from landing pages is to ask the server.

`ContentTypeSniffer` sends a HEAD (falling back to a 1-byte ranged GET)
and reads `Content-Disposition` / `Content-Type`. If the response is a
file it emits the URL directly; otherwise it yields nothing and, being
non-exclusive, lets the dispatcher fall through to generic_html.

`looks_like_download()` is the static counterpart used by generic_html
to keep extensionless hrefs that match a known download pattern.
"""

import logging
import re
from typing import Optional
from urllib.parse import unquote, urlparse

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for, file_type_for
from rocktalk.resolvers.http import session


log = logging.getLogger(__name__)

_TIMEOUT = (10, 30)

# Known extensionless download endpoints (see #8 triage).
_DOWNLOAD_RES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"/FileDirector\.asp\b",  # MBMG
        r"/server/api/core/bitstreams/[0-9a-f-]{36}/content",  # DSpace 7 REST
        r"/bitstreams?/[0-9a-f-]{36}/download",  # DSpace 7 UI
        r"/DataStore/DownloadFile/\d+",  # NPS IRMA
        r"/downloads/[a-z0-9]+/?(?:\?|$)",  # Hyrax (IU DataCORE; links carry ?locale=en)
        r"/viewcontent\.cgi\?(?:.*&)?article=",  # bepress Digital Commons
        r"^https?://[^/]*\bbox\.com/s/[a-z0-9]+",  # Box shared link (LGS)
        r"/sharing/rest/content/items/[0-9a-f]{32}/data\b",  # ArcGIS Online item data
    )
]

# Links that look like downloads but lead to a form that emails the file
# (#18). CGS's file request (`filerequest.conservation.ca.gov/?q=<file>`)
# serves a search page; downloading it stores that HTML as the "file".
_EMAIL_ONLY_RES = [
    re.compile(r"^https?://filerequest\.conservation\.ca\.gov/\?q=", re.IGNORECASE),
]

# Content-Type → file_type, used when there's no usable filename.
_CONTENT_TYPES = {
    "application/zip": "zip",
    "application/x-zip-compressed": "zip",
    "application/x-zip": "zip",
    "application/pdf": "pdf",
    "application/vnd.google-earth.kmz": "kmz",
    "application/vnd.google-earth.kml+xml": "kml",
    "application/geopackage+sqlite3": "gpkg",
    "application/geo+json": "geojson",
    "image/tiff": "tif",
    "image/jpeg": "image",
    "image/png": "image",
    "application/x-gzip": "tar.gz",
    "application/gzip": "tar.gz",
}
_GENERIC_BINARY = {
    "application/octet-stream",
    "binary/octet-stream",
    "application/force-download",
}

_CD_FILENAME_STAR_RE = re.compile(
    r"filename\*\s*=\s*[^']*'[^']*'([^;]+)", re.IGNORECASE
)
_CD_FILENAME_RE = re.compile(r'filename\s*=\s*(?:"([^"]*)"|([^;]+))', re.IGNORECASE)


def looks_like_download(url: str) -> bool:
    return any(r.search(url) for r in _DOWNLOAD_RES)


def email_only_reason(url: str) -> Optional[str]:
    """Skip reason (leading with the #9 status) for a link whose file is
    only sent by email, or None."""
    if any(r.search(url) for r in _EMAIL_ONLY_RES):
        return (
            "login_required: a request form that emails the file to an address "
            "entered in it; the file is not served for download"
        )
    return None


def filename_from_disposition(header: Optional[str]) -> Optional[str]:
    """Extract the filename from a Content-Disposition header value."""
    if not header:
        return None
    m = _CD_FILENAME_STAR_RE.search(header)
    if m:
        name = unquote(m.group(1).strip().strip('"'))
    else:
        m = _CD_FILENAME_RE.search(header)
        if not m:
            return None
        name = (m.group(1) if m.group(1) is not None else m.group(2)).strip()
    # Never trust path components from the server.
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    return name or None


def classify_response(headers, final_url: str):
    """Decide from response headers whether a URL serves a file.

    Returns (is_file, file_type, filename).
    """
    filename = filename_from_disposition(headers.get("Content-Disposition"))
    ctype = (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()

    if "html" in ctype or ctype == "application/xhtml+xml":
        return False, None, filename
    if filename:
        return True, file_type_for(filename) or _CONTENT_TYPES.get(ctype), filename
    if ctype in _CONTENT_TYPES:
        return True, _CONTENT_TYPES[ctype], None
    if ctype in _GENERIC_BINARY:
        return True, file_type_for(final_url), None
    return False, None, None


def sniff(url: str):
    """HEAD the URL (ranged GET fallback); return (is_file, file_type, filename)."""
    s = session()
    r = s.head(url, allow_redirects=True, timeout=_TIMEOUT)
    if r.status_code >= 400 or not r.headers.get("Content-Type"):
        r = s.get(
            url,
            headers={"Range": "bytes=0-0"},
            allow_redirects=True,
            stream=True,
            timeout=_TIMEOUT,
        )
        r.close()
    if r.status_code >= 400:
        return False, None, None
    return classify_response(r.headers, r.url)


class ContentTypeSniffer(Resolver):
    name = "sniff"
    exclusive = False

    def matches(self, url: str) -> bool:
        p = urlparse(url)
        return p.scheme.lower() in ("http", "https") and _extension_for(url) is None

    def resolve(self, url: str):
        try:
            is_file, file_type, _ = sniff(url)
        except Exception as e:
            # Let generic_html try (and record) the failure.
            log.debug("sniff failed on %s: %s", url, e)
            return
        if is_file:
            yield FileCandidate(url=url, file_type=file_type, resolver=self.name)
