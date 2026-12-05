"""Parser for Idaho Geological Survey product pages.

Product pages (`idahogeology.org/product/DWM-186`, `/Product/DGM-7`, …)
are ASP.NET pages. The free files sit in one card,
`#ContentPlaceHolder1_DigitalDownloadsBlock`, as numbered rows:

    <a id="ContentPlaceHolder1_Documents_DownloadLink_2" href="/pub/…/X.zip">
    <span id="ContentPlaceHolder1_Documents_DownloadInfo_2">GIS Data (Zip | 16,514 KB)</span>
    <span id="ContentPlaceHolder1_Documents_FileType_2">ESRI File GeoDatabase, …</span>
    <a id="ContentPlaceHolder1_Documents_ReadMe_2" href="/pub/…/X_readme.pdf">

Scoping to that card matters: the site navigation on every page links
a landslide brochure (`/pub/Other/landSld_bro_final.pdf`), which a
whole-page harvest would attach to every publication.
"""

import re

from bs4 import BeautifulSoup

from rocktalk.parsers.links import NOT_A_LINK


_BLOCK_ID = "ContentPlaceHolder1_DigitalDownloadsBlock"
_ROW_PREFIX = "ContentPlaceHolder1_Documents_"
_LINK_ID = re.compile(r"^" + _ROW_PREFIX + r"(DownloadLink|ReadMe)_(\d+)$")
# "GIS Data (Zip | 16,514 KB)" -> label, format, size
_INFO = re.compile(
    r"^(?P<label>.*?)\s*\((?P<format>[^|)]+)\|\s*(?P<size>[\d,.]+)\s*KB\s*\)\s*$", re.I
)


def _text(soup, element_id):
    tag = soup.find(id=element_id)
    if not tag:
        return None
    return tag.get_text(" ", strip=True) or None


def extract_igs_product(html_content):
    """Return the product's catalog number and its free downloads.

    {
      "catalog": "Digital Web Maps (DWM): DWM-186",
      "title": "...",
      "downloads": [
        {"href": "/pub/…/X.zip", "kind": "download", "row": 2,
         "label": "GIS Data", "format": "zip", "size_kb": 16514,
         "data_formats": "ESRI File GeoDatabase, …"},
        {"href": "/pub/…/X_readme.pdf", "kind": "readme", "row": 2, ...},
      ],
    }

    `downloads` is empty when the page has no free-download card (a
    print-only or for-sale product). hrefs are returned as found; the
    caller resolves them against the page URL.
    """
    soup = BeautifulSoup(html_content, "html.parser")
    result = {
        "catalog": _text(soup, "ContentPlaceHolder1_PubCatInfo"),
        "title": _text(soup, "ContentPlaceHolder1_PageHeading"),
        "downloads": [],
    }

    block = soup.find(id=_BLOCK_ID)
    if not block:
        return result

    for a in block.find_all("a", id=_LINK_ID, href=True):
        href = a["href"].strip()
        if not href or href.startswith(NOT_A_LINK):
            continue
        kind, row = _LINK_ID.match(a["id"]).groups()
        entry = {
            "href": href,
            "kind": "download" if kind == "DownloadLink" else "readme",
            "row": int(row),
        }
        if kind == "DownloadLink":
            info = _text(block, f"{_ROW_PREFIX}DownloadInfo_{row}") or ""
            m = _INFO.match(info)
            if m:
                entry["label"] = m.group("label").strip() or None
                entry["format"] = m.group("format").strip().lower()
                entry["size_kb"] = int(float(m.group("size").replace(",", "")))
            elif info:
                entry["label"] = info
            data_formats = _text(block, f"{_ROW_PREFIX}FileType_{row}")
            if data_formats:
                entry["data_formats"] = data_formats
        result["downloads"].append(entry)

    return result
