"""Resolver for URLs that already point straight at a downloadable file."""

from urllib.parse import urlparse

from ngmdb.resolvers.base import FileCandidate, Resolver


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
)


def _extension_for(url: str):
    path = urlparse(url).path.lower()
    for ext in _FILE_EXTENSIONS:
        if path.endswith(ext):
            return ext.lstrip(".")
    return None


class DirectFileResolver(Resolver):
    name = "direct_file"

    def matches(self, url: str) -> bool:
        return _extension_for(url) is not None

    def resolve(self, url: str):
        yield FileCandidate(
            url=url,
            file_type=_extension_for(url),
            resolver=self.name,
        )
