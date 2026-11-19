"""Detect the schema family of an expanded GIS archive and pick its layers.

A downloaded archive may hold several geodatabases, shapefiles, CSV exports,
basemap layers and topology-error layers. This module turns an expanded
archive into an inventory of *groups* (one per file geodatabase, GeoPackage,
personal geodatabase, E00 file or coverage, plus one group for all loose
shapefile/CSV/DBF files), detects which known schema family each group
follows, and picks:

* exactly one map-unit polygon layer (never "all layers", and never a
  point/line layer or a reference layer such as a PLS grid; see select()),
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
import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import pyogrio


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
    r"^t_\d+_"                       # ArcGIS topology errors
    r"|anno\d*$"                     # annotation
    r"|(?:^|_)cmu"                   # correlation of map units (CMUMapUnitPolys, COMU_...)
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
# units: PLS grids, well/borehole data (MN County Well Index, Quaternary
# data index), cross sections, hyperlink hotspots, annotation and labels.
# Matched against layer names and container (gdb, e00, ...) names.
_REFERENCE = re.compile(
    rf"{_B}(?:"
    r"plss?|sectpy\w*|twpshp\w*|town_?range|sections?"
    r"|cwi|qdi|wwpt"
    r"|xs(?=[_\d])|xsec\w*|xsln|x_sec|lixpy\w*|cross_?sections?"   # not 'Xs' (a unit symbol)
    r"|links?|anno\w*|labels?|index\w*|footprints?"
    rf"){_E}"
)

# Cultural, hydrographic and boundary layers. Place names reuse these words
# ('Fullerton_Lake_Surface_Geology', 'Lake_County_Geology'), so they only
# mark a layer as reference when its name has no geology hint.
_PLACE_REFERENCE = re.compile(
    rf"{_B}(?:"
    r"townships?|outln\w*|outlines?|bdry|bndry|boundar(?:y|ies)"
    r"|cnty|count(?:y|ies)|counpy\w*|mcd|quads|states?_?lines?"
    r"|cit(?:y|ies)|roads?|rdln\w*|streets?|highways?|railroads?"
    r"|lakes?|lkpg|openw\w*|rivers?|streams?|nhd\w*|hyln|hydrography"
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
# both, a dataset row holds one layer, and this corpus is surficial-first.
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
    r"mapunit|geolog|geol|geo_?unit|glg|formation|bedrock|lithol|unit"
    r"|aquifer|aqsys|hydrostrat|contact"
    r"|geo(?:_|$|p$|poly)"           # ftmogeo, omgeop, geo_poly; not George, geophys
    r"|(?:^|_)bg[a-z]{0,4}(?:pg|nt|py|_?poly)|(?:^|_)bg(?:_|$)"
)
_POLYGON_HINT = re.compile(r"poly|pal$")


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
    "unit_code", "name", "full_name", "age_text", "description",
    "hierarchy_key", "geomaterial", "geomaterial_confidence", "paragraph_style",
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
    # Column on the polygon layer that carries the unit code.
    unit_column: str | None = None
    # Crosswalk for unit text carried as polygon attributes (one map_unit row
    # per distinct unit code, description_source='attribute'). Used for
    # families with no unit table; same format as ``columns``.
    attribute_columns: dict = field(default_factory=dict)


_MUP = named("mapunitpolys")
_DMU = named("descriptionofmapunits")
# UGS map-unit polygons; a date or datum suffix ('_20160607', '_NAD27'), but
# not '_labels' / '_leaders' / '_overlays1' (annotation and overprints).
_UGS_UNITS = named(r"geologicunits?(?:_(?:nad\d\d|\d{8}))?|geounits|glacialunits|geology_?polys?")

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
    # Montana BMG: MapUnitPolys carrying the description as attributes.
    Family(
        name="mbmg",
        requires=(_MUP,),
        polygon=_MUP,
        polygon_columns=("MapUnitNam", "MapUnitDes"),
        unit_column="MapUnit",
        attribute_columns={
            "unit_code": "MapUnit",
            "name": "MapUnitNam",
            "age_text": "MapUnitA_*",
            "description": "MapUnitDes",   # capped at 254 in the shapefile
        },
    ),
    # South Dakota GS: <Quad>_Geology.
    Family(
        name="sdgs",
        requires=(named("geology"),),
        polygon=named("geology"),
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
            "description": "UNIT_DESCR",   # capped at 250 in the shapefile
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
                for col in (source if isinstance(source, tuple) else (source,)):
                    rows.append({
                        "schema_family": fam.name,
                        "source_kind": kind,
                        "source_table": sig.pattern if sig is not None else None,
                        "source_column": col,
                        "canonical_column": canon,
                        "description_source": src,
                    })
    return rows

_CONTACTS = named("contactsandfaults")


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------

# Container kinds, best first. Shapefile DBF text is capped at 254 chars,
# so a geodatabase/GeoPackage beats the loose shapefile export.
CONTAINER_RANK = {"gdb": 5, "gpkg": 4, "pgeo": 4, "loose": 2, "e00": 1, "coverage": 1}

LOOSE_VECTOR_EXTS = {".shp", ".geojson", ".json", ".kml", ".tab"}
TABLE_EXTS = {".csv", ".dbf"}


@dataclass
class Layer:
    path: Path              # what to hand pyogrio (gdb dir, .shp, .csv, ...)
    layer: str | None       # pyogrio layer name; None for single-layer files
    name: str               # name used for matching (layer name or file stem)
    geom_type: str | None   # None for non-spatial tables
    fields: tuple[str, ...] = ()
    feature_count: int = -1
    crs: str | None = None  # as read_info gives it; None: none stated (or not read)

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
    kind: str               # key of CONTAINER_RANK
    path: Path              # gdb dir / gpkg file / loose root
    layers: list[Layer]
    origin: object = None   # caller's tag, e.g. the FileReference row it came from
    # Layers the container holds but GDAL can't read (SDC-compressed gdb tables).
    unreadable: tuple[str, ...] = ()


@dataclass
class Selection:
    group: Group
    family: Family | None
    polygon: Layer
    contacts: Layer | None
    unit_table: Layer | None


class UnsupportedFormat(Exception):
    """The archive holds data we know about but cannot read here."""


def is_file_gdb(p: Path) -> bool:
    """A real File GDB directory, not a folder that merely ends in '.gdb'.

    The PA Allentown release nests ``X.gdb/X.gdb/``; only the inner one holds
    ``*.gdbtable`` files.
    """
    return p.is_dir() and p.suffix.lower() == ".gdb" and any(p.glob("*.gdbtable"))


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


def _geom(geom_type) -> str | None:
    return None if geom_type is None or str(geom_type).lower() == "none" else str(geom_type)


def _layer_info(path: Path, layer: str | None, name: str, geom_type,
                force_count: bool = False) -> Layer:
    geom = _geom(geom_type)
    fields: tuple[str, ...] = ()
    count = -1
    crs = None
    try:
        info = pyogrio.read_info(path, layer=layer, force_feature_count=force_count)
        fields = tuple(str(f) for f in info["fields"])
        count = int(info["features"])
        crs = info.get("crs")
    except Exception as e:  # unreadable layer: keep it, it just can't win on counts
        log.debug("read_info failed for %s:%s: %s", path, layer, e)
    return Layer(path=path, layer=layer, name=name, geom_type=geom, fields=fields,
                 feature_count=count, crs=crs)


def _multi_layer_group(kind: str, path: Path) -> Group:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        layers = [
            # AVCE00 reports no feature counts. Counting CNT is a plain scan.
            _layer_info(path, str(name), str(name), gt,
                        force_count=kind == "e00" and str(name) == "CNT")
            for name, gt in pyogrio.list_layers(path)
        ]
    sdc = [_SDC_WARNING.match(str(w.message)) for w in caught]
    unreadable = tuple(dict.fromkeys(m["layer"] for m in sdc if m))
    for w, m in zip(caught, sdc):
        if not m:  # pass the rest on as if never caught
            warnings.warn_explicit(w.message, w.category, w.filename, w.lineno, source=w.source)
    if unreadable:
        log.warning("%s: GDAL cannot read %s (Esri Smart Data Compression, SDC); "
                    "only its other layers are read", path.name, ", ".join(unreadable))
    if kind == "e00":
        _count_e00_polygons(layers)
    return Group(kind=kind, path=path, layers=layers, unreadable=unreadable)


# GDAL's OpenFileGDB driver can't read gdb tables stored with Esri Smart Data
# Compression (ArcGIS 9.x, ``aNNNNNNNN.gdbtable.sdc``). It leaves those layers
# out of the layer list and warns, once per open, "<layer> layer has a <path>
# file using Smart Data Compression (SDC) that is unhandled." USGS DS 425
# ships its polygons that way, so only its State_lines layer is listed (#94).
_SDC_WARNING = re.compile(r"(?P<layer>.+?) layer has a .* Smart Data Compression")


def _count_e00_polygons(layers: list[Layer]) -> None:
    """Give an .e00's PAL layer a polygon count without reading PAL.

    Counting PAL through AVCE00 means building every polygon, which can take
    hours (#88). CNT holds one centroid per polygon, including the universe
    polygon (#1) that the driver leaves out of PAL.
    """
    by_name = {l.layer: l for l in layers}
    pal, cnt = by_name.get("PAL"), by_name.get("CNT")
    if pal is not None and pal.feature_count < 0 and cnt is not None and cnt.feature_count > 0:
        pal.feature_count = cnt.feature_count - 1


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
            path, read_geometry=False,
            sql=f'SELECT DISTINCT OGR_GEOMETRY FROM "{name}"', sql_dialect="OGRSQL",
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
        if _in_basemap(p, root):
            continue
        ext = p.suffix.lower()
        if ext in LOOSE_VECTOR_EXTS:
            try:
                info = pyogrio.read_info(p)
            except Exception as e:
                log.debug("unreadable %s: %s", p, e)
                continue
            geom_type = _settle_mixed_geometry(p, info.get("geometry_type"))
            layers.append(Layer(path=p, layer=None, name=p.stem,
                                geom_type=_geom(geom_type),
                                fields=tuple(str(f) for f in info["fields"]),
                                feature_count=int(info["features"]),
                                crs=info.get("crs")))
        elif ext == ".csv":
            layers.append(Layer(path=p, layer=None, name=p.stem, geom_type=None,
                                fields=_csv_header(p)))
        elif ext == ".dbf" and not p.with_suffix(".shp").exists() \
                and not p.with_suffix(".SHP").exists():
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
    lines = [l for l in sample.splitlines()[:20] if l.strip()]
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
        text = _decode(fh.read() if max_bytes is None else fh.read(max_bytes),
                       final=max_bytes is None)
    yield from csv.reader(io.StringIO(text, newline=""),
                          delimiter=csv_delimiter(text[:CSV_SNIFF_BYTES]))


def inventory(root: Path, workdir: Path | None = None) -> list[Group]:
    """Inventory every readable container under an expanded archive root.

    Basemap geodatabases/folders (``VECTOR_*``, ``*basemap*``, ``topo``,
    ``hillshade``) are dropped here. Personal geodatabases (.mdb) need a GDAL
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
        if ext in LOOSE_VECTOR_EXTS:
            g = _loose_group(root.parent, [])
            return [Group("loose", root.parent, [l for l in g.layers if l.path == root])] if g else []
        return []

    if is_file_gdb(root):
        return [_multi_layer_group("gdb", root)]
    if is_coverage(root):
        return [_multi_layer_group("coverage", root)]

    groups: list[Group] = []
    container_dirs: list[Path] = []
    unsupported: list[str] = []

    for p in sorted(root.rglob("*")):
        if any(d in p.parents for d in container_dirs):
            continue
        ext = p.suffix.lower()
        if is_file_gdb(p) or is_coverage(p):
            container_dirs.append(p)
            if _in_basemap(p, root):
                log.info("skipping basemap container %s", p.name)
                continue
            kind = "gdb" if ext == ".gdb" else "coverage"
            try:
                groups.append(_multi_layer_group(kind, p))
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


def _open_pgeo(mdb: Path, workdir: Path) -> Group | None:
    import shutil
    import subprocess

    if "PGeo" in pyogrio.list_drivers():
        return _multi_layer_group("pgeo", mdb)
    ogr2ogr = shutil.which("ogr2ogr")
    if not ogr2ogr:
        log.warning("no PGeo driver and no ogr2ogr; cannot read %s", mdb.name)
        return None
    out = Path(workdir) / (mdb.stem + "_pgeo.gpkg")
    # Argument list, no shell: archive member names are untrusted.
    res = subprocess.run([ogr2ogr, "-f", "GPKG", str(out), str(mdb)],
                         capture_output=True, text=True, timeout=600)
    if res.returncode != 0 or not out.exists():
        log.warning("ogr2ogr PGeo conversion failed for %s: %s", mdb.name, res.stderr[-500:])
        return None
    g = _multi_layer_group("pgeo", out)
    return g


# ---------------------------------------------------------------------------
# Detection and selection
# ---------------------------------------------------------------------------

def _matching(layers: list[Layer], pat: re.Pattern) -> list[Layer]:
    return [l for l in layers if pat.match(normalize_name(l.name))]


def _rank_match(l: Layer, pat: re.Pattern) -> tuple:
    """Prefer the plain name, then GM_ prefix, then non-auxiliary, then most features."""
    n = normalize_name(l.name)
    m = pat.match(n)
    exact = bool(m) and m.group("prefix") is None
    return (exact, n.startswith("gm_"), not is_auxiliary_layer(l.name), l.feature_count)


def _best(layers: list[Layer], pat: re.Pattern) -> Layer | None:
    hits = _matching(layers, pat)
    return max(hits, key=lambda l: _rank_match(l, pat)) if hits else None


def detect_family(group: Group) -> Family | None:
    for fam in FAMILIES:
        if not all(_matching(group.layers, pat) for pat in fam.requires):
            continue
        poly = _best([l for l in group.layers if l.is_polygon], fam.polygon)
        if poly is None:
            continue
        if not _has_polygon_columns(fam, poly):
            continue
        if fam.unit_table is not None and _best(
                [l for l in group.layers if l.is_table], fam.unit_table) is None:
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


def _fallback_polygon(group: Group) -> tuple[int, Layer] | None:
    """Best map-unit polygon layer of a group with no detected family, with
    its name hint. Point and line layers never qualify: a group without a
    polygon layer has no map-unit layer."""
    if _is_reference_container(group):
        return None
    cands = []
    for l in group.layers:
        name = _hint_name(group, l)
        if not l.is_polygon or l.feature_count == 0 or is_auxiliary_layer(l.name) \
                or is_basemap_name(l.name) or is_reference_name(name):
            continue
        cands.append((name_hint(name), l))
    return max(cands, key=lambda c: (c[0], c[1].feature_count), default=None)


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
    skip = {"arcids", "area", "perimeter"} | {c + "#" for c in covers} | {c + "-id" for c in covers}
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
        l for l in group.layers
        if l.is_polygon and not is_auxiliary_layer(l.name) and not is_basemap_name(l.name)
        and items <= {_dbf_name(f) for f in l.fields}
        and (pal.feature_count < 0 or l.feature_count == pal.feature_count)
        and (l.crs or not pal.crs)
    ]
    return max(hits, key=lambda l: l.feature_count, default=None)


def _has_polygon_columns(fam: Family, layer: Layer) -> bool:
    return not fam.polygon_columns or any(layer.has_column(c) for c in fam.polygon_columns)


def _contacts(g: Group, with_contacts: bool) -> Layer | None:
    if not with_contacts:
        return None
    return _best([l for l in g.layers if l.geom_type and not l.is_polygon], _CONTACTS)


def select(groups: list[Group], with_contacts: bool = False) -> Selection | None:
    """Pick the best group and, within it, one polygon layer (+ unit table).

    Groups with a detected family beat groups without one. Among groups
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
    """
    top_hint = 4  # a family's own polygon pattern beats any name hint
    candidates: list[tuple[tuple, Selection]] = []
    for g in groups:
        fam = detect_family(g)
        if fam:
            poly = _best([l for l in g.layers if l.is_polygon], fam.polygon)
            table = _best([l for l in g.layers if l.is_table], fam.unit_table) \
                if fam.unit_table is not None else None
            hint = top_hint
        else:
            hint, poly = _fallback_polygon(g) or (0, None)
            table = None
        if poly is None:
            continue
        fam_rank = len(FAMILIES) - FAMILIES.index(fam) if fam else 0
        key = (fam_rank, hint, CONTAINER_RANK.get(g.kind, 0), poly.feature_count)
        candidates.append((key, Selection(g, fam, poly, _contacts(g, with_contacts), table)))

    for (fam_rank, hint, _, _), s in list(candidates):
        fam = s.family
        if s.group.kind not in ARCINFO_KINDS or fam is None or fam.unit_table is not None:
            continue
        for g in groups:
            if g.kind in ARCINFO_KINDS:
                continue
            copy = _export_of(s.polygon, g)
            if copy is None or not _has_polygon_columns(fam, copy):
                continue
            log.info("%s:%s is a copy of %s:%s; reading the copy",
                     g.kind, copy.label(), s.group.path.name, s.polygon.label())
            key = (fam_rank, hint, CONTAINER_RANK.get(g.kind, 0), copy.feature_count)
            candidates.append((key, Selection(g, fam, copy, _contacts(g, with_contacts), None)))

    if not candidates:
        return None
    return max(candidates, key=lambda c: c[0])[1]
