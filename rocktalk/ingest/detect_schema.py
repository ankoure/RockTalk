"""Detect the schema family of an expanded GIS archive and pick its layers.

A downloaded archive may hold several geodatabases, shapefiles, CSV exports,
basemap layers and topology-error layers. This module turns an expanded
archive into an inventory of *groups* (one per file geodatabase, GeoPackage,
personal geodatabase, E00 file or coverage, plus one group for all loose
shapefile/CSV/DBF files), detects which known schema family each group
follows, and picks:

* exactly one map-unit polygon layer (never "all layers", and never a
  point/line layer or a reference layer such as a PLS grid; see select()),
  except where a publication ships one polygon layer per map unit, named
  for the unit (Oklahoma GS: Qal.shp, Pgr.shp; see unit_layers()): those
  are read together as one, and except where it ships each map plate as a
  container of its own (NMBGMR GM-36: one .mpk per quadrangle; see
  select()): each plate's layer is read, and the plates make one map,
* optionally the ContactsAndFaults line layer, and
* the unit description / lookup table, if the family has one.

The crosswalk below maps each family's source columns onto the canonical
``map_unit`` columns (see migrations/009_map_unit.sql and issue #3): unit
tables through ``Family.columns``, unit text stored on the polygon layer
through ``Family.attribute_columns``. :func:`crosswalk_rows` flattens it into
registry rows. tests/fixtures/crosswalk/ has a small sample per family.

Matching is by layer/table name, case-insensitive, ignoring spaces and
hyphens, and tolerant of prefixes: ``GM_MapUnitPolys`` and
``Allentown_surficial_MapUnitPolys`` both match ``mapunitpolys``, but
``CS_CSAMapUnitPolys`` (a cross-section) does not.
"""

from __future__ import annotations

import codecs
import collections
import csv
import io
import logging
import math
import re
import warnings
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path

import pyogrio
from pyproj import CRS, Transformer

from units.unit_codes import GEOAGE_FONT_MAP, MBMG_ARCINFO_GLYPHS


log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Name helpers
# ---------------------------------------------------------------------------


def normalize_name(name: str) -> str:
    """Lowercase, drop spaces and hyphens: 'Description of Map Units' -> 'descriptionofmapunits'."""
    return re.sub(r"[\s\-]+", "", name).lower()


def named(sig: str) -> re.Pattern:
    """Pattern for a table name, optionally behind an underscore-delimited prefix."""
    return re.compile(rf"^(?P<prefix>.*_)?(?:{sig})$")


# Topology-error layers (T_1_DirtyAreas, ...), annotation feature classes,
# correlation-of-map-units and cross-section feature classes.
_AUX_LAYER = re.compile(
    r"^t_\d+_"  # ArcGIS topology errors
    r"|anno\d*$"  # annotation
    r"|(?:^|_)cmu"  # correlation of map units (CMUMapUnitPolys, COMU_...)
    r"|(?:^|_)cs[a-z]?(?:_|mapunitpolys|contactsandfaults|cartographiclines|orientationpoints)"
)

# Basemap / reference data: matched against every path component of the
# group (gdb name, folders, file stem) and against layer names.
# Word-ish boundaries so 'Geodatabase' does not match 'base'.
_BASEMAP = re.compile(
    r"(?:^|[_\W\d])(?:basemap|base|basedata|topo|topographic|hillshade|hillshd)(?:[_\W\d]|$)"
    r"|^vector_",
    re.IGNORECASE,
)


def _tokens(name: str) -> str:
    """Lowercase, every run of non-alphanumerics -> '_': 'Bedrock Geology' -> 'bedrock_geology'."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


# Token boundaries for _tokens() names: '_', a digit, or either end.
_B, _E = r"(?:^|_|\d)", r"(?:_|\d|$)"

# Reference layers shipped next to a geologic map that are never its map
# units: PLS and MGRS grids, well/borehole data (MN County Well Index,
# Quaternary data index), cross sections, hyperlink hotspots, annotation and
# labels, and the sheet's correlation chart, legend, explanation or scale bar
# drawn in map coordinates (OF 97-97's alq_corr.e00, "Correlation table for
# the units", with the map's PTYPE codes on its boxes; the GSA Mojave maps'
# scalebar.e00, "Polygon coverage containing the scalebar").
# Matched against layer names and container (gdb, e00, ...) names.
_REFERENCE = re.compile(
    rf"{_B}(?:"
    r"plss?|sectpy\w*|twpshp\w*|town_?range|sections?|sec_?grid\w*|mgrs\w*"
    r"|cwi|qdi|wwpt"
    r"|xs(?=[_\d])|xsec\w*|xsln|x_sec|lixpy\w*|cross_?sections?"  # not 'Xs' (a unit symbol)
    r"|links?|anno\w*|labels?|index\w*|footprints?"
    r"|corr|correlation|legends?|explan\w*|scale_?bars?"
    rf"){_E}"
)

# Cultural, hydrographic and boundary layers. Place names reuse these words
# ('Fullerton_Lake_Surface_Geology', 'Lake_County_Geology'), so they only
# mark a layer as reference when its name has no geology hint.
_PLACE_REFERENCE = re.compile(
    rf"{_B}(?:"
    r"townships?|outln\w*|outlines?|bdry|bndry|boundar(?:y|ies)|borders?"
    r"|cnty|count(?:y|ies)|counpy\w*|mcd|quads|states?_?lines?"
    r"|cit(?:y|ies)|roads?|rdln\w*|streets?|highways?|railroads?"
    r"|lakes?|lkpg|openw\w*|rivers?|streams?|nhd\w*|hyln|hydro\w*"
    rf"){_E}"
)

# Derived maps that reuse geology words ('Depth_to_Bedrock_polygons',
# 'bedrock_topography'): depth to bedrock, bedrock topography, thickness,
# sand-distribution models and their unit masks, outcrop areas. Kept as
# candidates, but they get no name hint, so the geologic map itself wins.
_DERIVED = re.compile(
    rf"{_B}(?:"
    r"depth\w*|dtpg|dt|dtb|btpg|bt|bdrk_?topo\w*|topo|topog\w*|contours?"
    r"|thck\w*|thickness\w*|isopach\w*|stacked\w*|topups\w*|masks?"
    r"|outcrop\w*|oc[a-z]{0,4}(?:pg|ln)"
    rf"){_E}"
)

# Name hints for picking the map-unit layer when no family is detected,
# best first. Surficial geology outranks bedrock: a County Atlas Part A ships
# both, and the surficial map is the record's own dataset row. The bedrock
# map is then read as its companion (see :func:`name_theme`, select()).
# MGS abbreviations: sg/bg = surficial/bedrock geology, pg/py/nt = polygons,
# often with a quadrangle code between them (sgknrpg = Knife River).
# Aquifer-system maps (Indiana DNR UNC_AQSYS / BED_AQSYS, MN Part B) count
# as geology; unconsolidated ones as surficial. A *polygon* layer named
# 'contacts' holds the units built from the contacts (Vermont GS town maps);
# GeMS ContactsAndFaults is a line layer and never a candidate.
_SURFICIAL_HINT = re.compile(
    r"surficial|surf_?geo|surface_?geo|quaternary|unconsolidated|(?:^|_)unc_"
    r"|(?:^|_)sg[a-z]{0,4}(?:pg|nt|py|_?poly)|(?:^|_)sg(?:_|$)"
)
_GEOLOGY_HINT = re.compile(
    r"mapunit|geolog|geol|geo_?unit|glg|formation|bedrock|litho|unit"
    r"|aquifer|aqsys|hydrostrat|contact"
    r"|geo(?:_|$|p$|poly)"  # ftmogeo, omgeop, geo_poly; not George, geophys
    r"|(?:^|_)bg[a-z]{0,4}(?:pg|nt|py|_?poly)|(?:^|_)bg(?:_|$)"
)
_POLYGON_HINT = re.compile(r"poly|pal$")

# A name that says bedrock geology, as _SURFICIAL_HINT says surficial. Not
# 'bdrk' (MGS bdrk_10ft_srf, terrace_bdrk: bedrock surfaces and outcrops) and
# not Indiana DNR's BED_AQSYS: a county's bedrock aquifer systems are an
# NGMDB record of their own.
_BEDROCK_HINT = re.compile(
    r"bedrock|(?:^|_)bg[a-z]{0,4}(?:pg|nt|py|_?poly)|(?:^|_)bg(?:_|$)"
)

THEMES = ("surficial", "bedrock")


def name_theme(name: str) -> str | None:
    """'surficial' or 'bedrock' when a layer or container name says which
    geologic map it holds; None when it says neither or both, or names a
    derived map (depth to bedrock, bedrock topography)."""
    if _DERIVED.search(_tokens(name)):
        return None
    n = normalize_name(name)
    s, b = bool(_SURFICIAL_HINT.search(n)), bool(_BEDROCK_HINT.search(n))
    if s == b:
        return None
    return "surficial" if s else "bedrock"


# Layers whose units are aquifer systems, not geologic map units (#3): Indiana
# DNR UNC_AQSYS / BED_AQSYS (#21), MN DNR County Atlas Part B.
_HYDRO_LAYER = re.compile(r"aqsys|aquifer|hydrostrat")


def unit_kind(layer_names) -> str:
    """``map_unit.unit_kind`` for units read from these polygon layers:
    'hydrostratigraphic' when every one is an aquifer-system layer, else
    'geologic'."""
    names = [normalize_name(n) for n in layer_names or ()]
    if names and all(_HYDRO_LAYER.search(n) for n in names):
        return "hydrostratigraphic"
    return "geologic"


def is_auxiliary_layer(name: str) -> bool:
    return bool(_AUX_LAYER.search(normalize_name(name)))


def is_basemap_name(name: str) -> bool:
    return bool(_BASEMAP.search(name))


def name_hint(name: str) -> int:
    """How much a layer name looks like the map-unit layer: 3 surficial
    geology, 2 other geology / map units, 1 a generic polygon name, 0 none
    (or a derived map such as depth to bedrock)."""
    if _DERIVED.search(_tokens(name)):
        return 0
    n = normalize_name(name)
    for score, pat in ((3, _SURFICIAL_HINT), (2, _GEOLOGY_HINT), (1, _POLYGON_HINT)):
        if pat.search(n):
            return score
    return 0


def is_reference_name(name: str) -> bool:
    """PLS grid, well data, cross section, link hotspot, annotation or label;
    or a cultural / hydrographic / boundary layer with no geology hint."""
    t = _tokens(name)
    if _REFERENCE.search(t):
        return True
    return bool(_PLACE_REFERENCE.search(t)) and name_hint(name) < 2


# ---------------------------------------------------------------------------
# Crosswalk
# ---------------------------------------------------------------------------

# Canonical map_unit columns a family's unit table can feed.
CANONICAL_COLUMNS = (
    "unit_code",
    "name",
    "full_name",
    "age_text",
    "description",
    "hierarchy_key",
    "geomaterial",
    "geomaterial_confidence",
    "paragraph_style",
)

_GEMS_DMU_COLUMNS = {
    "unit_code": "MapUnit",
    "name": "Name",
    "full_name": "FullName",
    "age_text": "Age",
    "description": "Description",
    "hierarchy_key": "HierarchyKey",
    "geomaterial": "GeoMaterial",
    "geomaterial_confidence": "GeoMaterialConfidence",
    "paragraph_style": "ParagraphStyle",
}


def snake_key(name: str) -> str:
    """A column name with case and underscores dropped: 'MapUnit' and
    'Map_Unit' are the same column. Washington GS's statewide geodatabases
    follow GeMS but name every field in snake case (Map_Unit, Full_Name,
    Hierarchy_Key, GeoMaterial_Confidence), with the GeMS name as its alias."""
    return str(name).replace("_", "").lower()


def snake_columns(fields) -> dict[str, str]:
    """``snake_key`` -> the actual name, for the keys only one field has."""
    seen: dict[str, list[str]] = {}
    for f in fields:
        seen.setdefault(snake_key(f), []).append(str(f))
    return {k: v[0] for k, v in seen.items() if len(v) == 1}


_NO_VALUE = {"", "<null>", "null", "none", "nan"}


def _scope_text(v) -> str | None:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    s = str(v).strip()
    return None if s.lower() in _NO_VALUE else s


def scope_columns(family: "Family", names) -> tuple[str, ...]:
    """The columns among ``names`` that hold a row's map id for a family
    with a ``map_scope``: the scope column itself, or one column per part of
    ``map_scope_columns`` (a part no column matches is left out)."""
    by_lower = {str(n).lower(): str(n) for n in names}
    if not family.map_scope_columns:
        col = by_lower.get((family.map_scope or "").lower())
        return (col,) if col else ()
    out = []
    for globs in family.map_scope_columns:
        hit = next(
            (
                orig
                for g in globs
                for low, orig in by_lower.items()
                if fnmatchcase(low, g.lower())
            ),
            None,
        )
        if hit:
            out.append(hit)
    return tuple(out)


def map_id(family: "Family", values) -> str | None:
    """A map's id from the values of its :func:`scope_columns`, as matched
    across a container's tables; None when every value is blank.

    One column: trimmed and upper-cased (Esri GUIDs, '{5830E828-...}').
    Several: also with spaces, hyphens and underscores read alike and the
    parts joined with ' | ', because Washington GS writes one publication
    number as 'MS-2017-03' on its polygons and 'MS 2017-03' in its unit
    table ('OF67_265' / 'OF67-265', 'MF 2016' / 'MF-2016').
    """
    texts = [_scope_text(v) for v in values]
    if not any(texts):
        return None
    if not family.map_scope_columns:
        return texts[0].upper() if texts[0] else None
    return " | ".join(re.sub(r"[\s_-]+", " ", t or "").upper() for t in texts)


@dataclass(frozen=True)
class Family:
    """One schema family's detection signature and crosswalk."""

    name: str
    # Every pattern must match some layer/table name in the group.
    requires: tuple[re.Pattern, ...]
    # Pattern for the map-unit polygon layer.
    polygon: re.Pattern
    # Column(s) that must exist on the polygon layer (any one, case-insensitive).
    polygon_columns: tuple[str, ...] = ()
    # Non-spatial unit description / lookup table, if the family has one.
    unit_table: re.Pattern | None = None
    description_source: str | None = None
    # canonical column -> source column, or a tuple of source columns joined
    # with '; '. Source names are case-insensitive and may be fnmatch globs
    # ('MapUnitA_*'), which match every such column, in column order.
    # A family can keep this crosswalk with no ``unit_table`` (UGS): its table
    # is then found by the sidecar search, which applies the crosswalk to any
    # table keyed on ``columns['unit_code']``.
    columns: dict = field(default_factory=dict)
    # Column on the polygon layer that carries the unit code, or a tuple of
    # alternatives: the first one the layer has is the unit column.
    unit_column: str | tuple[str, ...] | None = None
    # Crosswalk for unit text carried as polygon attributes (one map_unit row
    # per distinct unit code, description_source='attribute'). Used for
    # families with no unit table; same format as ``columns``, except that
    # when ``unit_column`` is a tuple, 'unit_code' is the column it picks.
    attribute_columns: dict = field(default_factory=dict)
    # If no polygon on the layer has a description longer than this, the
    # description column holds unit names ('thin till'), not descriptions,
    # and its values are read as names instead. 0 turns this off.
    label_max_len: int = 0
    # ASCII stand-ins for age symbols in this family's unit codes
    # (unit_codes.GEOAGE_FONT_MAP or a publisher's own). The codes are stored
    # as typed; a PDF prints the expanded form ('*Ma' -> 'IPMa'), so
    # extract_pdf_dmu.py matches through the expansion.
    code_glyphs: dict = field(default_factory=dict)
    # Pattern the container's name (gdb / .e00 / coverage stem, normalised)
    # must match. For ArcInfo, whose layers are always ARC/LAB/PAL, the file
    # name is what says which coverage holds the map units.
    container: re.Pattern | None = None
    # Column of the unit table (and the polygons) naming the source map in a
    # multi-map container (AK GeMS ``product_id``). A unit table spanning
    # several maps reuses codes with different meanings across them, and
    # map units join on (dataset, code) alone, so the ingester splits such a
    # container into one dataset per map (#157).
    map_scope: str | None = None
    # When the map is not named by one column called ``map_scope`` in every
    # table: the parts of the map id, each a tuple of fnmatch globs for that
    # part's column in the polygons, the unit table and the map table
    # (Washington GS: publication number and quad, MAP_UNIT_24K_PUB_NUMBER /
    # DMU_24K_PUB_NUMBER / DATA_SOURCES_24K_PUB_NUMBER). ``map_scope`` is then
    # only the name the map id goes by ('map'). See :func:`map_id`.
    map_scope_columns: tuple[tuple[str, ...], ...] = ()
    # The container's table of its maps, one row per ``map_scope`` value
    # (AK GeMS ``product_info``), and its crosswalk onto each map's dataset
    # row: 'title', 'label', 'publication_date', 'map_scale', 'citation'
    # (the URL of the map's own publication) and 'reference' (the map's
    # bibliographic reference, which gives the title, year and scale the
    # table has no column for). Source names may be fnmatch globs.
    map_table: re.Pattern | None = None
    map_columns: dict = field(default_factory=dict)

    @property
    def unit_columns(self) -> tuple[str, ...]:
        u = self.unit_column
        return (u,) if isinstance(u, str) else tuple(u or ())

    def unit_column_in(self, fields) -> str | None:
        """The actual name of the unit column among ``fields``, or None."""
        by_lower = {str(f).lower(): str(f) for f in fields}
        exact = next(
            (by_lower[c.lower()] for c in self.unit_columns if c.lower() in by_lower),
            None,
        )
        if exact is not None:
            return exact
        # Washington GS writes the GeMS names in snake case (Map_Unit).
        snake = snake_columns(fields)
        return next(
            (snake[k] for c in self.unit_columns if (k := snake_key(c)) in snake),
            None,
        )


