"""Resolver for URLs that already point straight at a downloadable file."""

import re
from urllib.parse import urlparse

from rocktalk.resolvers.base import FileCandidate, Resolver


# Extensions checked against the URL path. Order matters: longer
# compound extensions must come first so ".gdb.zip" wins over ".zip".
_FILE_EXTENSIONS = (
    ".gdb.zip",
    ".shp.zip",
    ".tar.gz",
    ".zip",
    ".pdf",
    ".tif",
    ".tiff",
    ".geotiff",
    ".e00",
    ".kmz",
    ".kml",
    ".csv",
    ".xlsx",
    ".xls",
    ".json",
    ".geojson",
    ".gpkg",
    ".xml",
    # Scanned maps (e.g. the Nebraska .jpg scans).
    ".jpg",
    ".jpeg",
    ".png",
)

# Extensions whose file_type is a category rather than the extension.
# .tif/.tiff stay "tif"/"tiff": they're usually GeoTIFFs, which the
# ingester treats as rasters.
_FILE_TYPE_OVERRIDES = {"jpg": "image", "jpeg": "image", "png": "image"}

# Archives that only carry FGDC/ISO metadata, not data.
_METADATA_ONLY_RE = re.compile(r"_metadata\.zip$", re.IGNORECASE)


def _extension_for(url: str):
    path = urlparse(url).path.lower()
    for ext in _FILE_EXTENSIONS:
        if path.endswith(ext):
            return ext.lstrip(".")
    return None


def raw_extension(name: str | None) -> str | None:
    """What follows the last dot of a file name (or of a path's last
    segment), lower-cased: the ``file_type`` of a file that isn't one of the
    types we know. At most 32 characters, the width of
    ``filereference.file_type``. None without one."""
    name = (name or "").rsplit("/", 1)[-1]
    if "." not in name:
        return None
    return name.rsplit(".", 1)[-1].lower()[:32] or None


def url_extension(url: str | None) -> str | None:
    """``raw_extension`` of a URL's path: its query and fragment don't count."""
    return raw_extension(urlparse(url or "").path)


def file_type_for(url: str):
    """file_type for a URL or bare filename, or None if not a known file."""
    ext = _extension_for(url)
    if ext is None:
        return None
    if _METADATA_ONLY_RE.search(urlparse(url).path):
        return "metadata"
    return _FILE_TYPE_OVERRIDES.get(ext, ext)


class DirectFileResolver(Resolver):
    name = "direct_file"

    def matches(self, url: str) -> bool:
        return _extension_for(url) is not None

    def resolve(self, url: str):
        yield FileCandidate(
            url=url,
            file_type=file_type_for(url),
            resolver=self.name,
        )
