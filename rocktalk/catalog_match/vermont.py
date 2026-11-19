"""Vermont Geological Survey catalog pages (issue #30).

Two shared VGS pages stand in for per-publication links in NGMDB:

- The Open File Report list. NGMDB links it under two paths that serve
  the same page:
      dec.vermont.gov/geological-survey/publications-gis/open-file-reports
      dec.vermont.gov/geological-survey/publication-gis/ofr
  17 records link only this page. Each entry starts with a bold series
  number (`<strong>VG2025-1</strong>`), then a citation that includes the
  title, then links to the report, plates and GIS data. Newer entries are
  one `<p>` each; some continue in the next `<p>` (the VG2024-1 plates),
  and older ones share a `<p>` separated by `<br>`. We split on the
  series `<strong>` in document order, so all three layouts work.
  Series labels are not unique on the page (VG98-335A is used twice),
  so matching goes by title, not series.
- The `anrmaps.vermont.gov/websites/geology/` IIS directory listing of
  GIS zips. Two records (Calais, Cabot) link it next to their PDFs.

Matching:
- OFR entries match on the normalised citation title ("7 1/2" and "7.5"
  treated the same, punctuation and a trailing "Vermont" dropped).
- Index zips match on the place name in the file name (`CabotQuadrangle
  Surficial.zip` -> "cabot"). Bedrock/rock zips are skipped unless the
  title says bedrock. If more than one place matches, we return nothing.

Run `python -m catalog_match.vermont` from `rocktalk/` to print the match
for each VGS record in the database that links one of these pages.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, NavigableString, Tag


OFR_URLS = (
    "https://dec.vermont.gov/geological-survey/publications-gis/open-file-reports",
    "https://dec.vermont.gov/geological-survey/publication-gis/ofr",
)
INDEX_URL = "https://anrmaps.vermont.gov/websites/geology/"

_SERIES_RE = re.compile(r"^\s*(VG\s?\d{2,4}[-_]\d+[A-Z]?)\b", re.IGNORECASE)
_FILE_EXT_RE = re.compile(r"\.(pdf|zip)$", re.IGNORECASE)


@dataclass
class CatalogEntry:
    series: str
    citation: str
    title: str
    # (anchor text, absolute url), in page order, deduplicated by url.
    files: list = field(default_factory=list)
    # Non-file links in the entry (ArcGIS Hub documents, web maps).
    other_links: list = field(default_factory=list)


def is_ofr_url(url):
    p = urlparse(url)
    return p.netloc.lower().endswith("dec.vermont.gov") and p.path.rstrip("/").lower() in (
        "/geological-survey/publications-gis/open-file-reports",
        "/geological-survey/publication-gis/ofr",
    )


def is_index_url(url):
    p = urlparse(url)
    return p.netloc.lower() == "anrmaps.vermont.gov" and p.path.rstrip("/").lower() == "/websites/geology"


def _clean(text):
    text = unicodedata.normalize("NFKC", text).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _title_from_citation(citation):
    """Pull the publication title out of a VGS citation.

    "Wright, S.F., 2025, Surficial Geologic Map ... Vermont: Vermont
    Geological Survey Open File Report VG2025-1, ..." -> the part between
    the year and the publisher. Entries without an author/year prefix
    (VG2024-1) start with the title.
    """
    # Cut at the publisher first: continuation paragraphs (VG2024-1's
    # plates) carry their own "Author, 2024, Title" citations.
    head = re.split(r":\s*(?:Vermont Geological Survey|VGS|VT Geological Survey)\b", citation)[0]
    m = re.search(r"\b(?:19|20)\d{2}[a-z]?,\s*(.+)", head)
    return (m.group(1) if m else head).strip(" .,:")


def parse_ofr_catalog(html, base_url=OFR_URLS[0]):
    soup = BeautifulSoup(html, "html.parser")
    bodies = soup.find_all("div", class_="field--name-body") or [soup.find("main") or soup]
    entries = []
    current = None
    texts = []

    def finish():
        if current is not None:
            current.citation = _clean("".join(texts))
            current.title = _title_from_citation(current.citation)
            entries.append(current)

    for node in (n for body in bodies for n in body.descendants):
        if isinstance(node, Tag) and node.name in ("strong", "b"):
            m = _SERIES_RE.match(node.get_text())
            if m:
                finish()
                series = re.sub(r"\s", "", m.group(1)).upper().replace("_", "-")
                current = CatalogEntry(series=series, citation="", title="")
                texts = []
                continue
        if current is None:
            continue
        if isinstance(node, Tag) and node.name in ("h1", "h2", "h3", "h4"):
            # Year headings separate entries; nothing after one belongs
            # to the previous entry.
            finish()
            current = None
            continue
        if isinstance(node, Tag) and node.name == "a" and node.get("href"):
            url = urljoin(base_url, node["href"].strip())
            anchor = _clean(node.get_text(" "))
            target = current.files if _FILE_EXT_RE.search(urlparse(url).path) else current.other_links
            if url not in {u for _, u in target}:
                target.append((anchor, url))
        elif isinstance(node, NavigableString):
            parent = node.parent
            # Skip the series label's own text.
            if parent is not None and parent.name in ("strong", "b") and _SERIES_RE.match(parent.get_text()):
                continue
            texts.append(str(node))
    finish()
    return entries


def parse_directory_index(html, base_url=INDEX_URL):
    """Zip URLs from the anrmaps IIS directory listing."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"])
        if urlparse(url).path.lower().endswith(".zip") and url not in out:
            out.append(url)
    return out