_WA_MUP = re.compile(r"^(?P<prefix>surface_(?:24k|int|100k)_)map_unit$")
_WA_DMU = re.compile(r"^(?P<prefix>surface_(?:24k|int|100k)_)dmu$")
_WA_SOURCES = re.compile(r"^(?P<prefix>surface_(?:24k|int|100k)_)data_sources$")

_MUP = named("mapunitpolys")
_DMU = named("descriptionofmapunits")
# Alaska DGGS's AK GeMS (#17): GeMS with snake_case table and column names
# (map_unit_polys.map_unit, description_of_map_units.age_label, ...) plus
# DGGS fields (product_id, distribution_policy, symbol_info).
_AK_MUP = named("map_unit_polys")
_AK_DMU = named("description_of_map_units")
# UGS map-unit polygons; a date or datum suffix ('_20160607', '_NAD27'), but
# not '_labels' / '_leaders' / '_overlays1' (annotation and overprints).
_UGS_UNITS = named(
    r"geologicunits?(?:_(?:nad\d\d|\d{8}))?|geounits|glacialunits|geology_?polys?"
)

# normalize_name drops spaces, so 'Ashland Surface Geology' arrives as
# 'ashlandsurfacegeology': the prefix need not end in '_'.
_LGS_SURFACE_GEOLOGY = re.compile(r"^(?P<prefix>.+?)?surface_?geology(?:_z\d+)?$")

# Vermont GS unit polygons (see the vt_surficial family). Never a bedrock
# layer: Cabot ships Cabot100kBedrockContactPolys next to CabotContactPolys.
_VT_POLY = re.compile(
    r"^(?!.*bedrock)(?P<prefix>.+?)?"
    r"(?:contacts?(?:_?polys|_?polygons?)?|surficialunits|surficialgeologicmapunits)$"
)
# Unit-code columns of the Vermont releases, preferred first: MapUnit
# before Label (Groton and Stowe carry both, with the same values), UNIT
# before MAJOR_UNIT (Wallingford; UNIT is finer). The layer name also
# matches Michigan GS's Duck Lake quad package, whose SurficialUnits is a
# soils overlay: MAP_UNIT holds the legend codes, UNIT is blank on 450 of
# 508 polygons. No Vermont release has a MAP_UNIT column.
_VT_UNIT_COLUMNS = (
    "Lithcode",
    "Lith",
    "SurfUnit",
    "UnitCode",
    "Unit_Code",
    "MapUnit",
    "Map_Unit",
    "UNIT",
    "Label",
    "VALUE_",
)

