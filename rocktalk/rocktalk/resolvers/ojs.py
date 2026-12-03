"""Resolver for Open Journal Systems (OJS 3) article pages (issue #42).

The Indiana Geological and Water Survey publishes its maps as articles in
the Indiana Journal of Earth Sciences, an OJS 3 journal on IU ScholarWorks:
    https://scholarworks.iu.edu/journals/index.php/IJES/article/view/<article>

NGMDB links them directly or through `10.14434/ijes.*` DOIs, which
register that same URL.

The article page lists its files as "galleys":
    <a class="galley-link btn btn-primary pdf"
       href=".../article/view/<article>/<galley>">Map</a>

The `view` URL is an HTML viewer. OJS serves the file itself at
`.../article/download/<article>/<galley>`: a PDF with Content-Disposition,
or, for "remote URL" galleys, a 302 to the hosted file. IJES uses remote
galleys for the GIS: "Geodatabase" and "Open access" (a shapefile zip)
redirect to items on the IGS ArcGIS portal
(`portal.igs.indiana.edu/portal/sharing/rest/content/items/<id>/data`).
We emit the OJS download URLs and leave the redirect to the downloader.

Galley labels vary ("PDF", "Map", "Pamphlet", "Geodatabase", "Open
access", "Metadata", "Readme"), so every galley is emitted. The `pdf`
CSS class sets file_type='pdf'; other galleys get file_type=None and
the downloader names them from Content-Disposition.

generic_html found nothing on these pages because galley links have no
file extension.
"""

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.http import TIMEOUT, session


# OJS hosts we route here. Any OJS 3 site works the same way; add hosts
# as they turn up.
OJS_HOSTS = {"scholarworks.iu.edu"}

# .../index.php/<journal>/article/view/<article>[/<galley>]
_ARTICLE_RE = re.compile(
    r"^(?P<base>/(?:[^/]+/)*index\.php/[^/]+/article)/(?:view|download)/(?P<article>\d+)(?:/(?P<galley>\d+))?/?$",
    re.IGNORECASE,
)


class OjsGalleysUnavailable(Exception):
    """The article page lists no galleys."""


def parse_article_url(url: str):
    """(article_base_path, article_id, galley_id or None), or None."""
    p = urlparse(url)
    if p.netloc.lower() not in OJS_HOSTS:
        return None
    m = _ARTICLE_RE.match(p.path)
    if not m:
        return None
    return m.group("base"), m.group("article"), m.group("galley")


def download_url(article_url: str, galley_id: str) -> str:
    """The download URL for a galley of the article at `article_url`."""
    base, article_id, _ = parse_article_url(article_url)
    p = urlparse(article_url)
    return f"{p.scheme}://{p.netloc}{base}/download/{article_id}/{galley_id}"


def parse_galleys(html: str, page_url: str):
    """[(galley_id, label, file_type)] for the galley links on an article page."""
    target = parse_article_url(page_url)
    soup = BeautifulSoup(html, "html.parser")
    galleys, seen = [], set()
    for a in soup.select("a.galley-link[href]"):
        parsed = parse_article_url(urljoin(page_url, a["href"]))
        if not parsed or not parsed[2]:
            continue
        if target and parsed[1] != target[1]:
            continue  # a galley of some other article
        galley_id = parsed[2]
        if galley_id in seen:
            continue
        seen.add(galley_id)
        classes = {c.lower() for c in a.get("class", [])}
        label = " ".join(a.get_text(" ", strip=True).split())
        galleys.append((galley_id, label, "pdf" if "pdf" in classes else None))
    return galleys


class OjsResolver(Resolver):
    name = "ojs"

    def matches(self, url: str) -> bool:
        return parse_article_url(url) is not None

    def resolve(self, url: str):
        _, article_id, galley_id = parse_article_url(url)
        p = urlparse(url)
        if galley_id:
            # A link to one galley: that file only.
            yield FileCandidate(url=download_url(url, galley_id), resolver=self.name)
            return

        r = session().get(url, timeout=TIMEOUT)
        r.raise_for_status()
        galleys = parse_galleys(r.text, url)
        if not galleys:
            raise OjsGalleysUnavailable(
                f"OJS article {article_id} on {p.netloc} lists no galleys"
            )
        for gid, _label, file_type in galleys:
            yield FileCandidate(
                url=download_url(url, gid), file_type=file_type, resolver=self.name
            )
