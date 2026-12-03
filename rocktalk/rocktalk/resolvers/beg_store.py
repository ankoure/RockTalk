"""UT Austin Bureau of Economic Geology store (issue #43).

NGMDB links BEG Open-File Maps three ways:

    https://store.beg.utexas.edu/publications/open-file-map/ofm0284   (product page)
    https://doi.org/10.23867/OFM0297   (DataCite DOI -> the product page)
    https://store.beg.utexas.edu/   (store homepage, linked by 8 records)

The store is Drupal Commerce. Despite the name, a product page links
its free files in a "Free download:" field
(`div.field--name-field-download`), e.g.

    /files/BEG-OFM0272D.pdf
    /files/OFM/OFM0297_QAf547_Cove-Umbrella-Point-Map.pdf
    /files/OFM/TX_2024_Cove%26UmbrellaPoint_1-2_begStore.zip  ("GeMS Database")

The "Available to Purchase" print versions sit next to that field. Only
the free-download field is harvested: the rest of the page (site chrome,
favicon, other products) never becomes a file.

- `BegStoreResolver` handles product pages (and DOIs, after
  canonicalisation). A product with no free download is `paywalled`.
- `BegStoreCatalogResolver` handles the homepage. Each linking record is
  matched by the OFM number in its series ("Open-File Map No. 266") to
  `/publications/open-file-map/ofmNNNN`. If that product page 404s, the
  record is unmatched with that as the reason. The 2023 coastal maps (OFM
  266-269, 275, 276, 279, 280) had no store page and no DOI when checked
  on 2026-11-17.
"""

import re
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver, Unobtainable
from rocktalk.resolvers.catalog import CatalogMatch, CatalogResolver, CatalogResult
from rocktalk.resolvers.direct_file import file_type_for
from rocktalk.resolvers.http import TIMEOUT, session


HOST = "store.beg.utexas.edu"
PRODUCT_URL = f"https://{HOST}/publications/open-file-map/ofm{{n:04d}}"

# /publications/<series>/<code> or /product/<id>
_PRODUCT_PATH_RE = re.compile(r"^/(?:publications/[\w-]+/[\w.-]+|product/\d+)/?$", re.I)
_OFM_SERIES_RE = re.compile(r"open[\s-]*file\s+map\s*(?:no\.?\s*)?(\d+)", re.I)


def _host_ok(url):
    return (urlparse(url).hostname or "").lower() == HOST


def is_product_url(url) -> bool:
    return _host_ok(url) and _PRODUCT_PATH_RE.match(urlparse(url).path) is not None


def is_store_root(url) -> bool:
    return _host_ok(url) and urlparse(url).path in ("", "/") and not urlparse(url).query


def ofm_number(series):
    """OFM number from an NGMDB series ("Open-File Map No. 266" -> 266)."""
    m = _OFM_SERIES_RE.search(series or "")
    return int(m.group(1)) if m else None


def parse_product(html, base_url):
    """(title, [(label, absolute url)] of free downloads, has purchase form)."""
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    title = re.sub(r"\s*\|\s*The Bureau Store\s*$", "", title) or None
    files = []
    for field in soup.select("div.field--name-field-download"):
        for a in field.find_all("a", href=True):
            href = a["href"].strip()
            if href:
                files.append((a.get_text(" ", strip=True), urljoin(base_url, href)))
    purchase = soup.find(id="commerce-product-add-to-cart-form") is not None
    return title, files, purchase


def candidates_from_product(files, resolver, catalog_key=None):
    seen, out = set(), []
    for _label, url in files:
        if url in seen:
            continue
        seen.add(url)
        out.append(
            FileCandidate(
                url=url,
                file_type=file_type_for(url),
                resolver=resolver,
                catalog_key=catalog_key,
            )
        )
    return out


def fetch_product(url):
    """GET a product page; raises requests.HTTPError (404 -> dead_link)."""
    r = session().get(url, timeout=TIMEOUT)
    r.raise_for_status()
    return parse_product(r.text, r.url or url)


class BegStoreResolver(Resolver):
    name = "beg_store"

    def __init__(self, fetch=fetch_product):
        self._fetch = fetch

    def matches(self, url: str) -> bool:
        return is_product_url(url)

    def resolve(self, url: str):
        title, files, purchase = self._fetch(url)
        if not files:
            raise Unobtainable(
                "paywalled",
                f"BEG store product {title!r} has no free download"
                + (" (print version for sale)" if purchase else ""),
                evidence_url=url,
            )
        yield from candidates_from_product(files, self.name)


class BegStoreCatalogResolver(CatalogResolver):
    """Match records that link the bare store homepage by OFM number."""

    name = "beg_store_ofm"

    def __init__(self, fetch=fetch_product):
        self._fetch = fetch

    def matches(self, url: str) -> bool:
        return is_store_root(url)

    def resolve_catalog(self, url, seeds) -> CatalogResult:
        matches, candidates, seen = [], [], set()
        for seed in seeds:
            n = ofm_number(seed.series)
            if n is None:
                matches.append(
                    CatalogMatch(
                        seed.seed_page_id,
                        None,
                        reason=f"no Open-File Map number in series {seed.series!r}",
                    )
                )
                continue
            product = PRODUCT_URL.format(n=n)
            key = f"OFM{n:04d}"
            try:
                _title, files, _purchase = self._fetch(product)
            except requests.HTTPError as e:
                code = e.response.status_code if e.response is not None else None
                if code not in (404, 410):
                    raise
                matches.append(
                    CatalogMatch(
                        seed.seed_page_id,
                        None,
                        reason=f"OFM {n} has no BEG store page ({product} -> HTTP {code})",
                    )
                )
                continue
            if not files:
                matches.append(
                    CatalogMatch(
                        seed.seed_page_id,
                        None,
                        reason=f"paywalled: BEG store page {product} has no free download",
                    )
                )
                continue
            matches.append(CatalogMatch(seed.seed_page_id, key, method="ofm_number"))
            for c in candidates_from_product(files, self.name, catalog_key=key):
                if c.url not in seen:
                    seen.add(c.url)
                    candidates.append(c)
        return CatalogResult(matches=matches, candidates=candidates)