# Order matters: the first family whose signature matches wins.
FAMILIES: tuple[Family, ...] = (
    Family(
        name="gems",
        requires=(_MUP, _DMU, named("geomaterialdict")),
        polygon=_MUP,
        unit_table=_DMU,
        description_source="gems_dmu",
        columns=_GEMS_DMU_COLUMNS,
        unit_column="MapUnit",
    ),
    Family(
        name="ncgmp09",
        requires=(_MUP, _DMU, named("standardlithology")),
        polygon=_MUP,
        unit_table=_DMU,
        description_source="gems_dmu",
        columns={
            **_GEMS_DMU_COLUMNS,
            "geomaterial": "GeneralLithology",
            "geomaterial_confidence": "GeneralLithologyConfidence",
        },
        unit_column="MapUnit",
    ),
    # GeMS-shaped but missing the GeoMaterialDict / StandardLithology tables
    # (early GeMS drafts and partial exports). The DMU is still authoritative.
    Family(
        name="gems_partial",
        requires=(_MUP, _DMU),
        polygon=_MUP,
        unit_table=_DMU,
        description_source="gems_dmu",
        columns=_GEMS_DMU_COLUMNS,
        unit_column="MapUnit",
    ),
    # AK GeMS. DGGS publishes it next to the federal GeMS package, which
    # the resolver prefers; it is ingested when it is the only package with
    # the map (PIR 2025-5). The DMU has no plain Age column: age_label is
    # the age text ('Albian[?]-Cenomanian'); age_oldest / age_youngest are
    # its two ends. DDS 24, the AK GeMS multi-map repository, keys its DMU
    # on (product_id, map_unit) and lists its maps in product_info: see
    # map_scope.
    Family(
        name="ak_gems",
        requires=(_AK_MUP, _AK_DMU),
        polygon=_AK_MUP,
        unit_table=_AK_DMU,
        description_source="gems_dmu",
        columns={
            "unit_code": "map_unit",
            "name": "name",
            "full_name": "full_name",
            "age_text": "age_label",
            "description": "description",
            "hierarchy_key": "hierarchy_key",
            "geomaterial": "geo_material",
            "geomaterial_confidence": "geo_material_confidence",
            "paragraph_style": "paragraph_style",
        },
        unit_column="map_unit",
        map_scope="product_id",
        map_table=named("product_info"),
        map_columns={
            "title": "name",
            "label": "label",
            "publication_date": "pub_date",
            "map_scale": "map_scale_denominator",
            "citation": "citation_link",
        },
    ),
    # Washington GS statewide surface geology (WGS_Surface_Geology_24k.gdb,
    # WGS_25K_99K_SURFACE_WAGEMS.gdb, WGS_100K_SURFACE_GEOLOGY.gdb): the
    # survey's own GeMS-like layout, one polygon layer and one unit table for
    # every published map at that scale. Each row names its source map: a
    # publication number, and at 1:24,000 a quadrangle too, since one
    # publication covers several quads and describes a unit quad by quad. A
    # code means something else on the next map (Qa has 176 rows in the 24k
    # table), so the container is split into one dataset per map
    # (``map_scope``). The 1:100,000 database is one statewide compilation
    # plus the Port Townsend sheet. The 1:500,000 and 1:250,000 databases are
    # plain GeMS in snake case (see snake_key) and never reach this family.
    Family(
        name="wa_surface",
        requires=(_WA_MUP, _WA_DMU),
        polygon=_WA_MUP,
        unit_table=_WA_DMU,
        description_source="gems_dmu",
        columns={
            "unit_code": "DMU_*_MAP_UNIT",
            "name": ("DMU_24K_NAME", "DMU_INT_NAME", "DMU_100K_NAME"),
            "full_name": (
                "DMU_24K_FULL_NAME",
                "DMU_INT_FULL_NAME",
                "DMU_100K_FULL_NAME",
            ),
            "age_text": ("DMU_24K_AGE", "DMU_INT_AGE", "DMU_100K_AGE"),
            "description": (
                "DMU_24K_DESCRIPTION",
                "DMU_INT_DESCRIPTION",
                "DMU_100K_DESCRIPTION",
            ),
            "geomaterial": (
                "DMU_24K_GEOMATERIAL",
                "DMU_INT_GEOMATERIAL",
                "DMU_100K_GEOMATERIAL",
            ),
            "geomaterial_confidence": (
                "DMU_24K_GEOMATERIAL_CONF",
                "DMU_INT_GEOMATERIAL_CONF",
                "DMU_100K_GEOMATERIAL_CONF",
            ),
        },
        unit_column=("MAP_UNIT_24K", "MAP_UNIT_INT", "MAP_UNIT_100K"),
        map_scope="map",
        map_scope_columns=(
            ("*_pub_number",),
            ("*_quad_name", "data_source_*_quad"),
        ),
        map_table=_WA_SOURCES,
        # No 'citation': a map's own NGMDB record links a zip of PDFs with no
        # GIS data, so the map is not left to that record (see own_records).
        map_columns={"reference": "DATA_SOURCE*_CITATION"},
    ),
    # NPS Geologic Resources Inventory: <park>glg polygons + <park>unit table.
    Family(
        name="nps_gri",
        requires=(named("[a-z]{4}glg"), named("[a-z]{4}unit")),
        polygon=named("[a-z]{4}glg"),
        unit_table=named("[a-z]{4}unit"),
        description_source="lookup_table",
        columns={
            "unit_code": "GLG_SYM",
            "name": "GLG_NAME",
            "age_text": "AGE_TEXT",
            "geomaterial": "MJ_LITH",
        },
        unit_column="GLG_SYM",
    ),
    # Utah Geological Survey (#16): <Map>_GeologicUnits polygons, in a file
    # gdb and again as shapefiles. Older 30'x60' releases call them geounits,
    # geology_poly(s), GeologyPolys or GlacialUnits. They always carry
    # UnitSymbol and UnitName, usually Age_Strat (or Age), Composition and
    # Genesis, and on newer maps Description (cut at 254 in the shapefile).
    # About half the maps also ship a lookup table of the same columns with
    # the full descriptions. It has no fixed name (GeoUnitsAttributes,
    # GIS_attributes, GIS Map attributes, GeologicUnit_AttributeTable, ...),
    # header (Unit Symbol, AgeStrat, Decription), or format (CSV with a title
    # banner, bare-CR or '|'-delimited; XLS; XLSX), and usually sits outside
    # the gdb. So it isn't the family's unit table: the sidecar search finds
    # it by its codes and maps it with ``columns``. Its rows (lookup_table)
    # outrank the units read off the polygons (attribute).
    Family(
        name="ugs",
        requires=(_UGS_UNITS,),
        polygon=_UGS_UNITS,
        polygon_columns=("UnitSymbol",),
        description_source="lookup_table",
        columns={
            "unit_code": "UnitSymbol",
            "name": "UnitName",
            "age_text": "Age_Strat",
            "description": "Description",
            "geomaterial": ("Composition", "Genesis"),
        },
        unit_column="UnitSymbol",
        attribute_columns={
            "unit_code": "UnitSymbol",
            "name": "UnitName",
            "age_text": ("Age_Strat", "Age"),
            # Shapefile DBF names stop at 10 characters.
            "description": ("Description", "Descriptio"),
            "geomaterial": ("Composition", "Compositio", "Genesis"),
        },
    ),
    # Illinois SGS Geologic Map Data Model (GMDM, 2009): an Access personal
    # geodatabase (<pub>.mdb) with Geo_Unit_Py polygons and the map legend as
    # Geo_Unit_Legend_Tb. GUMatDesc is the lithology, GUInterp the
    # interpretation; both are part of the sheet's unit description (#23).
    Family(
        name="isgs_gmdm",
        requires=(named("geo_unit_py"), named("geo_unit_legend_tb")),
        polygon=named("geo_unit_py"),
        unit_table=named("geo_unit_legend_tb"),
        description_source="lookup_table",
        columns={
            "unit_code": "GUAbbrev",
            "name": "GUName",
            "age_text": "GUAge",
            "description": ("GUMatDesc", "GUInterp"),
        },
        unit_column="GUAbbrev",
    ),
    # Montana BMG "legacy" bundles (#26): <quad>_legacy.gdb plus a Shapefile/
    # export, MapUnitPolys carrying unit text as attributes. The shapefile
    # cuts the gdb's names to 10 characters (MapUnitName -> MapUnitNam,
    # MapUnitAgeMin -> MapUnitA_1), so both spellings are listed and the gdb
    # wins on container rank. MapUnitDesc is empty in every bundle seen
    # (Nov 2026): the descriptions are in the report PDF (#6).
    # MapUnitAgeDisplay / MapUnitA_3 is left out: mostly sort numbers ('2').
    Family(
        name="mbmg",
        requires=(_MUP,),
        polygon=_MUP,
        polygon_columns=("MapUnitName", "MapUnitDesc", "MapUnitNam", "MapUnitDes"),
        unit_column="MapUnit",
        attribute_columns={
            "unit_code": "MapUnit",
            "name": ("MapUnitName", "MapUnitNam"),
            "age_text": ("MapUnitAgeMin", "MapUnitAgeMax", "MapUnitA_1", "MapUnitA_2"),
            "description": ("MapUnitDesc", "MapUnitDes"),  # Des: capped at 254
        },
        code_glyphs=GEOAGE_FONT_MAP,  # '*Ma', 'p_gg', 'J^ed'
    ),
    # Montana BMG pre-GeMS maps (#26): ArcInfo workspaces whose CONTACTS
    # coverage holds the geologic units, coded in MBMG_CODE, the code system
    # the report PDF uses (POLYCODE is the compiler's own and is blank on
    # some maps). GEOL_REGIONS also carries MBMG_CODE, but its polygons are
    # overlays (mines, clinker, alteration, shear zones), hence `container`.
    # Names and descriptions are in the PDF only.
    Family(
        name="mbmg_arcinfo",
        requires=(named(r"\w*polygons|pal"),),
        polygon=named(r"\w*polygons|pal"),
        container=named("contacts"),
        polygon_columns=("MBMG_CODE",),
        unit_column="MBMG_CODE",
        attribute_columns={"unit_code": "MBMG_CODE"},
        code_glyphs=MBMG_ARCINFO_GLYPHS,  # '&Ma', 'J@s', '^s'
    ),
    # Louisiana GS 24k quads: <Quad>_Surface_Geology[_z16].shp (some with
    # spaces), a GeMS-like shapefile export carrying the unit text (#22).
    Family(
        name="lgs",
        requires=(_LGS_SURFACE_GEOLOGY,),
        polygon=_LGS_SURFACE_GEOLOGY,
        polygon_columns=("Descr",),
        unit_column="MapUnit",
        attribute_columns={
            "unit_code": "MapUnit",
            "name": "Name",
            "full_name": "FullName",
            "age_text": "Age",
            "description": "Descr",  # capped at 254 in the shapefile
        },
    ),
    # South Dakota GS: <Quad>_Geology, or <Quad>_Geology_1 (an ArcGIS copy
    # suffix; Spearfish, Deadwood South and Pringle ship only that one).
    Family(
        name="sdgs",
        requires=(named(r"geology(?:_\d+)?"),),
        polygon=named(r"geology(?:_\d+)?"),
        polygon_columns=("Formation_Symbol",),
        unit_column="Formation_Symbol",
        attribute_columns={
            "unit_code": "Formation_Symbol",
            "name": "Formation_Name",
        },
    ),
    # DOGAMI legacy: map_polygons.
    Family(
        name="dogami_legacy",
        requires=(named("map_polygons"),),
        polygon=named("map_polygons"),
        polygon_columns=("UNIT",),
        unit_column="UNIT",
        attribute_columns={
            "unit_code": "UNIT",
            # Shapefile-truncated Formation_name / Member_name / Informal_name.
            "name": ("FORMATION_", "MEMBER_NAM", "INFORMAL_N"),
            "age_text": "STRATIGRAP",
            "description": "UNIT_DESCR",  # capped at 250 in the shapefile
        },
    ),
    # USGS legacy ARC/INFO: <name>_polygons with only PTYPE.
    Family(
        name="usgs_arcinfo",
        requires=(named(r"\w*polygons|pal"),),
        polygon=named(r"\w*polygons|pal"),
        polygon_columns=("PTYPE",),
        unit_column="PTYPE",
        # Code only: names and descriptions are in the pamphlet PDF.
        attribute_columns={"unit_code": "PTYPE"},
    ),
    # California Geological Survey: <area>_geo_poly with PTYPE, next to
    # geo_arc / str_point (RGM 1-4, the Geologic Map of California, SR 217;
    # USGS SCAMP-era exports share the layout). RGM and GMC describe their
    # units in a *_Description_of_Map_Units.xls sidecar; SR 217's geo_poly
    # carries the unit name. Naming the unit column matters: without one,
    # sidecar matching skips code columns with values over 32 characters,
    # and RGM-2 Oceanside's PTYPE holds 'area of acoustic anomaly, offshore'.
    Family(
        name="cgs_geo_poly",
        requires=(named("geo_poly"),),
        polygon=named("geo_poly"),
        polygon_columns=("PTYPE",),
        unit_column="PTYPE",
        attribute_columns={"unit_code": "PTYPE", "name": "name"},
    ),
    # Vermont GS town and quadrangle surficial maps, 2006-2020 anrmaps zips
    # (#30). The unit polygons are built from the contacts and named for
    # them (contacts, MonktonContacts, Contacts_Polygons, CabotContactPolys),
    # or SurficialUnits / SurficialGeologicMapUnits. Each release names the
    # unit column differently. Descriptions are cut at the DBF limit, and
    # some releases put only a unit name there ('thin till', 'lake
    # deposits, delta of glacial Lake Winooski'), some mix names and
    # descriptions; a short value that isn't 'name: text' is read as a name
    # (label_max_len). The full text is in the report PDF or the map
    # sheet's legend (vgs_legend.py).
    Family(
        name="vt_surficial",
        requires=(_VT_POLY,),
        polygon=_VT_POLY,
        polygon_columns=_VT_UNIT_COLUMNS,
        unit_column=_VT_UNIT_COLUMNS,
        attribute_columns={
            "unit_code": _VT_UNIT_COLUMNS,
            "name": ("UnitName", "Material", "Type"),
            "age_text": "Age",
            "description": ("Descriptio", "Descrip", "UnitDesc", "Unit_Desc"),
        },
        label_max_len=60,
    ),
    # USGS Quaternary Geologic Atlas of the United States (I-1420), 4° x 6°
    # sheets (#14): geopoly / geo_netpoly / geo_net_poly / geo_net_polygon
    # (or the geo_net coverage's PAL) with GEOCODE and the legend label in
    # MAPUNITS, MAP_UNITS, MAPUNIT or MAP_UNIT ("Loamy till", "CAROLINA
    # BAY--Shallow, oval ..."). The label is the unit's name; the description
    # is in the sheet's text-only PDF.
    Family(
        name="usgs_qga",
        requires=(named(r"geo_?(?:net_?)?(?:polygons?|polys?|p)|pal"),),
        polygon=named(r"geo_?(?:net_?)?(?:polygons?|polys?|p)|pal"),
        polygon_columns=("GEOCODE",),
        unit_column="GEOCODE",
        attribute_columns={
            "unit_code": "GEOCODE",
            # Regina (NM-13, the REG_P1 coverage) calls the label UNIT.
            "name": ("MAP*UNIT*", "UNIT"),
            "age_text": "AGE",
        },
    ),
    # USGS DS 424, the Geologic Map of North America (#14): Geologic_units
    # with UNIT_ABBREV (UNIT_ABBRE in the shapefile), 922 codes such as
    # 'uKvm' (Upper Cretaceous mafic volcanics; '*' marks an uncertain unit).
    # A symbol is its age and lithology, which are the polygon attributes.
    # The explanation sheet is a raster legend with no DMU text, so the rows
    # get the lithology as their name and no description.
    Family(
        name="usgs_gmna",
        requires=(named(r"geologic_units"),),
        polygon=named(r"geologic_units"),
        polygon_columns=("UNIT_ABBREV", "UNIT_ABBRE"),
        unit_column=("UNIT_ABBREV", "UNIT_ABBRE"),
        attribute_columns={
            "unit_code": "UNIT_ABBREV",
            "name": "LITHOLOGY",
            "age_text": ("MIN_AGE", "MAX_AGE"),
            "geomaterial": ("ROCKTYPE", "LITHOLOGY"),
        },
    ),
    # Florida Geological Survey statewide geology (FGS_PUBLIC/MapServer/6,
    # the Map Series 146 layer). It arrives as an ArcGIS export named
    # arcgis_layer.geojson, so it is known by its columns, not its name.
    # LITHOLOGY is a rock list ('Limestone, coquina, sand'), not a unit
    # description; descriptions are in Open-File Report 80 (#25).
    Family(
        name="fgs",
        requires=(),
        polygon=named(r".+"),
        polygon_columns=("GEOLOGICUNITCODE",),
        unit_column="GEOLOGICUNITCODE",
        attribute_columns={
            "unit_code": "GEOLOGICUNITCODE",
            "name": "GEOLOGICUNITNAME",
            "age_text": "GEOLOGICHISTORY",
            "geomaterial": "LITHOLOGY",
        },
    ),
    # South Carolina GS statewide geology (GeologicRegionsAGOL/FeatureServer/0,
    # "SC Geologic Map": the 1:1,000,000 units of GGMS-1, #31). Like fgs it
    # arrives as arcgis_layer.geojson and is known by its columns. SCGS named
    # them the other way round: `Name` holds the unit's abbreviation ('ho',
    # 'ghsh'), `Map_Unit` its name ('Holocene', 'Gold Hill/Silver Hill'). The
    # printed map has no unit symbols and no descriptions; `units_desc` is
    # the only description of these units SCGS publishes. unit_column is a
    # tuple so that 'Name' does not become a unit-column candidate for other
    # publishers' layers (tag_unit_columns.CROSSWALK_COLUMNS takes the string
    # ones).
    Family(
        name="scgs_general",
        requires=(),
        polygon=named(r".+"),
        polygon_columns=("units_desc",),
        unit_column=("Name",),
        attribute_columns={
            "unit_code": "Name",
            "name": "Map_Unit",
            "description": "units_desc",
        },
    ),
)

