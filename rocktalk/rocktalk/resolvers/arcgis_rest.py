"""Resolver for ArcGIS REST service endpoints.

Matches URLs of the form:
    <host>/arcgis/rest/services/<folder>/<name>/(FeatureServer|MapServer|ImageServer)[/<layer>]
    <host>/server/rest/services/...

These cannot be downloaded as a single file: download_worker exports
each layer to GeoJSON through the REST API. A layer URL becomes one
`arcgis_service` row; a service URL is expanded here into one row per
layer and table (issue #10). Image services have no queryable layers and
are recorded as skipped.
"""

import re

from rocktalk import arcgis_export
from rocktalk.resolvers.base import FileCandidate, Resolver


_REST_RE = re.compile(
    r"/(?:arcgis|server)/rest/services/.+?/(?:FeatureServer|MapServer|ImageServer)(?:/\d+)?/?",
    re.IGNORECASE,
)


class ArcGISRestResolver(Resolver):
    name = "arcgis_rest"

    def matches(self, url: str) -> bool:
        return bool(_REST_RE.search(url))

    def resolve(self, url: str):
        split = arcgis_export.split_service_url(url)
        if split is None:
            # Matched mid-URL in a form we can't normalise; keep it as-is.
            yield FileCandidate(
                url=url.rstrip("/"), file_type="arcgis_service", resolver=self.name
            )
            return
        service, kind, _ = split
        layers = arcgis_export.service_layer_urls(url)
        if not layers:
            yield FileCandidate(
                url=service,
                file_type="arcgis_service",
                resolver=self.name,
                status="skipped",
                reason=f"webmap_only: ArcGIS {kind} has no queryable layers",
            )
        for layer in layers:
            yield FileCandidate(
                url=layer, file_type="arcgis_service", resolver=self.name
            )
