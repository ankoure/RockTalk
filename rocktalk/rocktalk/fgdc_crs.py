"""Read a layer's CRS from FGDC metadata when the data ships without one.

Legacy state-survey archives (e.g. DOGAMI GMS-112, issue #33) contain
shapefiles with no `.prj`. Their FGDC metadata (`Metadata.txt` in
indented-text form, or `*.xml`) still describes the spatial reference:

    Grid_Coordinate_System_Name:  Universal Transverse Mercator 1927
        UTM_Zone_Number:  10
    Horizontal_Datum_Name:  North American Datum of 1927

which is EPSG:26710. Falling back to EPSG:4326 for these would drop
features at UTM coordinates like (600000, 4670000) into nonsense bboxes.

`crs_from_fgdc` names an EPSG code: UTM (NAD27 / NAD83 / WGS84), Oregon
Statewide Lambert (NAD83 and NAD83(HARN), feet or meters), and geographic
lat/long.

`crs_from_fgdc_params` builds a CRS from the projection parameters
themselves, for the custom projections of legacy USGS products (issue
#14): the Quaternary Geologic Atlas (I-1420) sheets are Albers Equal Area
(29.5/45.5, -96, 23), I-1420 NM-14 is Lambert Conformal Conic, SIM 2836
and 2843 are Transverse Mercator with their own central meridians, and
Kitsap County (OFR 2009) is Washington State Plane North in survey feet:

    Map_Projection_Name: Albers Conical Equal Area
      Standard_Parallel: 29.5
      Standard_Parallel: 45.5
      Longitude_of_Central_Meridian: -96
      Latitude_of_Projection_Origin: 23
    ...
    Horizontal_Datum_Name: North American Datum of 1983

Supported families: Albers, Lambert Conformal Conic, Transverse Mercator,
Polyconic, Lambert Azimuthal Equal Area and Equidistant Conic. Every
parameter the family needs must be stated, and the datum must be named
(or follow from the ellipsoid: Clarke 1866 -> NAD27, GRS 1980 -> NAD83);
otherwise the answer is None. `fgdc_crs` tries the EPSG route first.

Anything else returns None, so the caller can refuse to guess.
"""

import re
from pathlib import Path

from pyproj import CRS

_MAX_BYTES = 2 * 1024 * 1024
_METADATA_SUFFIXES = (".txt", ".xml", ".met", ".fgd")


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
        oregon = (
            _close(parallels, 43.0)
            and _close(parallels, 45.5)
            and _close(meridian, -120.5)
            and _close(origin, 41.75)
        )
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


# --------------------------------------------------------------------------
# Projection parameters -> CRS
# --------------------------------------------------------------------------

# FGDC field -> (indented-text key, XML tag)
_FIELDS = {
    "projection": ("Map_Projection_Name", "mapprojn"),
    "parallel": ("Standard_Parallel", "stdparll"),
    "lon_0": ("Longitude_of_Central_Meridian", "longcm"),
    "lat_0": ("Latitude_of_Projection_Origin", "latprjo"),
    "x_0": ("False_Easting", "feast"),
    "y_0": ("False_Northing", "fnorth"),
    "k_0": ("Scale_Factor_at_Central_Meridian", "sfctrmer"),
    "units": ("Planar_Distance_Units", "plandu"),
    "ellipsoid": ("Ellipsoid_Name", "ellips"),
}

# Projection name (lowercase, punctuation dropped) -> (PROJ name, needs)
_PROJECTIONS = (
    ("albers", "aea", ("parallel", "lon_0", "lat_0")),
    ("lambert conformal", "lcc", ("parallel", "lon_0", "lat_0")),
    ("lambert azimuthal", "laea", ("lon_0", "lat_0")),
    ("transverse mercator", "tmerc", ("lon_0", "k_0")),
    ("polyconic", "poly", ("lon_0",)),
    ("equidistant conic", "eqdc", ("parallel", "lon_0", "lat_0")),
)

# The parameter block's own name, for files that leave out
# Map_Projection_Name (State Plane blocks state only the parameters).
_BLOCKS = (
    ("Albers_Conical_Equal_Area", "albers", "albers"),
    ("Lambert_Conformal_Conic", "lambertc", "lambert conformal"),
    ("Lambert_Azimuthal_Equal_Area", "lamberta", "lambert azimuthal"),
    ("Transverse_Mercator", "transmer", "transverse mercator"),
    ("Polyconic", "polycon", "polyconic"),
    ("Equidistant_Conic", "equicon", "equidistant conic"),
)

_DATUM_PROJ = {
    "nad27": "+datum=NAD27",
    "nad83": "+datum=NAD83",
    "harn": "+ellps=GRS80 +towgs84=0,0,0",
    "wgs84": "+datum=WGS84",
}

US_SURVEY_FOOT = 1200 / 3937
INTERNATIONAL_FOOT = 0.3048


def _unique_numbers(text, key):
    out = []
    for v in _numbers(text, *_FIELDS[key]):
        if not any(abs(v - o) < 1e-9 for o in out):
            out.append(v)
    return out


def _one_number(text, key):
    """The single value of a numeric field; None if absent or contradictory."""
    vals = _unique_numbers(text, key)
    return vals[0] if len(vals) == 1 else None


