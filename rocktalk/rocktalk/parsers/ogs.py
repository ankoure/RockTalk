"""Parser for the Oklahoma Geological Survey OGQ catalog page.

`www.ou.edu/ogs/maps/ogq` lists every Oklahoma Geologic Quadrangle (OGQ)
map. Each file is its own two-cell table row:

    <tr><td><a href="...OGQ-96_Miami_NW_24K.zip">OGQ-96 GIS</a></td>
        <td>Geologic map of the Miami NW 7.5' quadrangle, Craig and Ottawa
            Counties, Oklahoma, by T.M. Stanley and S.C. Evans. 2019.
            Scale 1:24,000.</td></tr>

The anchor text is `OGQ-<number> <role>`, where role is `GIS` (zip),
`Color` (PDF), `BW` (older scans) or `Sheet N BW`. Rows that share a
series number are grouped into one `OgqEntry`.

File URLs mix three hosts/layouts (`ou.edu/content/dam/ogs/documents/ogqs/`,
`.../documents/data/`, legacy `ogs.ou.edu/docs/OGQ/`); all three serve
the files, so they are kept as published.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from rocktalk.parsers.links import NOT_A_LINK


# "OGQ-96 GIS", "OGQ-78A Color", "OGQ-18 Sheet 2 BW"
_ANCHOR_RE = re.compile(r"^\s*OGQ-(\d+[A-Z]?)\s+(.+?)\s*$", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b(1[89]\d{2}|20\d{2})\b")


@dataclass
class OgqEntry:
    """All files published under one OGQ series number."""

    number: str  # "96", "78A"
    description: str  # citation text from the first row
    year: int | None
    # (role, absolute url) in page order; role is the anchor text after the
    # number, lower-cased: "gis", "color", "bw", "sheet 1 bw".
    files: list = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"OGQ-{self.number}"


def normalize_number(num: str) -> str:
    """`096` -> `96`, `78a` -> `78A`."""
    m = re.fullmatch(r"0*(\d+)([A-Za-z]?)", (num or "").strip())
    if not m:
        return (num or "").strip().upper()
    return f"{int(m.group(1))}{m.group(2).upper()}"


def citation_year(description: str):
    """Year of the citation.

    The year sits either before or after "Scale 1:N" ("... 2019. Scale
    1:24,000." / "... Scale 1:100,000. 2003. Previously OF20-2003."), so
    drop the "Previously <old series>" note and take the last year left.
    Scale denominators have a comma ("1:24,000"), so they never match.
    """
    text = re.split(r"\bpreviously\b", description or "", flags=re.IGNORECASE)[0]
    years = _YEAR_RE.findall(text)
    return int(years[-1]) if years else None


# "of the [Oklahoma part of the] <name> <kind>", applied to normalize()d text.
# Kind words end the name: "7 5'" (7.5'), "30' x 60'", "30x60 minute",
# "2 degree", "metro", or a bare "quadrangle"/"sheet" when the title omits
# the size ("Geologic map of the Leonard quadrangle").
_NAME_RE = re.compile(
    r"\bof (?:the )?(?:oklahoma (?:part|portion) of the )?"
    r"(?P<name>.+?)\s"
    r"(?P<kind>7 5'?|30'? x 60'?|30x60 minute|2 degree|metro|quadrangle|sheet)\b"
)
_KINDS = {
    "7 5": "7.5",
    "30 x 60": "30x60",
    "30x60 minute": "30x60",
    "2 degree": "2deg",
    "metro": "metro",
}


def normalize_text(s: str) -> str:
    """Lower-case; unify the page's prime/apostrophe variants; collapse
    punctuation (but keep the apostrophe, which marks minutes)."""
    s = (s or "").lower()
    s = re.sub(r"[’′´`]", "'", s)
    s = re.sub(r"[^a-z0-9']+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def quad_name(text: str):
    """Return (name, kind) for a map title or catalog citation.

    `Geologic map of the Miami NW 7.5' quadrangle, ...` -> ("miami nw", "7.5")
    `... of the Oklahoma part of the Altus 30' x 60' quadrangle` -> ("altus", "30x60")
    `... of the Leonard quadrangle, ...` -> ("leonard", None)

    kind is None when the text doesn't say (a bare "quadrangle"). Returns
    (None, None) when no name can be found.
    """
    m = _NAME_RE.search(normalize_text(text))
    if not m:
        return None, None
    kind = _KINDS.get(m.group("kind").replace("'", "").strip())
    return m.group("name").strip(), kind


def parse_ogq_catalog(html: str, base_url: str) -> list:
    """Return OgqEntry objects, one per series number, in page order."""
    soup = BeautifulSoup(html, "html.parser")
    entries = {}
    for tr in soup.find_all("tr"):
        cells = tr.find_all("td", recursive=False)
        if not cells:
            continue
        a = cells[0].find("a", href=True)
        if a is None:
            continue
        m = _ANCHOR_RE.match(a.get_text(" ", strip=True))
        if not m:
            continue
        href = a["href"].strip()
        if not href or href.startswith(NOT_A_LINK):
            continue

        number = normalize_number(m.group(1))
        role = re.sub(r"\s+", " ", m.group(2)).lower()
        description = cells[1].get_text(" ", strip=True) if len(cells) > 1 else ""
        description = re.sub(r"\s+", " ", description)

        entry = entries.get(number)
        if entry is None:
            entry = entries[number] = OgqEntry(
                number=number, description=description, year=citation_year(description)
            )
        elif not entry.description and description:
            entry.description = description
            entry.year = citation_year(description)

        url = urljoin(base_url, href)
        if (role, url) not in entry.files:
            entry.files.append((role, url))
    return list(entries.values())
