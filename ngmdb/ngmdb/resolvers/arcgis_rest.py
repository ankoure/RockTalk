"""Resolver for ArcGIS REST service endpoints.

Matches URLs of the form:
    <host>/arcgis/rest/services/<folder>/<name>/(FeatureServer|MapServer)[/<layer>]
    <host>/server/rest/services/...

These cannot be downloaded as a single file — they need paginated
export to GeoJSON/FGDB via the REST API. We record them with
file_type='arcgis_service' so the standard downloader skips them; the
ArcGIS-specific exporter (plan step 8) will handle them later.
"""

import re

from ngmdb.resolvers.base import FileCandidate, Resolver


_REST_RE = re.compile(
    r"/(?:arcgis|server)/rest/services/.+?/(?:FeatureServer|MapServer|ImageServer)(?:/\d+)?/?",
    re.IGNORECASE,
)


class ArcGISRestResolver(Resolver):
    name = "arcgis_rest"

    def matches(self, url: str) -> bool:
        return bool(_REST_RE.search(url))

    def resolve(self, url: str):
        # Normalize trailing slash so dedup works regardless of link form.
        yield FileCandidate(
            url=url.rstrip("/"),
            file_type="arcgis_service",
            resolver=self.name,
        )
