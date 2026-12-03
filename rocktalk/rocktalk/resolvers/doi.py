"""DOI resolver: `doi.org/<doi>` → the publisher's landing URL.

A DOI is a handle under the doi.org proxy, so we use the same JSON API
as handle.py. Crossref content negotiation also works for some
prefixes but only returns bibliographic metadata, never file links, so
it isn't used here.
"""

import re
from urllib.parse import unquote, urlparse

from rocktalk.resolvers.handle import (
    IdentifierError,
    hop,
    follow_redirects,
    lookup_handle,
)


_DOI_HOSTS = {"doi.org", "dx.doi.org", "www.doi.org"}
_DOI_RE = re.compile(r"^(?:doi:)?(10\.\d{4,9}/\S+)$", re.IGNORECASE)


def is_doi(url: str) -> bool:
    return urlparse(url).netloc.lower() in _DOI_HOSTS


def doi_from_url(url: str) -> str:
    path = unquote(urlparse(url).path).lstrip("/")
    m = _DOI_RE.match(path)
    if not m:
        raise IdentifierError(f"not a DOI URL: {url}")
    return m.group(1)


def follow_doi(url: str, chain=None, redirects: bool = True) -> str:
    """Return the landing URL registered for a doi.org URL.

    With redirects=False, return the registered URL without contacting
    the publisher. Appends hops to `chain` if given. Raises IdentifierError
    (malformed/unregistered DOI) or a requests exception (network).
    """
    registered = lookup_handle("doi.org", doi_from_url(url))
    if chain is not None:
        chain.append(hop("doi", registered))
    return follow_redirects(registered, chain) if redirects else registered