FAMILY_BY_NAME = {f.name: f for f in FAMILIES}


def crosswalk_rows() -> list[dict]:
    """The crosswalk as registry rows (issue #3's ``schema_crosswalk``):
    one ``(schema_family, source_table, source_column) -> canonical_column``
    per mapped column. ``source_table`` is the family's unit-table or polygon
    signature; ``description_source`` says which map_unit source it feeds."""
    rows = []
    for fam in FAMILIES:
        for kind, cols, sig, src in (
            ("unit_table", fam.columns, fam.unit_table, fam.description_source),
            ("polygon", fam.attribute_columns, fam.polygon, "attribute"),
        ):
            for canon, source in cols.items():
                for col in source if isinstance(source, tuple) else (source,):
                    rows.append(
                        {
                            "schema_family": fam.name,
                            "source_kind": kind,
                            "source_table": sig.pattern if sig is not None else None,
                            "source_column": col,
                            "canonical_column": canon,
                            "description_source": src,
                        }
                    )
    return rows


_CONTACTS = named("contactsandfaults")


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------

# Container kinds, best first. Shapefile DBF text is capped at 254 chars,
# so a geodatabase/GeoPackage beats the loose shapefile export.
CONTAINER_RANK = {"gdb": 5, "gpkg": 4, "pgeo": 4, "loose": 2, "e00": 1, "coverage": 1}

LOOSE_VECTOR_EXTS = {".shp", ".geojson", ".json", ".kml", ".tab"}


@dataclass
class Layer:
    path: Path  # what to hand pyogrio (gdb dir, .shp, .csv, ...)
    layer: str | None  # pyogrio layer name; None for single-layer files
    name: str  # name used for matching (layer name or file stem)
    geom_type: str | None  # None for non-spatial tables
    fields: tuple[str, ...] = ()
    feature_count: int = -1
    crs: str | None = None  # as read_info gives it; None: none stated (or not read)
    # (minx, miny, maxx, maxy) in the layer's own CRS, when the driver
    # knows it without a scan (gdb, shapefile); None otherwise.
    bounds: tuple[float, float, float, float] | None = None

    @property
    def is_table(self) -> bool:
        return self.geom_type is None

    @property
    def is_polygon(self) -> bool:
        g = (self.geom_type or "").lower()
        return "polygon" in g or "surface" in g

    def has_column(self, col: str) -> bool:
        return col.lower() in {f.lower() for f in self.fields}

    def label(self) -> str:
        return self.layer or self.path.name


@dataclass
class Group:
    kind: str  # key of CONTAINER_RANK
    path: Path  # gdb dir / gpkg file / loose root
    layers: list[Layer]
    origin: object = None  # caller's tag, e.g. the FileReference row it came from
    # Layers the container holds but GDAL can't read (SDC-compressed gdb tables).
    unreadable: tuple[str, ...] = ()


@dataclass
class Selection:
    group: Group
    family: Family | None
    polygon: Layer
    contacts: Layer | None
    unit_table: Layer | None
    # One layer per map unit (see unit_layers()): ``polygon`` then stands for
    # their union, and each (code, layer) is read with ``code`` as its unit.
    unit_layers: tuple[tuple[str, Layer], ...] = ()
    # The map's other plates, each from a container of its own (see
    # select()). This selection is the first plate.
    plates: tuple[Selection, ...] = ()
    # The family's table of the container's maps (``Family.map_table``).
    map_table: Layer | None = None
    # 'surficial' or 'bedrock' when the layer's or container's name says
    # which map this is (see :func:`name_theme`); None otherwise.
    theme: str | None = None
    # The package's map of the other theme over the same area (see
    # select()): a selection of its own, ingested as a dataset of its own.
    companions: tuple[Selection, ...] = ()

    @property
    def all_plates(self) -> tuple[Selection, ...]:
        return (self, *self.plates)

    @property
    def polygon_layer_names(self) -> set[str]:
        """``source_layer`` values of the map-unit features in the parquet."""
        names = {lyr.name for _, lyr in self.unit_layers} or {self.polygon.name}
        return names.union(*(p.polygon_layer_names for p in self.plates))

    def polygon_label(self) -> str:
        if self.plates:
            return " + ".join(
                f"{p.group.path.name}:{p.polygon.label()}" for p in self.all_plates
            )
        if self.unit_layers:
            return f"{UNIT_LAYERS_NAME} ({', '.join(lyr.label() for _, lyr in self.unit_layers)})"
        return self.polygon.label()


class UnsupportedFormat(Exception):
    """The archive holds data we know about but cannot read here."""


def is_file_gdb(p: Path) -> bool:
    """A real File GDB directory, not a folder that merely ends in '.gdb'.

    The PA Allentown release nests ``X.gdb/X.gdb/``; only the inner one holds
    ``*.gdbtable`` files.
    """
    return p.is_dir() and p.suffix.lower() == ".gdb" and any(p.glob("*.gdbtable"))


def _gdb_only(p: Path, root: Path, workdir: Path | None) -> Path:
    """A File GDB folder that also holds shapefiles opens as a shapefile
    folder: GDAL lists the shapefiles and none of the geodatabase (SDGS
    GQ250K-4 keeps its road shapefiles inside RapidCity_250k.gdb, next to
    RapidCity_Geology). Link the geodatabase's own files into a folder of
    their own, outside the archive, and read that instead."""
    if not any(p.glob("*.shp")):
        return p
    import tempfile

    base = (
        Path(workdir)
        if workdir is not None
        else Path(tempfile.mkdtemp(prefix="gdb_only_"))
    )
    out = base / "_gdb_only" / root.name / Path(*_rel_parts(p, root))  # one per archive
    if not out.exists():
        out.mkdir(parents=True)
        for f in p.iterdir():
            if f.is_file() and (
                f.name in ("gdb", "timestamps") or f.name.lower().startswith("a0")
            ):
                (out / f.name).symlink_to(f.resolve())
    log.info("%s holds shapefiles too; reading its geodatabase from %s", p.name, out)
    return out


def is_coverage(p: Path) -> bool:
    """ArcInfo binary coverage directory (AVCBin)."""
    return p.is_dir() and ((p / "arc.adf").exists() or (p / "pal.adf").exists())


def _rel_parts(p: Path, root: Path) -> tuple[str, ...]:
    try:
        return p.relative_to(root).parts
    except ValueError:
        return p.parts


def _in_basemap(p: Path, root: Path) -> bool:
    return any(is_basemap_name(Path(part).stem) for part in _rel_parts(p, root))


# Folders of vendor templates and worked examples shipped as documentation.
# Maryland GS's 2014 Clear Spring and Williamsport zips carry ESRI's Geologic
# Mapping Template, whose MountBakerExample/MountBaker.gdb (Washington State,
# 2,765 polygons) outranked the quadrangle's own gdb (#40). Only folders
# count: a data container named '..._template.gdb' is kept.
_TEMPLATE_DIR = re.compile(r"templates?(?![a-z])|examples?(?![a-z])", re.IGNORECASE)


def _in_template_dir(p: Path, root: Path) -> bool:
    return any(_TEMPLATE_DIR.search(part) for part in _rel_parts(p, root)[:-1])


def _geom(geom_type) -> str | None:
    return (
        None
        if geom_type is None or str(geom_type).lower() == "none"
        else str(geom_type)
    )


def _layer_info(
    path: Path, layer: str | None, name: str, geom_type, force_count: bool = False
) -> Layer:
    geom = _geom(geom_type)
    fields: tuple[str, ...] = ()
    count = -1
    crs = bounds = None
    try:
        info = pyogrio.read_info(path, layer=layer, force_feature_count=force_count)
        fields = tuple(str(f) for f in info["fields"])
        count = int(info["features"])
        crs = info.get("crs")
        bounds = _bounds(info)
    except Exception as e:  # unreadable layer: keep it, it just can't win on counts
        log.debug("read_info failed for %s:%s: %s", path, layer, e)
    return Layer(
        path=path,
        layer=layer,
        name=name,
        geom_type=geom,
        fields=fields,
        feature_count=count,
        crs=crs,
        bounds=bounds,
    )


def _bounds(info: dict) -> tuple[float, float, float, float] | None:
    """read_info's total_bounds, when it gives real ones."""
    b = info.get("total_bounds")
    if b is None:
        return None
    b = tuple(float(v) for v in b)
    if not all(math.isfinite(v) for v in b) or b[0] > b[2] or b[1] > b[3]:
        return None  # an empty layer's (inf, inf, -inf, -inf), or none known
    return b


