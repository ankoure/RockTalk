"""Resolver for Idaho Geological Survey product pages (issue #38).

NGMDB links all 24 IGS records to `idahogeology.org/product/<DWM|DGM>-N`
(any case, with or without `www.`). Each page has a "FREE Digital
Downloads" card holding the GIS zip (a GeMS FGDB + shapefiles), the map
PDF, and metadata/readme PDFs, all under `/pub/Digital_Data/`.

Emits every file in that card: the zip feeds geometry ingest, and the
PDFs are siblings for description fallback. Anything outside the card
(site navigation, the landslide brochure) is ignored.
"""

from urllib.parse import urljoin, urlparse

from rocktalk.parsers.igs import extract_igs_product
from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.resolvers.http import session


_TIMEOUT = (10, 60)


class NoFreeDownloads(Exception):
    """The product page exists but offers no free files (print or for-sale only)."""


class IdahoResolver(Resolver):
    name = "igs"

    def matches(self, url: str) -> bool:
        parsed = urlparse(url)
        host = parsed.netloc.lower().split(":")[0]
        if host not in ("idahogeology.org", "www.idahogeology.org"):
            return False
        return parsed.path.lower().startswith("/product/")

    def resolve(self, url: str):
        r = session().get(url, timeout=_TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        yield from self.candidates_from_html(r.text, r.url)

    def candidates_from_html(self, html: str, page_url: str):
        product = extract_igs_product(html)
        if not product["downloads"]:
            # Raise rather than return quietly so the worker logs a reason
            # instead of silently producing zero files (see #9).
            raise NoFreeDownloads(
                f"no free-download card on {page_url} ({product.get('catalog') or 'unknown product'})"
            )
        seen = set()
        for d in product["downloads"]:
            abs_url = urljoin(page_url, d["href"])
            if abs_url in seen:
                continue
            seen.add(abs_url)
            yield FileCandidate(
                url=abs_url,
                file_type=_extension_for(abs_url) or d.get("format"),
                resolver=self.name,
            )