def normalize_title(title):
    t = _clean(title).lower()
    t = t.replace("7 1/2", "7.5").replace("7½", "7.5")
    t = re.sub(r"[^a-z0-9.]+", " ", t)
    t = re.sub(r"\.(?!\d)", " ", t)
    t = re.sub(r"\bvermont\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def match_ofr(title, entries):
    """The entry whose citation title equals `title` (normalised), or None."""
    key = normalize_title(title)
    hits = [e for e in entries if normalize_title(e.title) == key]
    return hits[0] if len(hits) == 1 else None


# Words that describe the product, not the place, in index file names.
_ZIP_NOISE = re.compile(
    r"^vt_\d{4}_|quadrangle|quad|town|area|surficial|surf|hydrogeo|geology|map|rock|bedrock|_|\d",
)


def _place_key(zip_url):
    stem = urlparse(zip_url).path.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
    return _ZIP_NOISE.sub("", stem)


def match_index_zip(title, zip_urls):
    """The index zip for the place named in `title`, or None if not exactly one."""
    compact = re.sub(r"[^a-z]", "", title.lower())
    want_bedrock = "bedrock" in compact
    hits = []
    for url in zip_urls:
        name = urlparse(url).path.rsplit("/", 1)[-1].lower()
        is_rock = "rock" in name
        if is_rock != want_bedrock:
            continue
        key = _place_key(url)
        if len(key) >= 4 and key in compact:
            hits.append((len(key), url))
    if not hits:
        return None
    hits.sort(reverse=True)
    best_len = hits[0][0]
    best = [u for n, u in hits if n == best_len]
    # A longer place name that contains a shorter one ("newportcenter"
    # vs "newport") wins; two different places of the same length don't.
    return best[0] if len(best) == 1 else None


def files_for_record(title, linked_url, entries, zip_urls):
    """(label, [(anchor, url), ...]) for one record that links a VGS catalog page.

    label is the OFR series, "index" for the anrmaps listing, or None
    when nothing matched. For OFR entries whose GIS link is an ArcGIS Hub
    document (VG2022-1..5) the zip is only in the anrmaps index, so we
    add it from there.
    """
    if is_index_url(linked_url):
        z = match_index_zip(title, zip_urls)
        return ("index", [("GIS data", z)]) if z else (None, [])
    if not is_ofr_url(linked_url):
        return None, []
    e = match_ofr(title, entries)
    if e is None:
        return None, []
    files = list(e.files)
    if not any(urlparse(u).path.lower().endswith(".zip") for _, u in files):
        z = match_index_zip(title, zip_urls)
        if z:
            files.append(("GIS data (anrmaps index)", z))
    return e.series, files


def main():  # pragma: no cover - needs the database and network
    import os

    import requests
    from dotenv import load_dotenv
    from sqlalchemy import create_engine, text

    from rocktalk.settings import USER_AGENT

    load_dotenv()
    engine = create_engine(os.environ["CONNECTION_STRING"])
    headers = {"User-Agent": USER_AGENT}
    entries = parse_ofr_catalog(requests.get(OFR_URLS[0], headers=headers, timeout=60).text)
    zips = parse_directory_index(requests.get(INDEX_URL, headers=headers, timeout=60).text)
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT DISTINCT i.ngmdb_id, i.title, d.url
            FROM ngmdb_item i
            JOIN page s ON s.is_seed
                 AND s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
            JOIN link l ON l.source_page_id = s.id
            JOIN page d ON d.id = l.destination_page_id
            WHERE d.url LIKE '%dec.vermont.gov/geological-survey/publication%'
               OR d.url LIKE '%anrmaps.vermont.gov/websites/geology%'
            ORDER BY i.ngmdb_id
        """)).all()
    for ngmdb_id, title, url in rows:
        if not (is_ofr_url(url) or is_index_url(url)):
            continue
        label, files = files_for_record(title, url, entries, zips)
        print(f"{ngmdb_id}\t{label or 'UNMATCHED'}\t{title}")
        for anchor, u in files:
            print(f"\t{anchor}\t{u}")


if __name__ == "__main__":  # pragma: no cover
    main()
