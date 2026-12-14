"""West Virginia Geological and Economic Survey publications catalog.

NGMDB sends almost every WVGES record to one of two shared pages:

- `www.wvgs.wvnet.edu/wvges2/publications/pubcat_faqs.aspx`, which now
  redirects to `/publications/PubCat_FAQs` (172 records);
- the site's home page (4 records).

Neither page lists a publication's files. The Publications Catalog sells
paper copies and scans, and marks GIS data "Free download" without a link.
The link is given by the "Geologic Data Explorer" app
(experience.arcgis.com/experience/ce3da1f96cfd4ea2993abca5e01ae8d0): it
hands out the address of the download directories only after its data
request form is submitted, and asks that the data not be passed on outside
the requester's organization. That is a gate, so this resolver emits no
files (README, "Crawling etiquette": gated sources are recorded, never
worked around).

What it does instead is give each record its own status. The app reads a
public ArcGIS table, `Statemap/Published_Geologic_Datasets/MapServer/2`
("Publication Information"), with one row per published GIS dataset: the
publication id (`OF-1802`), the area (`Edray`) and the dataset's file name
(`OF_1802_Edray_GeMS_Lvl3.zip`). Each record is matched to a row by
publication id, taken from NGMDB's series field (`Geologic Quadrangle Maps
of West Virginia OF 1802` -> `OF-1802`). Every result is recorded as an
unmatched `catalog_match` row whose reason is led by a #9 status word,
which triage_status.py uses as the record's status:

- `login_required`: WVGES publishes a GIS dataset for the record, behind
  the request form. The reason names the file.
- `no_files`: the record has a publication id and the table has no row
  for it. The catalog pages checked for such maps (OF-9504) offer paper
  copies and scans for sale. A compilation row may still cover the same
  ground (DDS-7 covers Berkeley and Morgan counties); this resolver does
  not match by area.

Three cases keep a bare reason and stay `needs_catalog_match`, because a
person has to decide them: a record with no publication id in its series;
a record whose id is one letter short of a row that does not name the same
area (OF-1503 Alvon, where the table has OF-1503A Alvon/Rucker Gap); and a
lettered sheet of a compilation whose file name gives no letter range
(OF-8504A..P, where the table has OF-8504 Mason County).

Matching rules, strictest first:

1. The record's id is one of the row's ids. A row can carry two
   (`MAP-X10(GM-1)`, `MAP-WV38&39`).
2. Sheets of a lettered compilation: `OF-801B` matches the `OF-801` row
   because its file name gives the letter range (`OF_801A_G_...`). `OF-801Q`
   is outside the range and does not match.
3. The row's id is the record's id plus one letter (`OF-9902` and
   `OF-9902A`), and the record's title names every area of the row.
"""

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from rocktalk.resolvers.catalog import (
    CatalogMatch,
    FetchedCatalogResolver,
    match_seeds,
)
from rocktalk.resolvers.http import TIMEOUT, session


DATASETS_URL = (
    "https://ims.wvgs.wvnet.edu/server/rest/services/Statemap/"
    "Published_Geologic_Datasets/MapServer/2/query"
)
REQUEST_FORM_URL = (
    "https://experience.arcgis.com/experience/ce3da1f96cfd4ea2993abca5e01ae8d0"
)

_HOST = "www.wvgs.wvnet.edu"
_CATALOG_PATHS = (
    "/",
    "/wvges2/publications/pubcat_faqs.aspx",
    "/publications/pubcat_faqs",
)