def _multi_layer_group(kind: str, path: Path) -> Group:
    arcinfo = kind in ARCINFO_KINDS
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        layers = [
            # AVCE00 / AVCBin report no feature counts. Counting CNT is a plain scan.
            _layer_info(
                path,
                str(name),
                str(name),
                gt,
                force_count=arcinfo and str(name) == "CNT",
            )
            for name, gt in pyogrio.list_layers(path)
        ]
    sdc = [_SDC_WARNING.match(str(w.message)) for w in caught]
    unreadable = tuple(dict.fromkeys(m["layer"] for m in sdc if m))
    for w, m in zip(caught, sdc):
        if not m:  # pass the rest on as if never caught
            warnings.warn_explicit(
                w.message, w.category, w.filename, w.lineno, source=w.source
            )
    if unreadable:
        log.warning(
            "%s: GDAL cannot read %s (Esri Smart Data Compression, SDC); "
            "only its other layers are read",
            path.name,
            ", ".join(unreadable),
        )
    if arcinfo:
        _count_arcinfo_polygons(layers)
    if kind == "e00":
        _add_unbuilt_pal(path, layers)
    return Group(kind=kind, path=path, layers=layers, unreadable=unreadable)


# GDAL's OpenFileGDB driver can't read gdb tables stored with Esri Smart Data
# Compression (ArcGIS 9.x, ``aNNNNNNNN.gdbtable.sdc``). It leaves those layers
# out of the layer list and warns, once per open, "<layer> layer has a <path>
# file using Smart Data Compression (SDC) that is unhandled." USGS DS 425
# ships its polygons that way, so only its State_lines layer is listed (#94).
_SDC_WARNING = re.compile(r"(?P<layer>.+?) layer has a .* Smart Data Compression")


def _count_arcinfo_polygons(layers: list[Layer]) -> None:
    """Give an .e00's or a coverage's PAL layer a polygon count without
    reading PAL.

    Counting PAL through AVCE00 means building every polygon, which can take
    hours (#88). CNT holds one centroid per polygon, including the universe
    polygon (#1) that the driver leaves out of PAL. The count is what tells
    a coverage's shapefile export from another coverage's export that
    shares its items (MBMG 585: landslides.shp next to the contacts
    coverage, both coded POLYCODE / MBMG_CODE; see _export_of).
    """
    by_name = {lyr.layer: lyr for lyr in layers}
    pal, cnt = by_name.get("PAL"), by_name.get("CNT")
    if (
        pal is not None
        and pal.feature_count < 0
        and cnt is not None
        and cnt.feature_count > 0
    ):
        pal.feature_count = cnt.feature_count - 1


# What AVCE00 puts on every LAB feature; the rest is the label's PAT row.
_LAB_KEYS = {"valueid", "polyid"}


def _add_unbuilt_pal(path: Path, layers: list[Layer]) -> None:
    """Give an .e00 a PAL layer when it holds a polygon coverage exported
    without one.

    The PAL section is optional in an export. GSA's Hinkley Hills map ships
    fhrocks.e00 with the arcs (and their left / right polygon numbers), one
    label per polygon and the polygon attribute table, but no PAL, so GDAL
    lists no polygon layer and the map's only "polygons" were its scale
    bar's. e00_polygons rebuilds the polygons from ARC and LAB, which is how
    every .e00 PAL layer is read anyway (:func:`ingest_features.read_layer`),
    so the layer added here reads like any other.

    A point coverage also has labels with a .PAT row each. What tells the
    two apart is arcs that separate two different polygons.

    Without a PAL section AVCE00 gives the n-th label the n-th .PAT row. That
    is right for fhrocks.e00, whose table has one row per label, and one row
    off for a table that starts with the universe polygon (the only row with
    a negative AREA). Such an export is left alone.
    """
    by_name = {lyr.layer: lyr for lyr in layers}
    arc, lab = by_name.get("ARC"), by_name.get("LAB")
    if "PAL" in by_name or arc is None or lab is None:
        return
    items = tuple(f for f in lab.fields if f.lower() not in _LAB_KEYS)
    if not items or not {"LPOLY_", "RPOLY_"} <= set(arc.fields):
        return
    try:
        sides = pyogrio.read_dataframe(
            path, layer="ARC", columns=["LPOLY_", "RPOLY_"], read_geometry=False
        )
        pat = pyogrio.read_dataframe(
            path, layer="LAB", columns=[items[0]], read_geometry=False
        )
    except Exception as e:
        log.debug("cannot read the arcs or labels of %s: %s", path.name, e)
        return
    left, right = sides["LPOLY_"], sides["RPOLY_"]
    labels = len(pat)
    if not labels or not ((left != right) & ((left > 1) | (right > 1))).any():
        return
    if items[0].upper() == "AREA" and (pat[items[0]] < 0).any():
        log.warning(
            "%s has no PAL section and its .PAT starts with the universe polygon; "
            "its labels would get the wrong rows, so its polygons are not read",
            path.name,
        )
        return
    log.info(
        "%s has no PAL section; its %d labelled polygons are rebuilt from its arcs",
        path.name,
        labels,
    )
    layers.append(
        Layer(
            path=path,
            layer="PAL",
            name="PAL",
            geom_type="Polygon",
            fields=items,
            feature_count=labels,
            crs=arc.crs,
        )
    )


def _settle_mixed_geometry(path: Path, geom_type):
    """'MultiPolygon' for an 'Unknown'-typed layer that holds only polygons.

    GeoJSON has no layer geometry type, and an ArcGIS export writes Polygon
    for single-part features and MultiPolygon for the rest, so GDAL reports
    the layer as 'Unknown' and it would never be a map-unit candidate (#25).
    Any other mix is left as reported.
    """
    if str(geom_type or "").lower() != "unknown":
        return geom_type
    try:
        layer = pyogrio.list_layers(path)[0][0]
        name = str(layer).replace('"', '""')
        kinds = pyogrio.read_dataframe(
            path,
            read_geometry=False,
            sql=f'SELECT DISTINCT OGR_GEOMETRY FROM "{name}"',
            sql_dialect="OGRSQL",
        )["OGR_GEOMETRY"].dropna()
    except Exception as e:
        log.debug("geometry types of %s unreadable: %s", path, e)
        return geom_type
    if len(kinds) and all("POLYGON" in str(k).upper() for k in kinds):
        return "MultiPolygon"
    return geom_type


def _loose_group(root: Path, skip_dirs: list[Path]) -> Group | None:
    layers: list[Layer] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or any(d in p.parents for d in skip_dirs):
            continue
        if _in_basemap(p, root) or _in_template_dir(p, root):
            continue
        ext = p.suffix.lower()
        if ext in LOOSE_VECTOR_EXTS:
            try:
                info = pyogrio.read_info(p)
            except Exception as e:
                log.debug("unreadable %s: %s", p, e)
                continue
            geom_type = _settle_mixed_geometry(p, info.get("geometry_type"))
            layers.append(
                Layer(
                    path=p,
                    layer=None,
                    name=p.stem,
                    geom_type=_geom(geom_type),
                    fields=tuple(str(f) for f in info["fields"]),
                    feature_count=int(info["features"]),
                    crs=info.get("crs"),
                    bounds=_bounds(info),
                )
            )
        elif ext == ".csv":
            layers.append(
                Layer(
                    path=p,
                    layer=None,
                    name=p.stem,
                    geom_type=None,
                    fields=_csv_header(p),
                )
            )
        elif (
            ext == ".dbf"
            and not p.with_suffix(".shp").exists()
            and not p.with_suffix(".SHP").exists()
        ):
            layers.append(_layer_info(p, None, p.stem, None))
    return Group(kind="loose", path=root, layers=layers) if layers else None


def _csv_header(p: Path) -> tuple[str, ...]:
    """Column names from the first line that looks like a header (>1 column)."""
    try:
        for i, row in enumerate(iter_csv_rows(p, max_bytes=CSV_SNIFF_BYTES)):
            if i >= 10:
                break
            cols = [c.strip() for c in row]
            if sum(1 for c in cols if c) > 1:
                return tuple(cols)
    except (OSError, csv.Error) as e:  # unreadable header: the table just has no fields
        log.debug("cannot read the header of %s: %s", p, e)
    return ()


# Delimiters seen in CSV exports, the default first: UGS M-298DM's lookup
# table is '|'-delimited.
CSV_DELIMITERS = (",", "|", "\t", ";")
CSV_SNIFF_BYTES = 64 * 1024


def csv_delimiter(sample: str) -> str:
    """The delimiter that splits the most of the sample's first lines into
    the same number (>1) of fields. ',' wins ties, and when none does."""
    lines = [ln for ln in sample.splitlines()[:20] if ln.strip()]
    best, top = CSV_DELIMITERS[0], (0, 0)
    for d in CSV_DELIMITERS:
        try:
            widths = collections.Counter(len(r) for r in csv.reader(lines, delimiter=d))
        except csv.Error:
            continue
        widths.pop(1, None)
        if widths:
            width, n = widths.most_common(1)[0]
            if (n, width) > top:
                best, top = d, (n, width)
    return best


def _decode(raw: bytes, final: bool = True) -> str:
    """UTF-8 (BOM optional), else cp1252. ``final=False``: ``raw`` is only
    the start of a file, so a character cut at its end is dropped."""
    try:
        return codecs.getincrementaldecoder("utf-8-sig")().decode(raw, final=final)
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("cp1252")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


def iter_csv_rows(p: Path, max_bytes: int | None = None):
    """Rows of a CSV file as lists of strings.

    Any line ending works, bare CR included (UGS OFR-698DR, saved on a Mac),
    and the delimiter comes from :func:`csv_delimiter`. Text is UTF-8, else
    cp1252. With ``max_bytes`` only the start of the file is read, so the
    last row may be cut short.
    """
    with open(p, "rb") as fh:
        text = _decode(
            fh.read() if max_bytes is None else fh.read(max_bytes),
            final=max_bytes is None,
        )
    yield from csv.reader(
        io.StringIO(text, newline=""), delimiter=csv_delimiter(text[:CSV_SNIFF_BYTES])
    )


def inventory(root: Path, workdir: Path | None = None) -> list[Group]:
    """Inventory every readable container under an expanded archive root.

    Basemap geodatabases/folders (``VECTOR_*``, ``*basemap*``, ``topo``,
    ``hillshade``) are dropped here, and so is anything under a template or
    example folder (ESRI's Geologic Mapping Template and its Mount Baker
    example, shipped as documentation). Personal geodatabases (.mdb) need a GDAL
    with the PGeo driver; if none is available they are converted with a
    system ``ogr2ogr`` into ``workdir``, else :class:`UnsupportedFormat` is
    raised when nothing else in the archive is readable.
    """
    root = Path(root)
    if root.is_file():
        ext = root.suffix.lower()
        if ext == ".gpkg":
            return [_multi_layer_group("gpkg", root)]
        if ext == ".e00":
            return [_multi_layer_group("e00", root)]
        if ext in (".mdb", ".accdb"):
            # A personal geodatabase downloaded on its own, not in an archive
            # (USGS OF 2009-1149 RoanokeRapidsNC.mdb).
            g = _open_pgeo(root, workdir or root.parent)
            if g is None:
                raise UnsupportedFormat(
                    "ESRI personal geodatabase needs GDAL with the PGeo driver "
                    f"(not in the pyogrio wheel; install system GDAL/ogr2ogr): {root.name}"
                )
            return [g]
        if ext in LOOSE_VECTOR_EXTS:
            g = _loose_group(root.parent, [])
            return (
                [
                    Group(
                        "loose",
                        root.parent,
                        [lyr for lyr in g.layers if lyr.path == root],
                    )
                ]
                if g
                else []
            )
        return []

    if is_file_gdb(root):
        return [_multi_layer_group("gdb", _gdb_only(root, root.parent, workdir))]
    if is_coverage(root):
        return [_multi_layer_group("coverage", root)]

    groups: list[Group] = []
    container_dirs: list[Path] = []
    unsupported: list[str] = []

    for p in sorted(root.rglob("*")):
        if any(d in p.parents for d in container_dirs):
            continue
        ext = p.suffix.lower()
        if _in_template_dir(p, root) and (
            is_file_gdb(p)
            or is_coverage(p)
            or (p.is_file() and ext in (".gpkg", ".e00", ".mdb", ".accdb"))
        ):
            if p.is_dir():
                container_dirs.append(p)
            log.info("skipping %s: in a template/example folder", p.relative_to(root))
            continue
        if is_file_gdb(p) or is_coverage(p):
            container_dirs.append(p)
            if _in_basemap(p, root):
                log.info("skipping basemap container %s", p.name)
                continue
            kind = "gdb" if ext == ".gdb" else "coverage"
            try:
                groups.append(
                    _multi_layer_group(
                        kind, _gdb_only(p, root, workdir) if kind == "gdb" else p
                    )
                )
            except Exception as e:
                log.warning("cannot open %s: %s", p, e)
        elif p.is_file() and ext in (".gpkg", ".e00") and not _in_basemap(p, root):
            try:
                groups.append(_multi_layer_group(ext[1:], p))
            except Exception as e:
                log.warning("cannot open %s: %s", p, e)
        elif p.is_file() and ext in (".mdb", ".accdb") and not _in_basemap(p, root):
            g = _open_pgeo(p, workdir or p.parent)
            if g is None:
                unsupported.append(p.name)
            else:
                groups.append(g)

    loose = _loose_group(root, container_dirs)
    if loose:
        groups.append(loose)

    if not groups and unsupported:
        raise UnsupportedFormat(
            "ESRI personal geodatabase needs GDAL with the PGeo driver "
            f"(not in the pyogrio wheel; install system GDAL/ogr2ogr): {', '.join(unsupported)}"
        )
    return groups


