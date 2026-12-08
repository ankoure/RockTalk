"""Build places.json: the names the map's "Go to a place" field knows.

The web app matches what is typed against this file in the browser, so
nothing typed leaves the site (docs/tile_schema.md, "places.json"). It holds:

- **states**, each with its extent;
- **counties** and **towns** (incorporated places and census-designated
  places), each with a point and the zoom that shows it;
- **quadrangles**: the USGS 7.5-minute cells, each with its centre.

Map titles aren't here: the app reads them from datasets.json.

Sources, both public domain (docs/data_terms.md):

- the Census Bureau's Gazetteer Files (places and counties): a name, a state,
  a land area and an internal point for each;
- the USGS National Map's map indices (``CellGrid_7_5Minute``): each
  quadrangle's name, primary state and cell.

Usage:

    uv run python rocktalk/publish/build_places.py --out places.json
    uv run python rocktalk/publish/build_tiles.py --places places.json ...

Downloads are kept in ``--workdir`` (about 100 MB, most of it the map
indices) and reused. The file changes only when a source does, so it is
built now and then, not with every tile build.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import math
import re
import urllib.request
import zipfile
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("build_places")

SCHEMA_VERSION = 1
GAZETTEER = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/"
PLACES_URL = GAZETTEER + "2024_Gaz_place_national.zip"
COUNTIES_URL = GAZETTEER + "2024_Gaz_counties_national.zip"
QUADS_URL = (
    "https://prd-tnm.s3.amazonaws.com/StagedProducts/MapIndices/National/GPKG/"
    "MapIndices_National_GPKG.zip"
)
QUADS_LAYER = "CellGrid_7_5Minute"
SOURCES = [
    "U.S. Census Bureau, 2024 Gazetteer Files (places, counties)",
    "U.S. Geological Survey, The National Map, Map Indices (7.5-minute cells)",
]

# USPS code -> name, for every state the sources name.
STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "PR": "Puerto Rico", "VI": "Virgin Islands",
    "GU": "Guam", "AS": "American Samoa", "MP": "Northern Mariana Islands",
}  # fmt: skip
STATE_CODES = {name: code for code, name in STATES.items()}

# "Abbeville city", "Abanda CDP", "Nashville-Davidson metropolitan government
# (balance)": the Census's legal description follows the name in lower case.
_LSAD = re.compile(r"(?:\s+(?:[a-z]+|CDP)\b)+(?:\s*\(.*\))?\s*$")


def place_name(name: str) -> str:
    """A place's name without its legal description: "Abbeville city" ->
    "Abbeville". A name that is all description is kept whole."""
    name = re.sub(r"\s*\(balance\)\s*$", "", name.strip())
    return _LSAD.sub("", name) or name


def zoom_for(land_m2: float, lo: int, hi: int) -> int:
    """The zoom at which a place of this land area about fills a map
    a few hundred pixels across: 12 for a small town, 9 for a large city."""
    side_km = math.sqrt(max(land_m2, 0.0)) / 1000.0
    return int(min(hi, max(lo, round(13.5 - math.log2(max(side_km, 1.0))))))


def _rows(text: str) -> Iterator[dict[str, str]]:
    """A gazetteer file's rows. Its header and values are padded with spaces."""
    for row in csv.DictReader(io.StringIO(text), delimiter="\t"):
        yield {(k or "").strip(): (v or "").strip() for k, v in row.items()}


def _point(row: dict[str, str]) -> tuple[float, float] | None:
    try:
        lat, lon = float(row["INTPTLAT"]), float(row["INTPTLONG"])
    except (KeyError, ValueError):
        return None
    return (round(lat, 3), round(lon, 3))


def towns(text: str, state_index: dict[str, int]) -> list[list]:
    """``[name, state, lat, lon, zoom]`` for each place, one per name in a
    state: where a city and a CDP share a name, the larger."""
    best: dict[tuple[str, int], tuple[float, list]] = {}
    for row in _rows(text):
        st, pt = state_index.get(row.get("USPS", "")), _point(row)
        name = place_name(row.get("NAME", ""))
        if st is None or pt is None or not name:
            continue
        land = float(row.get("ALAND") or 0)
        if (name, st) not in best or land > best[name, st][0]:
            best[name, st] = (land, [name, st, pt[0], pt[1], zoom_for(land, 9, 13)])
    return [v for _, v in sorted(best.values(), key=lambda b: (b[1][0], b[1][1]))]