# A publication id inside an NGMDB series or a table cell: a series prefix,
# then a number that may end in a letter (OF-801Q, DDS-8A, MAP-25A).
# NGMDB writes the map series as "Map-WV 26", "Map WV38" and "Map 25A".
_PREFIXES = r"OF|DDS|CGR|GM|MAP[\s\-]*WV|MAP[\s\-]*X|MAP"
_ID_RE = re.compile(
    rf"(?<![A-Za-z])(?P<prefix>{_PREFIXES})[\s\-_]*(?P<number>\d+[A-Za-z]?)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
# "MAP-WV38&39": more numbers of the same series after the first.
_MORE_NUMBERS_RE = re.compile(r"(?:\s*&\s*\d+[A-Za-z]?(?![A-Za-z0-9]))*")
# "OF_801A_G_WoodCoArea": the sheets a compilation's file covers.
_LETTER_RANGE_RE = re.compile(r"\d(?P<first>[A-Z])_(?P<last>[A-Z])_")


def publication_key(prefix, number):
    """`("of", "0402")` -> `OF-0402`; `("Map-WV", "26")` -> `MAP-WV26`."""
    prefix = re.sub(r"^MAP[\s\-]*(?=[WX])", "MAP-", prefix.upper())
    number = number.upper()
    sep = "" if prefix in ("MAP-WV", "MAP-X") else "-"
    return f"{prefix}{sep}{number}"


def publication_keys(text):
    """Every publication id in `text`, in order, without repeats.

    `OF-0402` -> [`OF-0402`]; `MAP-X10(GM-1)` -> [`MAP-X10`, `GM-1`];
    `MAP-WV38&39` -> [`MAP-WV38`, `MAP-WV39`].
    """
    keys = []
    for m in _ID_RE.finditer(text or ""):
        prefix = m.group("prefix")
        keys.append(publication_key(prefix, m.group("number")))
        # "38&39": more numbers of the same series.
        more = _MORE_NUMBERS_RE.match(text, m.end())
        for number in re.findall(r"\d+[A-Za-z]?", more.group(0)):
            keys.append(publication_key(prefix, number))
    return list(dict.fromkeys(keys))


def seed_publication_key(series):
    """The publication id in an NGMDB series field, or None.

    `Geologic Quadrangle Maps of West Virginia OF 0804` -> `OF-0804`;
    `Open File Report OF8504O` -> `OF-8504O`; `County Geologic Report
    CGR-24` -> `CGR-24`; `Map-WV 26` -> `MAP-WV26`.
    """
    keys = publication_keys(series)
    return keys[-1] if keys else None


@dataclass
class Dataset:
    """One row of WVGES's Publication Information table."""

    publication_id: str  # as WVGES writes it: "MAP-X10(GM-1)"
    keys: tuple  # ("MAP-X10", "GM-1")
    area_name: str
    area_type: str
    file_name: str

    @property
    def letter_range(self):
        """`OF_801A_G_WoodCoArea.gdb.zip` -> ("A", "G"); None without one."""
        m = _LETTER_RANGE_RE.search(self.file_name)
        return (m.group("first"), m.group("last")) if m else None


def parse_datasets(payload):
    """Published datasets from the table's query response.

    Rows still in progress (no publication id, file name `Pending`) are
    left out.
    """
    if "error" in payload:
        raise WvgsTableUnavailable(f"WVGES dataset table: {payload['error']}")
    datasets = []
    for feature in payload.get("features") or []:
        a = feature.get("attributes") or {}
        publication_id = (a.get("publication_id") or "").strip()
        file_name = (a.get("download_dataset") or "").strip()
        if not publication_id or not file_name or file_name.lower() == "pending":
            continue
        keys = tuple(publication_keys(publication_id))
        if not keys:
            # EM_Elkins_100K: an id outside the publication series.
            keys = (publication_id.upper(),)
        datasets.append(
            Dataset(
                publication_id=publication_id,
                keys=keys,
                area_name=(a.get("area_name") or "").strip(),
                area_type=(a.get("area_type") or "").strip(),
                file_name=file_name,
            )
        )
    return datasets


class WvgsTableUnavailable(Exception):
    """The dataset table answered with an ArcGIS error body."""


def _squash(s):
    """Lower-case letters and digits only: `Lake Sherwood` == `LakeSherwood`."""
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _names_every_area(title, dataset):
    areas = [a for a in re.split(r"/", dataset.area_name) if _squash(a)]
    squashed = _squash(title)
    return bool(areas) and all(_squash(a) in squashed for a in areas)


def _split_letter(key):
    """`OF-801B` -> (`OF-801`, `B`); (key, None) when it ends in a digit."""
    m = re.fullmatch(r"(.*\d)([A-Z])", key)
    return (m.group(1), m.group(2)) if m else (key, None)


def match_seed(seed, datasets):
    """Return (dataset, method, reason). dataset is None when unmatched.

    A reason led by `no_files:` means the record was read and WVGES has no
    dataset for it; a bare reason means a person should look.
    """
    key = seed_publication_key(seed.series)
    if key is None:
        return None, None, f"series {seed.series!r} has no WVGES publication id"

    hits = [d for d in datasets if key in d.keys]
    if len(hits) == 1:
        return hits[0], "publication_id", None
    if len(hits) > 1:
        return None, None, f"ambiguous: {len(hits)} WVGES datasets numbered {key}"

    base, letter = _split_letter(key)
    if letter:
        for d in datasets:
            if base not in d.keys:
                continue
            span = d.letter_range
            if span is None:
                return (
                    None,
                    None,
                    (
                        f"{key} may be a sheet of {d.publication_id} ({d.area_name}), "
                        f"whose file {d.file_name} does not say which sheets it covers"
                    ),
                )
            if span[0] <= letter <= span[1]:
                return d, "compilation_sheet", None

    near = [
        d for d in datasets if any(_split_letter(k) == (key, k[-1]) for k in d.keys)
    ]
    if len(near) == 1:
        d = near[0]
        if _names_every_area(seed.title, d):
            return d, "publication_id_suffix", None
        return (
            None,
            None,
            (
                f"WVGES has no dataset numbered {key}; {d.publication_id} covers "
                f"{d.area_name!r}, which the record's title does not fully name"
            ),
        )
    return (
        None,
        None,
        f"no_files: WVGES's table of published GIS datasets has no row for {key}",
    )


def _gated_reason(dataset):
    return (
        f"login_required: WVGES publishes GIS data for {dataset.publication_id} "
        f"({dataset.file_name}) but gives the download address only after its "
        f"data request form is submitted ({REQUEST_FORM_URL})"
    )


class WvgsCatalogResolver(FetchedCatalogResolver):
    name = "wvgs_publications"

    def __init__(self, fetch=None):
        super().__init__(fetch or self._fetch_datasets)

    def matches(self, url: str) -> bool:
        p = urlparse(url)
        return (
            p.netloc.lower() == _HOST
            and (p.path.lower().rstrip("/") or "/") in _CATALOG_PATHS
            and not p.query
        )

    @staticmethod
    def _fetch_datasets():
        r = session().get(
            DATASETS_URL,
            params={"where": "1=1", "outFields": "*", "f": "json"},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        return parse_datasets(r.json())

    def resolve_catalog(self, url, seeds):
        return self.match_datasets(self.catalog(), seeds)

    def match_datasets(self, datasets, seeds):
        def one(seed):
            dataset, _method, reason = match_seed(seed, datasets)
            if dataset is not None:
                reason = _gated_reason(dataset)
            return CatalogMatch(seed.seed_page_id, None, reason=reason), None

        return match_seeds(seeds, one)