def _first_error(res) -> str:
    """The first ERROR line of a GDAL run's stderr: the cause. The lines
    after it are what failed because of it. A crash prints none."""
    lines = [ln for ln in res.stderr.splitlines() if ln.startswith("ERROR")]
    return (
        lines[0][:500] if lines else f"exit status {res.returncode}, no error printed"
    )


def _open_pgeo(mdb: Path, workdir: Path) -> Group | None:
    import shutil
    import subprocess

    if "PGeo" in pyogrio.list_drivers():
        return _multi_layer_group("pgeo", mdb)
    ogr2ogr = shutil.which("ogr2ogr")
    if not ogr2ogr:
        log.warning("no PGeo driver and no ogr2ogr; cannot read %s", mdb.name)
        return None
    # A directory per conversion: CGS ArcReader packages ship several
    # Elizabeth.mdb (data/cw00, cw10, cw20); one shared output name let the
    # hillshade copy overwrite the geology copy after it was inventoried (#20).
    import tempfile

    Path(workdir).mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="pgeo_", dir=workdir)) / (
        mdb.stem + "_pgeo.gpkg"
    )
    # Argument list, no shell: archive member names are untrusted.
    # A layer whose OBJECTID repeats (GSA DMCH020_data.mdb's LavaRoads) can't
    # keep it as the GeoPackage key, and ogr2ogr then drops every layer, not
    # just that one. The second try lets GeoPackage number the features and
    # keeps OBJECTID as an ordinary column.
    for extra in ((), ("-unsetFid",)):
        out.unlink(missing_ok=True)
        res = subprocess.run(
            [ogr2ogr, "-f", "GPKG", *extra, str(out), str(mdb)],
            capture_output=True,
            text=True,
            timeout=600,
        )
        if res.returncode == 0 and out.exists():
            break
        log.warning(
            "ogr2ogr PGeo conversion failed for %s%s: %s",
            mdb.name,
            f" ({' '.join(extra)})" if extra else "",
            _first_error(res),
        )
    else:
        # ogr2ogr can also crash on one layer (a segfault in GSA
        # DMCH019_data.mdb, 118 layers), taking the rest with it.
        if not _convert_pgeo_layers(ogr2ogr, mdb, out):
            return None
    g = _multi_layer_group("pgeo", out)
    return g


_OGRINFO_LAYER = re.compile(r"^\d+: (?P<name>.+?)(?: \([^()]*\))?$")


def _convert_pgeo_layers(ogr2ogr: str, mdb: Path, out: Path) -> bool:
    """Convert ``mdb`` to GeoPackage ``out`` one layer per ogr2ogr run, so a
    layer that fails is the only one lost. True when any layer was written."""
    import shutil
    import subprocess

    ogrinfo = shutil.which("ogrinfo")
    if not ogrinfo:
        return False
    listing = subprocess.run(
        [ogrinfo, "-q", str(mdb)], capture_output=True, text=True, timeout=600
    )
    names = [
        m["name"] for m in map(_OGRINFO_LAYER.match, listing.stdout.splitlines()) if m
    ]
    out.unlink(missing_ok=True)
    lost = []
    for name in names:
        update = ("-update",) if out.exists() else ()
        try:
            res = subprocess.run(
                [ogr2ogr, "-f", "GPKG", "-unsetFid", *update, str(out), str(mdb), name],
                capture_output=True,
                text=True,
                timeout=600,
            )
            failed = res.returncode != 0
        except subprocess.TimeoutExpired:
            failed = True
        if failed:
            lost.append(name)
    if lost:
        log.warning(
            "%s: converted layer by layer; ogr2ogr failed on %d of %d layers (%s)",
            mdb.name,
            len(lost),
            len(names),
            ", ".join(lost[:10]) + (", ..." if len(lost) > 10 else ""),
        )
    return out.exists() and len(lost) < len(names)


# ---------------------------------------------------------------------------
# Detection and selection
# ---------------------------------------------------------------------------


def _matching(layers: list[Layer], pat: re.Pattern) -> list[Layer]:
    return [lyr for lyr in layers if pat.match(normalize_name(lyr.name))]


def _nesting(lyr: Layer) -> int:
    """How many nested archives deep the layer sits (the ingester expands
    a nested ``foo.zip`` to ``foo_unz/``)."""
    return sum(1 for part in lyr.path.parts if part.endswith("_unz"))


def _rank_match(lyr: Layer, pat: re.Pattern) -> tuple:
    """Prefer the archive's own layer over one from an archive nested in it,
    then the plain name, then GM_ prefix, then non-auxiliary, then most
    features. VGS's Calais zip (#30) packs the Proctor quad's release
    inside it; its plain-named SurficialGeologicMapUnits must not beat the
    town's own CalaisContactPolygons."""
    n = normalize_name(lyr.name)
    m = pat.match(n)
    exact = bool(m) and m.group("prefix") is None
    return (
        -_nesting(lyr),
        exact,
        n.startswith("gm_"),
        not is_auxiliary_layer(lyr.name),
        lyr.feature_count,
    )


def _best(layers: list[Layer], pat: re.Pattern) -> Layer | None:
    hits = _matching(layers, pat)
    return max(hits, key=lambda lyr: _rank_match(lyr, pat)) if hits else None


def _family_polygons(group: Group) -> list[Layer]:
    """Polygon layers a family's polygon pattern may pick. Never a reference
    layer: SDGS cross sections ('Spearfish_Cross_Section_AA_Geology') match
    the '<Quad>_Geology' signature too."""
    return [
        lyr
        for lyr in group.layers
        if lyr.is_polygon and not is_reference_name(_hint_name(group, lyr))
    ]


def detect_family(group: Group) -> Family | None:
    if _is_reference_container(group):
        return None
    polys = _family_polygons(group)
    for fam in FAMILIES:
        if fam.container is not None and (
            group.kind == "loose"
            or not fam.container.match(normalize_name(group.path.stem))
        ):
            continue
        if not all(_matching(group.layers, pat) for pat in fam.requires):
            continue
        poly = _best(polys, fam.polygon)
        if poly is None:
            continue
        if not _has_polygon_columns(fam, poly):
            continue
        if (
            fam.unit_table is not None
            and _best([lyr for lyr in group.layers if lyr.is_table], fam.unit_table)
            is None
        ):
            continue
        return fam
    return None


def _hint_name(group: Group, layer: Layer) -> str:
    """Name to match hints against. E00 and coverage layers are generic
    (ARC, PAL, LAB); the file or coverage name says what they hold."""
    if group.kind in ARCINFO_KINDS:
        return f"{group.path.stem}_{layer.name}"
    return layer.name


def _is_reference_container(group: Group) -> bool:
    """A gdb / e00 / coverage of reference data (xsec_model.gdb, qdi_points.gdb, pls.e00)."""
    return group.kind != "loose" and bool(_REFERENCE.search(_tokens(group.path.stem)))


def _fallback_polygons(group: Group) -> list[tuple[int, Layer]]:
    """The map-unit polygon candidates of a group with no detected family,
    each with its name hint. Point and line layers never qualify: a group
    without a polygon layer has no map-unit layer."""
    if _is_reference_container(group):
        return []
    cands = []
    for lyr in group.layers:
        name = _hint_name(group, lyr)
        if (
            not lyr.is_polygon
            or lyr.feature_count == 0
            or is_auxiliary_layer(lyr.name)
            or is_basemap_name(lyr.name)
            or is_reference_name(name)
        ):
            continue
        cands.append((name_hint(name), lyr))
    return cands


def _fallback_polygon(group: Group) -> tuple[int, Layer] | None:
    """Best map-unit polygon layer of a group with no detected family, with
    its name hint."""
    return max(
        _fallback_polygons(group),
        key=lambda c: (c[0], c[1].feature_count),
        default=None,
    )


def _container_theme(group: Group) -> str | None:
    """The theme the group's container or its folder is named for (CGS
    OF-22-13D: OF_22_13D_Delta_Bedrock.gdb), when they name just one."""
    found = {name_theme(n) for n in (group.path.stem, group.path.parent.name) if n} - {
        None
    }
    return found.pop() if len(found) == 1 else None


def _layer_theme(group: Group, layer: Layer) -> str | None:
    """The theme of a layer of a group with no family: its own name's, else
    its container's. A loose group's container is the archive itself."""
    if _DERIVED.search(_tokens(_hint_name(group, layer))):
        return None
    theme = name_theme(_hint_name(group, layer))
    if theme is None and group.kind != "loose":
        theme = _container_theme(group)
    return theme


def _themed_polygons(group: Group) -> dict[str, tuple[int, Layer]]:
    """The best geology layer of each theme in a group with no family, with
    its name hint. Only layers named as geology (hint 2 or more) count."""
    out: dict[str, tuple[int, Layer]] = {}
    for hint, lyr in _fallback_polygons(group):
        theme = _layer_theme(group, lyr)
        if theme is None or hint < 2:
            continue
        if theme not in out or (hint, lyr.feature_count) > (
            out[theme][0],
            out[theme][1].feature_count,
        ):
            out[theme] = (hint, lyr)
    return out


# ---------------------------------------------------------------------------
# One layer per map unit
# ---------------------------------------------------------------------------
#
# Oklahoma GS OGQ releases (2001-2008) ship one polygon layer per map unit,
# with no unit attribute: the unit symbol is the layer's name (Qal.shp,
# Qtg1.shp, Pgr_polygon.shp, af.shp; the same inside OGQ-83's .mdb). Their
# point and line layers sit beside them (Petroleum_Well, Unit_Contact, Fault).
# Such a group is read as one map-unit layer, each layer's features taking
# its name as their unit code (#24).

# Column the unit code is written to, and the name the merged layer goes by.
UNIT_LAYER_COLUMN = "MapUnit"
UNIT_LAYERS_NAME = "unit_layers"
# Fewer than this many layers named like capitalised symbols is not a
# per-unit group.
MIN_UNIT_LAYERS = 3
# A per-unit layer has no unit attribute: at most this many fields beyond
# id, area and length ones (OGQ-61's Pcb_polygon has 'test' and 'test2').
MAX_UNIT_LAYER_FIELDS = 2