def counties(text: str, state_index: dict[str, int]) -> list[list]:
    """``[name, state, lat, lon, zoom]`` for each county, as the Census
    names it ("Addison County", "Orleans Parish")."""
    out = []
    for row in _rows(text):
        st, pt = state_index.get(row.get("USPS", "")), _point(row)
        if st is None or pt is None or not row.get("NAME"):
            continue
        zoom = zoom_for(float(row.get("ALAND") or 0), 6, 11)
        out.append([row["NAME"], st, pt[0], pt[1], zoom])
    return sorted(out, key=lambda r: (r[0], r[1]))


def quads(
    cells: Iterable[tuple[str | None, str | None, tuple[float, float, float, float]]],
    state_index: dict[str, int],
) -> tuple[list[list], dict[int, list[float]]]:
    """``[name, state, lat, lon]`` for each named cell (its centre), and each
    state's extent, from the cells whose primary state it is. ``cells`` are
    (name, primary state's name, (west, south, east, north))."""
    out, extents = [], {}
    for name, state, (w, s, e, n) in cells:
        st = state_index.get(STATE_CODES.get(state or "", ""))
        if st is None or not (name or "").strip():
            continue
        out.append([name.strip(), st, round((s + n) / 2, 3), round((w + e) / 2, 3)])
        if w > 0:  # the Aleutians past 180°: the state's extent stops there
            continue
        x = extents.setdefault(st, [w, s, e, n])
        x[:] = [min(x[0], w), min(x[1], s), max(x[2], e), max(x[3], n)]
    return sorted(out, key=lambda r: (r[0], r[1])), extents


def build(places_txt: str, counties_txt: str, cells, built_at: str) -> dict:
    """places.json's contents. A state with no cell (none, in the sources as
    they are) is left out of ``states`` but keeps its towns and counties."""
    codes = sorted(STATES)
    index = {c: i for i, c in enumerate(codes)}
    quad_rows, extents = quads(cells, index)
    return {
        "built_at": built_at,
        "schema_version": SCHEMA_VERSION,
        "sources": SOURCES,
        "state_codes": codes,
        "states": [
            [STATES[c], i, *(round(v, 3) for v in extents[i])]
            for i, c in enumerate(codes)
            if i in extents
        ],
        "counties": counties(counties_txt, index),
        "towns": towns(places_txt, index),
        "quads": quad_rows,
    }


# ---------------------------------------------------------------- downloads


def fetch(url: str, workdir: Path) -> Path:
    """The file at ``url``, in ``workdir``: downloaded once."""
    path = workdir / url.rsplit("/", 1)[-1]
    if not path.exists():
        log.info("downloading %s", url)
        tmp = path.with_suffix(path.suffix + ".part")
        with urllib.request.urlopen(url) as r, tmp.open("wb") as f:  # noqa: S310
            while chunk := r.read(1 << 20):
                f.write(chunk)
        tmp.rename(path)
    return path


def _zipped_text(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".txt"))
        return z.read(name).decode("utf-8-sig")


def read_cells(zip_path: Path, workdir: Path):
    """(name, primary state, bounds) for each 7.5-minute cell."""
    import pyogrio

    with zipfile.ZipFile(zip_path) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".gpkg"))
        gpkg = workdir / name
        if not gpkg.exists():
            z.extract(name, workdir)
    df = pyogrio.read_dataframe(
        gpkg, layer=QUADS_LAYER, columns=["CELL_NAME", "PRIMARY_STATE"]
    )
    bounds = df.geometry.bounds
    return zip(
        df["CELL_NAME"],
        df["PRIMARY_STATE"],
        zip(bounds["minx"], bounds["miny"], bounds["maxx"], bounds["maxy"]),
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=Path("places.json"))
    ap.add_argument(
        "--workdir",
        type=Path,
        default=Path(".cache/places"),
        help="where the downloads are kept (default .cache/places)",
    )
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args.workdir.mkdir(parents=True, exist_ok=True)
    data = build(
        _zipped_text(fetch(PLACES_URL, args.workdir)),
        _zipped_text(fetch(COUNTIES_URL, args.workdir)),
        read_cells(fetch(QUADS_URL, args.workdir), args.workdir),
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False))
    log.info(
        "%s: %d states, %d counties, %d towns, %d quadrangles, %.1f MB",
        args.out,
        len(data["states"]),
        len(data["counties"]),
        len(data["towns"]),
        len(data["quads"]),
        args.out.stat().st_size / 1e6,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
