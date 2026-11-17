"""Follow DOIs whose landing pages an existing resolver understands.

Like handle.net, a `doi.org/<prefix>/<suffix>` URL is only a redirect.
The resolver chain matches on the URL before redirects, so a DOI would
otherwise fall through to `generic_html`.

Only prefixes listed in FOLLOW_PREFIXES are followed. General DOI
handling (other prefixes, metadata via content negotiation) is #8; this
covers the prefix that lands on a resolver that already exists:

    10.5066  USGS data releases -> sciencebase.gov/catalog/item/<id>
             (e.g. Nebraska CSD's O'Neill 1x2 GeMS database, #29)
"""

from urllib.parse import unquote, urlparse

from ngmdb.resolvers.handle import follow_handle


_DOI_HOSTS = {"doi.org", "dx.doi.org", "www.doi.org"}
FOLLOW_PREFIXES = {"10.5066"}


def doi_prefix(url: str):
    p = urlparse(url)
    if p.netloc.lower() not in _DOI_HOSTS:
        return None
    doi = unquote(p.path).lstrip("/")
    if not doi.startswith("10.") or "/" not in doi:
        return None
    return doi.split("/", 1)[0]


def is_followable_doi(url: str) -> bool:
    return doi_prefix(url) in FOLLOW_PREFIXES


def follow_doi(url: str) -> str:
    """Return the DOI's landing URL (same redirect logic as handle.net)."""
    return follow_handle(url)