_UNIT_LAYER_SUFFIX = re.compile(r"_poly(?:gons?|s)?$", re.IGNORECASE)
# A map-unit symbol: age capitals then lowercase (Qal, Qtg1, COag, TRc,
# Water), or a short all-lowercase one (af).
_CAPITAL_CODE = re.compile(r"^[A-Z]{1,3}[a-z][a-z0-9]{0,5}$")
_LOWER_CODE = re.compile(r"^[a-z]{1,4}\d?$")
# Words that fit the symbol shape but name map features, frames or file
# kinds, not units. Point and line layers never count, so only polygon
# features matter here. 'Water' is a unit: GeMS maps water as one.
_NOT_UNIT_WORDS = frozenset(
    """
    area areas border bound clip dam dams dump dumps extent frame grid lake
    lakes levee map maps mask mine mines pit pits poly polys polygon pond
    ponds quad quads quarry road roads sheet sink sinks slide spoil
    pal pat lab arc cnt tic bnd aat txt
""".split()
)
_ID_FIELD = re.compile(
    r"^(?:fid|id|objectid\w*|cnt_id|shape_\w+|area|perimeter|len|length|acres|hectares|count)$",
    re.IGNORECASE,
)


def unit_layer_code(name: str) -> str | None:
    """The unit symbol a per-unit layer is named for, or None:
    'Qal' -> 'Qal', 'Pgr_polygon' -> 'Pgr', 'Water' -> 'Water', 'af' -> 'af';
    'Petroleum_Well', 'Map_Extent', 'Tailings', 'Quarry' -> None."""
    code = _UNIT_LAYER_SUFFIX.sub("", name)
    if (
        not (_CAPITAL_CODE.match(code) or _LOWER_CODE.match(code))
        or code.lower() in _NOT_UNIT_WORDS
    ):
        return None
    return code


def _attribute_poor(layer: Layer) -> bool:
    return (
        sum(1 for f in layer.fields if not _ID_FIELD.match(f)) <= MAX_UNIT_LAYER_FIELDS
    )


def unit_layers(group: Group) -> list[tuple[str, Layer]]:
    """``(code, layer)`` for each layer of a group that holds one polygon
    layer per map unit, or [] when the group is not laid out that way.

    It is when, of its polygon layers:

    * more than half are named like unit symbols (:func:`unit_layer_code`),
      and at least :data:`MIN_UNIT_LAYERS` of those like capitalised ones
      (Qal, Pgr). All-lowercase names (af) only join such a group: Minnesota
      GS names its layers in lowercase abbreviations (qspg, papg, ocpg);
    * every one named like a symbol has no attributes to speak of (at most
      :data:`MAX_UNIT_LAYER_FIELDS` beyond id, area and length ones);
    * none is named like a geologic map (a name hint of 2 or more): that
      one is the map-unit layer.

    Point, line, empty, auxiliary, basemap and reference layers are left
    out, and so are polygon layers named for something else (Map_Extent,
    Large_Collapse, Tailings).
    """
    if group.kind in ARCINFO_KINDS or _is_reference_container(group):
        return []
    polys = [
        lyr
        for lyr in group.layers
        if lyr.is_polygon
        and lyr.feature_count != 0
        and not is_auxiliary_layer(lyr.name)
        and not is_basemap_name(lyr.name)
        and not is_reference_name(lyr.name)
    ]
    if any(name_hint(lyr.name) >= 2 for lyr in polys):
        return []
    coded = [(code, lyr) for lyr in polys if (code := unit_layer_code(lyr.name))]
    capital = sum(1 for code, _ in coded if _CAPITAL_CODE.match(code))
    if capital < MIN_UNIT_LAYERS or len(coded) * 2 <= len(polys):
        return []
    if not all(_attribute_poor(lyr) for _, lyr in coded):
        return []
    return coded


def _unit_layers_polygon(group: Group, members: list[tuple[str, Layer]]) -> Layer:
    """A stand-in Layer for the union of a group's per-unit layers."""
    fields = dict.fromkeys(
        [UNIT_LAYER_COLUMN] + [f for _, lyr in members for f in lyr.fields]
    )
    return Layer(
        path=group.path,
        layer=None,
        name=UNIT_LAYERS_NAME,
        geom_type="Polygon",
        fields=tuple(fields),
        feature_count=sum(max(lyr.feature_count, 0) for _, lyr in members),
    )


# ArcInfo's own formats: an export (.e00) file or a binary coverage.
ARCINFO_KINDS = ("e00", "coverage")


def _dbf_name(item: str) -> str:
    """An ArcInfo item name as a shapefile export writes it: 'LIQ-SOURCE' -> 'liq_source'."""
    return re.sub(r"[^0-9a-z_]", "_", item.lower())[:10]


def _pat_items(pal: Layer) -> set[str]:
    """The items a coverage's polygon attribute table adds, export-named.

    Leaves out what AVCE00 adds (ArcIds) and what every PAT has (AREA,
    PERIMETER, <COVER>#, <COVER>-ID). An export renames the cover-named ones
    after itself (NEWB100K# -> GEOLOGY_).
    """
    fields = [f.lower() for f in pal.fields]
    covers = {f[:-1] for f in fields if f.endswith("#")}
    skip = (
        {"arcids", "area", "perimeter"}
        | {c + "#" for c in covers}
        | {c + "-id" for c in covers}
    )
    return {_dbf_name(f) for f in fields if f not in skip}


def _export_of(pal: Layer, group: Group) -> Layer | None:
    """The layer in ``group`` that is a copy of ArcInfo polygon layer ``pal``.

    A shapefile or geodatabase export of the same coverage: a polygon layer
    that has every PAT item and, when ``pal``'s count is known, the same
    number of polygons. When ``pal`` states a CRS, the copy must too.
    Exports often ship without a .prj (OF 06-1037's sfq2py.shp), and the
    coverage's own projection beats recovering one from metadata.
    """
    items = _pat_items(pal)
    if not items:
        return None
    hits = [
        lyr
        for lyr in group.layers
        if lyr.is_polygon
        and not is_auxiliary_layer(lyr.name)
        and not is_basemap_name(lyr.name)
        and items <= {_dbf_name(f) for f in lyr.fields}
        and (pal.feature_count < 0 or lyr.feature_count == pal.feature_count)
        and (lyr.crs or not pal.crs)
    ]
    return max(hits, key=lambda lyr: lyr.feature_count, default=None)


def _has_polygon_columns(fam: Family, layer: Layer) -> bool:
    return not fam.polygon_columns or any(
        layer.has_column(c) for c in fam.polygon_columns
    )


def _contacts(g: Group, with_contacts: bool) -> Layer | None:
    if not with_contacts:
        return None
    return _best(
        [lyr for lyr in g.layers if lyr.geom_type and not lyr.is_polygon], _CONTACTS
    )


# ---------------------------------------------------------------------------
# Map plates
# ---------------------------------------------------------------------------
#
# Some publications ship each plate of a map as a package of its own, and
# each package is a complete map: its own gdb, MapUnitPolys and DMU. NMBGMR
# GM-36 is RoughandReadyHills_GM-36.mpk and SleepingLadyHills_GM-36.mpk,
# two 7.5' quadrangles stacked north and south (#133). The plates are read
# together as one map. A copy of a plate is not another plate: NMBGMR ships
# one gdb as both .mpk and -gdb.zip, and each .mpk holds it twice (v10/ and
# v105/). Copies cover the same ground, while plates sit side by side.

# Plates may overlap by this share of the smaller one's extent. A 7.5'
# quadrangle's bbox in UTM, taken back to degrees, reaches into its
# neighbour's (3% for GM-44's two quads). A copy, a revision of the same
# map or an inset of it overlaps all of it.
MAX_PLATE_OVERLAP = 0.25


def layer_extent(
    layer: Layer, scan: bool = True
) -> tuple[float, float, float, float] | None:
    """The layer's bbox in EPSG:4326, or None when its bounds or CRS are unknown.

    Bounds the inventory didn't get cheaply are read with a scan when
    ``scan`` is set. Don't scan an ArcInfo PAL layer: AVCE00 builds every
    polygon to do it (#88). See :func:`_polygon_extent`.
    """
    b = layer.bounds
    if b is None and scan:
        try:
            b = _bounds(
                pyogrio.read_info(
                    layer.path, layer=layer.layer, force_total_bounds=True
                )
            )
        except Exception as e:
            log.debug("no bounds for %s: %s", layer.label(), e)
    if b is None or not layer.crs:
        return None
    try:
        out = Transformer.from_crs(
            CRS.from_user_input(layer.crs), 4326, always_xy=True
        ).transform_bounds(*b, densify_pts=21)
    except Exception as e:
        log.debug("cannot take the bounds of %s to EPSG:4326: %s", layer.label(), e)
        return None
    return tuple(out) if all(math.isfinite(v) for v in out) else None


def _polygon_extent(s: Selection) -> tuple[float, float, float, float] | None:
    """The extent of a selection's polygon layer. An ArcInfo coverage's
    polygons are bounded by its arcs, and AVCE00 reads ARC in seconds where
    it takes hours to bound PAL (#88)."""
    layer = s.polygon
    if s.group.kind in ARCINFO_KINDS:
        layer = next((lyr for lyr in s.group.layers if lyr.layer == "ARC"), None)
    return layer_extent(layer) if layer is not None else None