def _datum_or_ellipsoid(text):
    datum = _datum(text)
    if datum:
        return datum
    ell = " ".join(_values(text, *_FIELDS["ellipsoid"])).lower()
    if "clarke" in ell and "1866" in ell:
        return "nad27"
    if ("grs" in ell and "80" in ell) or "geodetic reference system" in ell:
        return "nad83"
    if "wgs" in ell and "84" in ell:
        return "wgs84"
    return None


def _units(text):
    """(PROJ units, metres per unit) for Planar_Distance_Units; meters if absent."""
    u = " ".join(_values(text, *_FIELDS["units"])).lower()
    if not u or "meter" in u or "metre" in u:
        return "m", 1.0
    if "international" in u and ("feet" in u or "foot" in u):
        return "ft", INTERNATIONAL_FOOT
    if "feet" in u or "foot" in u:
        return "us-ft", US_SURVEY_FOOT  # "survey feet", "feet" (US practice)
    return None


def _projection_family(text):
    name = re.sub(r"[^a-z ]", " ", (_first(text, *_FIELDS["projection"]) or "").lower())
    name = " ".join(name.split())
    if not name:
        for block, tag, family in _BLOCKS:
            if re.search(rf"\b{block}\b|<{tag}>", text, re.IGNORECASE):
                name = family
                break
    for key, proj, needs in _PROJECTIONS:
        if key in name and not (key == "transverse mercator" and "universal" in name):
            return proj, needs
    return None


def crs_from_fgdc_params(text):
    """A pyproj CRS built from FGDC projection parameters, or None."""
    if not text:
        return None
    fam = _projection_family(text)
    datum = _datum_or_ellipsoid(text)
    units = _units(text)
    if not fam or not datum or not units:
        return None
    proj, needs = fam
    unit_name, to_m = units
    params = {}
    if "parallel" in needs:
        parallels = _unique_numbers(text, "parallel")
        if not 1 <= len(parallels) <= 2:
            return None
        params["lat_1"] = parallels[0]
        params["lat_2"] = parallels[-1]
    for key in ("lon_0", "lat_0", "k_0"):
        v = _one_number(text, key)
        if v is None and key in needs:
            return None
        if v is not None:
            params[key] = v
    for key in ("x_0", "y_0"):
        # FGDC states false easting/northing in the planar units; PROJ wants metres.
        v = _one_number(text, key)
        params[key] = (v or 0.0) * to_m
    params.setdefault("lat_0", 0.0)
    proj_str = (
        f"+proj={proj} "
        + " ".join(f"+{k}={v!r}" for k, v in params.items())
        + f" {_DATUM_PROJ[datum]} +units={unit_name} +no_defs +type=crs"
    )
    try:
        return CRS.from_proj4(proj_str)
    except Exception:
        return None


def fgdc_crs(text):
    """CRS described by FGDC metadata: an EPSG code where one fits, else
    one built from the projection parameters; None if neither."""
    epsg = crs_from_fgdc(text)
    if epsg:
        return CRS.from_epsg(epsg)
    return crs_from_fgdc_params(text)


def metadata_crs_candidates(*roots):
    """{wkt: (CRS, [file names])} for every FGDC metadata file under `roots`
    (directories, or a file's directory) that states a CRS."""
    found = {}
    for r in roots:
        r = Path(r)
        base = r if r.is_dir() else r.parent
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in _METADATA_SUFFIXES:
                continue
            try:
                with path.open("rb") as fh:
                    text = fh.read(_MAX_BYTES).decode("utf-8", errors="replace")
            except OSError:
                continue
            if (
                "Horizontal_Coordinate_System_Definition" not in text
                and "<horizsys>" not in text.lower()
            ):
                continue
            crs = fgdc_crs(text)
            if crs is not None:
                found.setdefault(crs.to_wkt(), (crs, []))[1].append(path.name)
    return found


def pick_metadata_crs(found, layer_name=None):
    """(CRS, file name) from metadata_crs_candidates(): the one CRS they
    all state, or, when they disagree, the one CRS whose metadata file is
    named after the layer (lakemead_interpmeta.txt for lakemead_interp).
    (None, None) otherwise."""
    if len(found) == 1:
        crs, names = next(iter(found.values()))
        return crs, names[0]
    stem = re.sub(r"[^a-z0-9]", "", (layer_name or "").lower())
    if len(stem) >= 4:
        named = [
            (crs, n)
            for crs, names in found.values()
            for n in names
            if re.sub(r"[^a-z0-9]", "", n.lower()).startswith(stem)
        ]
        if len({c.to_wkt() for c, _ in named}) == 1:
            return named[0]
    return None, None


def find_metadata_crs(root, roots=(), layer_name=None):
    """Scan directories (or a file's directory) for FGDC metadata naming a CRS.

    The metadata inside `root` (the archive) decides when it states a CRS;
    `roots` (metadata files the publication lists on their own) are only
    read when it doesn't. Returns ``(CRS, file name)``, or ``(None, None)``
    when nothing states a CRS or the files disagree (see pick_metadata_crs).
    """
    found = metadata_crs_candidates(root)
    if not found and roots:
        found = metadata_crs_candidates(*roots)
    return pick_metadata_crs(found, layer_name)
