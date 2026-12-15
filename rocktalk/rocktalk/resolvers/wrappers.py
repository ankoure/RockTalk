"""NGMDB click-tracking wrappers and web-map-only destinations.

NGMDB sometimes links through
    ngmdb.usgs.gov/ngm-bin/count_pub_refs.pl?publisher=..&url=<target>&..
which just counts the click and redirects. The real target is the
`url` query parameter, so we unwrap it without a network request.

Some targets are interactive map viewers zoomed to a bbox (e.g. the
Kentucky KGS GeoServer viewer), not publications. They're tagged
`webmap_only` and never resolved (see #9).
"""

import re
from typing import Optional
from urllib.parse import parse_qs, urlparse

from rocktalk.resolvers.base import on_domain


_WEBMAP_RES = [
    re.compile(
        r"^https?://(?:www\.)?kgs\.uky\.edu/kgsmap/KGSGeoServer/viewer\.asp",
        re.IGNORECASE,
    ),
]


def unwrap_ngmdb_wrapper(url: str) -> Optional[str]:
    """Return the wrapped target URL, or None if `url` isn't a wrapper."""
    p = urlparse(url)
    if not on_domain(url, "ngmdb.usgs.gov"):
        return None
    if not p.path.lower().endswith("/count_pub_refs.pl"):
        return None
    targets = parse_qs(p.query).get("url")
    if not targets or not targets[0].strip():
        return None
    return targets[0].strip()


def is_webmap_only(url: str) -> bool:
    return any(r.search(url) for r in _WEBMAP_RES)