def bbox_overlap(a: tuple, b: tuple) -> float:
    """Share of the smaller of two (minx, miny, maxx, maxy) boxes that both cover."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return 1.0 if smaller <= 0 else w * h / smaller


# A plate lies near the map's other plates: no farther from the nearest of
# them than this many times the larger one's size (width or height). AZGS's
# Agua Caliente, Baragan and Turtleback areas are half of that apart.
# ISGS's rome-sg.zip also bundles IGQPrairietownSG.zip, another quadrangle
# 15 times that away; it is not a plate of the Rome map.
MAX_PLATE_GAP = 1.0


def bbox_gap(a: tuple, b: tuple) -> float:
    """How far apart two boxes are, along x or y, whichever is more (0 if they meet)."""
    return max(0.0, a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def _near(a: tuple, b: tuple) -> bool:
    size = max(a[2] - a[0], a[3] - a[1], b[2] - b[0], b[3] - b[1])
    return bbox_gap(a, b) <= MAX_PLATE_GAP * size


def _reads_alike(a: Family, b: Family) -> bool:
    """Whether a plate of family ``b`` can join a map of family ``a``: the
    same family, or two that name the polygon layer and the unit table alike
    (GeMS, NCGMP09, partial GeMS). NMBGMR's two copies of OFGM-278 are
    detected as gems in the -gdb.zip and as gems_partial in the .mpk."""
    return a.name == b.name or (
        a.unit_table is not None
        and b.unit_table is not None
        and a.polygon.pattern == b.polygon.pattern
        and a.unit_table.pattern == b.unit_table.pattern
        and a.description_source == b.description_source
    )


def _fmt_extent(e) -> str:
    return "unknown" if e is None else "(" + ", ".join(f"{v:.4f}" for v in e) + ")"


def _plates(first: Selection, others: list[Selection]) -> tuple[Selection, ...]:
    """The selections in ``others`` that are more plates of ``first``'s map.

    Only a selection with a detected family is a plate. It must also come
    from a container of its own, read like ``first`` (:func:`_reads_alike`),
    have ``first``'s unit column, and have an extent (EPSG:4326) that
    overlaps no plate already taken by more than :data:`MAX_PLATE_OVERLAP`.
    ``others`` is best first, so of several copies of a plate the best
    one is taken. Last, the plates must link up with ``first`` through
    neighbours no more than :data:`MAX_PLATE_GAP` apart.

    Family selections that are not taken are logged with their extents:
    copies of a plate at DEBUG, and the rest at INFO. A layer that doesn't
    overlap the map but isn't taken is a plate this rule misses, or
    another map shipped with this one.
    """
    if first.family is None:
        return ()
    extents: dict[int, tuple | None] = {}

    def extent(s: Selection):
        if id(s.polygon) not in extents:
            extents[id(s.polygon)] = _polygon_extent(s)
        return extents[id(s.polygon)]

    def where(s: Selection) -> str:
        return (
            f"{s.family.name} {s.group.path.name}:{s.polygon.label()} "
            f"({s.polygon.feature_count} polygons, extent {_fmt_extent(extent(s))})"
        )

    first_col = first.family.unit_column_in(first.polygon.fields)
    plates = [first]
    for s in others:
        if s.family is None or any(s.group is p.group for p in plates):
            continue
        ext, problem, copy = extent(s), None, False
        if not _reads_alike(first.family, s.family):
            problem = f"not read like {first.family.name}"
        elif (
            first_col
            and (s.family.unit_column_in(s.polygon.fields) or "").lower()
            != first_col.lower()
        ):
            problem = f"no {first_col} column"
        elif ext is None or any(extent(p) is None for p in plates):
            problem = "extent unknown"
        else:
            hit = next(
                (p for p in plates if bbox_overlap(ext, extent(p)) > MAX_PLATE_OVERLAP),
                None,
            )
            if hit is not None:
                copy = True
                problem = (
                    f"covers {bbox_overlap(ext, extent(hit)):.0%} of "
                    f"{hit.group.path.name}:{hit.polygon.label()}"
                )
        if problem is None:
            plates.append(s)
        else:
            (log.debug if copy else log.info)("passed over %s: %s", where(s), problem)

    linked, todo, rest = [first], [first], plates[1:]
    while todo:
        p = todo.pop()
        near = [s for s in rest if _near(extent(s), extent(p))]
        rest = [s for s in rest if not any(s is n for n in near)]
        linked += near
        todo += near
    for s in rest:
        log.info("passed over %s: far from the map's other plates", where(s))
    taken = [s for s in plates[1:] if any(s is t for t in linked)]
    for s in taken:
        log.info("%s is another plate of the map; reading it too", where(s))
    return tuple(taken)


# download_worker stores every ArcGIS layer and table export under this stem.
LAYER_EXPORT_STEM = "arcgis_layer"


def _is_layer_export(layer: Layer) -> bool:
    return layer.path.stem == LAYER_EXPORT_STEM and layer.path.suffix == ".geojson"


def with_export_unit_table(sel: Selection, groups: list[Group]) -> Selection:
    """``sel`` with the DMU table its feature service publishes beside it.

    A GeMS / NCGMP09 feature service holds MapUnitPolys and
    DescriptionOfMapUnits as a layer and a table, and download_worker
    exports each to a file of its own, all named ``arcgis_layer.geojson``:
    no group holds both, and no name says which is which (KGS's
    ``statewide_geology`` service, #32). So they are known by their columns:
    polygons with ``MapUnit`` and no family, and, among ``groups`` (the
    other exports of the same service), a geometry-less export with
    ``MapUnit`` and ``Description``. The selection then reads as
    ``gems_partial``. Without such a table ``sel`` is returned unchanged.
    """
    fam = FAMILY_BY_NAME["gems_partial"]
    if (
        sel.family is not None
        or sel.unit_layers
        or not _is_layer_export(sel.polygon)
        or fam.unit_column_in(sel.polygon.fields) is None
    ):
        return sel
    tables = [
        lyr
        for g in groups
        if g is not sel.group
        for lyr in g.layers
        # A table export has null geometries: GDAL types it 'Unknown'.
        if _is_layer_export(lyr)
        and str(lyr.geom_type or "unknown").lower() == "unknown"
        and lyr.has_column(fam.columns["unit_code"])
        and lyr.has_column(fam.columns["description"])
    ]
    if not tables:
        return sel
    table = max(tables, key=lambda lyr: lyr.feature_count)
    log.info(
        "%s: unit table from the service's export %s",
        sel.group.path.name,
        table.path.parent.name,
    )
    return replace(sel, family=fam, unit_table=table)


def _surficial_container(group: Group) -> int:
    """1 if the group's container (or its folder) is named as surficial
    geology. A 30' x 60' compilation can ship one GeMS gdb per map, over the
    same area (CGS OF-22-13D: *_Delta_Bedrock.gdb, *_Delta_Surficial.gdb).
    The surficial one is the record's own dataset, as with the name hints,
    and the bedrock one its companion. Without this the polygon count
    decided, so Montrose's bedrock map beat its surficial one while Delta's
    went the other way."""
    return int(
        any(
            _SURFICIAL_HINT.search(_tokens(n))
            for n in (group.path.stem, group.path.parent.name)
            if n
        )
    )


def _same_area(a: Selection, b: Selection) -> bool:
    """Whether two selections map the same area: a plate of one overlaps a
    plate of the other by more than :data:`MAX_PLATE_OVERLAP` (EPSG:4326).
    When an extent is unknown (an .e00 with no CRS), they must be layers of
    one group or containers in one folder (MGS sgpg.e00 beside bgpg.e00)."""
    ea = [_polygon_extent(p) for p in a.all_plates]
    eb = [_polygon_extent(p) for p in b.all_plates]
    if None not in ea and None not in eb:
        return any(bbox_overlap(x, y) > MAX_PLATE_OVERLAP for x in ea for y in eb)
    return a.group is b.group or a.group.path.parent == b.group.path.parent


_OTHER_THEME = {"surficial": "bedrock", "bedrock": "surficial"}


def _companion(
    best: Selection, others: list[tuple[tuple, Selection]]
) -> Selection | None:
    """The package's map of the other theme, when ``best`` is named for one.

    A County Atlas Part A ships its surficial and its bedrock geology
    (sgpg.shp beside bgpg.shp, Surficial_geology.gdb beside
    Bedrock_geology.gdb), and so do DOGAMI's Linnton quadrangle and CGS's
    30' x 60' compilations. Both names must say so: a second geology layer
    that is not named for the other theme may be a copy, a revision or a
    draft of the first. The companion is the best of the ``others`` (sort
    key, selection) named for the other theme that covers ``best``'s area
    (:func:`_same_area`), with its own plates.
    """
    want = _OTHER_THEME.get(best.theme)
    if want is None or best.unit_layers:
        return None
    pool = [
        s
        for _, s in sorted(
            (c for c in others if c[1].theme == want),
            key=lambda c: c[0],
            reverse=True,
        )
        if s.polygon is not best.polygon
        and not (s.family and any(s.group is p.group for p in best.all_plates))
    ]
    for i, s in enumerate(pool):
        where = f"{s.group.path.name}:{s.polygon.label()}"
        if not _same_area(best, s):
            log.info(
                "passed over the %s map %s: not the area of %s",
                want,
                where,
                best.polygon_label(),
            )
            continue
        plates = _plates(s, pool[:i] + pool[i + 1 :])
        log.info(
            "%s is the %s map of the package; reading it as a dataset of its own",
            where,
            want,
        )
        return replace(s, plates=plates) if plates else s
    return None


def with_theme_first(sel: Selection, theme: str | None) -> Selection:
    """``sel`` with its map of ``theme`` as the selection itself, when that
    map is its companion: the other map becomes the companion. For a record
    NGMDB tags as bedrock geology only, whose package also holds the
    surficial map, the bedrock map is the record's own. Unchanged when
    ``theme`` is None, already the selection's, or not in the package."""
    if theme is None or sel.theme == theme:
        return sel
    for c in sel.companions:
        if c.theme == theme:
            log.info(
                "the record is tagged %s: %s is its own map, %s the companion",
                theme,
                c.polygon_label(),
                sel.polygon_label(),
            )
            return replace(c, companions=(replace(sel, companions=()),))
    return sel


def select(groups: list[Group], with_contacts: bool = False) -> Selection | None:
    """Pick the best group and, within it, one polygon layer (+ unit table).

    Groups with a detected family beat groups without one. Between family
    groups of the same family, one whose container is named surficial wins
    (:func:`_surficial_container`). Among groups
    without a family, the layer's name hint (surficial geology > geology >
    generic polygon > none) beats the container rank, so loose
    ``surficial_geology.shp`` beats a gdb of reference layers. Then the
    container rank (gdb > gpkg > loose shapefiles > .e00 / coverage), then
    polygon count. Returns None when no group has a polygon map-unit
    candidate.

    A shapefile or geodatabase copy of an ArcInfo polygon layer (see
    :func:`_export_of`) is ranked with the ArcInfo layer's family, so the
    container rank picks the copy (#88). The copy's own name often carries
    no family signature (``geology_poly.shp``, ``of06_1035_2c.shp``).

    A group with one polygon layer per map unit (:func:`unit_layers`) is a
    candidate as a whole, with a geology name hint: the selection's
    ``unit_layers`` lists the layers to read.

    When the best candidate has a family, other family candidates beside
    it, rather than on top of it, are more plates of the same map
    (:func:`_plates`). They are listed, best first, in the selection's
    ``plates``.

    When the best candidate is named for surficial or bedrock geology and
    the package also holds the map of the other theme over the same area,
    that map is the selection's ``companions`` (:func:`_companion`): the
    caller ingests it as a dataset of its own.
    """
    top_hint = 4  # a family's own polygon pattern beats any name hint
    candidates: list[tuple[tuple, Selection]] = []
    # A no-family group's best layer of each theme, when it isn't the
    # group's candidate: only ever a companion.
    themed: list[tuple[tuple, Selection]] = []
    for g in groups:
        fam = detect_family(g)
        members: list[tuple[str, Layer]] = []
        maps = None
        if fam:
            poly = _best(_family_polygons(g), fam.polygon)
            table = (
                _best([lyr for lyr in g.layers if lyr.is_table], fam.unit_table)
                if fam.unit_table is not None
                else None
            )
            # product_info has the maps' footprints: any layer, not just tables.
            maps = _best(g.layers, fam.map_table) if fam.map_table is not None else None
            hint = top_hint
        elif members := unit_layers(g):
            hint, poly, table = 2, _unit_layers_polygon(g, members), None
        else:
            hint, poly = _fallback_polygon(g) or (0, None)
            table = None
        if poly is None:
            continue
        fam_rank = len(FAMILIES) - FAMILIES.index(fam) if fam else 0
        key = (
            fam_rank,
            hint,
            _surficial_container(g) if fam else 0,
            CONTAINER_RANK.get(g.kind, 0),
            poly.feature_count,
        )
        if fam:
            theme = _container_theme(g)
        elif members:
            theme = None
        else:
            theme = _layer_theme(g, poly)
            for t, (h, lyr) in _themed_polygons(g).items():
                if lyr is not poly:
                    k = (0, h, 0, CONTAINER_RANK.get(g.kind, 0), lyr.feature_count)
                    themed.append((k, Selection(g, None, lyr, None, None, theme=t)))
        candidates.append(
            (
                key,
                Selection(
                    g,
                    fam,
                    poly,
                    _contacts(g, with_contacts),
                    table,
                    unit_layers=tuple(members),
                    map_table=maps,
                    theme=theme,
                ),
            )
        )

    for (fam_rank, hint, surf, _, _), s in list(candidates):
        fam = s.family
        if (
            s.group.kind not in ARCINFO_KINDS
            or fam is None
            or fam.unit_table is not None
        ):
            continue
        for g in groups:
            if g.kind in ARCINFO_KINDS:
                continue
            copy = _export_of(s.polygon, g)
            if copy is None or not _has_polygon_columns(fam, copy):
                continue
            log.info(
                "%s:%s is a copy of %s:%s; reading the copy",
                g.kind,
                copy.label(),
                s.group.path.name,
                s.polygon.label(),
            )
            key = (
                fam_rank,
                hint,
                surf,
                CONTAINER_RANK.get(g.kind, 0),
                copy.feature_count,
            )
            candidates.append(
                (
                    key,
                    Selection(
                        g, fam, copy, _contacts(g, with_contacts), None, theme=s.theme
                    ),
                )
            )

    if not candidates:
        return None
    # Stable, so ties keep inventory order and the first is what max() picked.
    candidates.sort(key=lambda c: c[0], reverse=True)
    best = candidates[0][1]
    plates = _plates(best, [s for _, s in candidates[1:]])
    if plates:
        best = replace(best, plates=plates)
    companion = _companion(best, candidates[1:] + themed)
    return replace(best, companions=(companion,)) if companion else best
