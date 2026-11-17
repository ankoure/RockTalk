"""Read a layer's CRS from FGDC metadata when the data ships without one.

Legacy state-survey archives (e.g. DOGAMI GMS-112, issue #33) contain
shapefiles with no `.prj`. Their FGDC metadata (`Metadata.txt` in
indented-text form, or `*.xml`) still describes the spatial reference:

    Grid_Coordinate_System_Name:  Universal Transverse Mercator 1927
        UTM_Zone_Number:  10
    Horizontal_Datum_Name:  North American Datum of 1927

which is EPSG:26710. Falling back to EPSG:4326 for these would drop
features at UTM coordinates like (600000, 4670000) into nonsense bboxes.

Supported: UTM (NAD27 / NAD83 / WGS84), Oregon Statewide Lambert (NAD83
and NAD83(HARN), feet or meters), and geographic lat/long. Anything else
returns None, so the caller can refuse to guess.
"""

import re
from pathlib import Path

_MAX_BYTES = 2 * 1024 * 1024
_METADATA_SUFFIXES = (".txt", ".xml", ".met")


def _values(text, txt_key, xml_tag):
    """All values for a field, from either the text or the XML encoding."""
    out = re.findall(rf"\b{txt_key}:[ \t]*([^\r\n<]+)", text, re.IGNORECASE)
    out += re.findall(rf"<{xml_tag}>\s*([^<]+?)\s*</{xml_tag}>", text, re.IGNORECASE)
    return [v.strip() for v in out if v.strip()]


def _first(text, txt_key, xml_tag):
    vals = _values(text, txt_key, xml_tag)
    return vals[0] if vals else None


def _numbers(text, txt_key, xml_tag):
    nums = []
    for v in _values(text, txt_key, xml_tag):
        try:
            nums.append(float(v))
        except ValueError:
            pass
    return nums


def _datum(text):
    raw = " ".join(_values(text, "Horizontal_Datum_Name", "horizdn")).lower()
    if not raw:
        return None
    if "1927" in raw or "nad27" in raw or "nad 27" in raw:
        return "nad27"
    if "harn" in raw or "high accuracy" in raw:
        return "harn"
    if "1983" in raw or "nad83" in raw or "nad 83" in raw:
        return "nad83"
    if ("wgs" in raw or "world geodetic" in raw) and "84" in raw:
        return "wgs84"
    return None


def _utm_epsg(zone, datum):
    if datum == "nad27" and 3 <= zone <= 22:
        return 26700 + zone
    if datum in ("nad83", "harn") and 1 <= zone <= 23:
        return 26900 + zone
    if datum == "wgs84" and 1 <= zone <= 60:
        return 32600 + zone
    return None


def _close(values, target):
    return any(abs(v - target) < 1e-6 for v in values)


def crs_from_fgdc(text):
    """EPSG code described by FGDC metadata text/XML, or None."""
    if not text:
        return None
    datum = _datum(text)

    zone = _first(text, "UTM_Zone_Number", "utmzone")
    if zone:
        try:
            return _utm_epsg(abs(int(float(zone))), datum)
        except ValueError:
            return None

    projection = (_first(text, "Map_Projection_Name", "mapprojn") or "").lower()
    if "lambert" in projection:
        parallels = _numbers(text, "Standard_Parallel", "stdparll")
        meridian = _numbers(text, "Longitude_of_Central_Meridian", "longcm")
        origin = _numbers(text, "Latitude_of_Projection_Origin", "latprjo")
        oregon = (_close(parallels, 43.0) and _close(parallels, 45.5)
                  and _close(meridian, -120.5) and _close(origin, 41.75))
        if not oregon or datum not in ("nad83", "harn"):
            return None
        units = (_first(text, "Planar_Distance_Units", "plandu") or "").lower()
        feet = "feet" in units or "foot" in units
        if datum == "harn":
            return 2994 if feet else 2993
        return 2992 if feet else 2991

    if projection or _first(text, "Grid_Coordinate_System_Name", "gridsysn"):
        return None  # projected, but not one we recognise

    geographic = re.search(r"\bGeographic:|<geograph>", text, re.IGNORECASE)
    if geographic:
        return {"nad27": 4267, "nad83": 4269, "harn": 4152, "wgs84": 4326}.get(datum)
    return None


def find_metadata_crs(root):
    """Scan a directory (or a file's directory) for FGDC metadata naming a CRS.

    Returns the first EPSG code found, or None.
    """
    root = Path(root)
    base = root if root.is_dir() else root.parent
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in _METADATA_SUFFIXES:
            continue
        try:
            with path.open("rb") as fh:
                text = fh.read(_MAX_BYTES).decode("utf-8", errors="replace")
        except OSError:
            continue
        if "Horizontal_Coordinate_System_Definition" not in text and "<horizsys>" not in text.lower():
            continue
        epsg = crs_from_fgdc(text)
        if epsg:
            return epsg
    return None
