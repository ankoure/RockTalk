"""Response models for the bbox report API, which /openapi.json documents.

Endpoints return plain dicts and declare one of these as their response
model. FastAPI then validates each response against it and serializes it
with Pydantic, so the published schema can't drift from what is served, and
a large /report serializes about 15x faster than through jsonable_encoder.
A dict key that a model doesn't declare is dropped from the response, so add
new fields here too.

Kept free of env / DB setup so tests can import it directly.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel


Classification = Literal["surficial", "bedrock", "mixed", "other"]

# What a report job can write besides its JSON (#187, outputs.FORMATS, in
# this order): the polygons as GeoPackage, GeoJSON or a zipped shapefile, and
# the summary page with its data.
OutputFormat = Literal["gpkg", "geojson", "shp", "summary"]

# search.DESCRIPTION_SOURCES, in the same order (tests check they agree).
DescriptionSource = Literal[
    "gems_dmu",
    "lookup_table",
    "attribute",
    "fgdc_metadata",
    "pdf_text",
    "doc_text",
    "pdf_ocr",
    "llm_extracted",
    "manual",
]

# The record vocabularies (#236): nlp.record.ENVIRONMENTS and HAZARD_TYPES,
# in nlp.rules' order (tests check they agree). The API image doesn't ship
# rocktalk/nlp, so the lists are repeated here.
Environment = Literal[
    "fluvial",
    "alluvial fan",
    "debris flow",
    "lacustrine",
    "playa",
    "paludal",
    "spring",
    "eolian",
    "glacial: till",
    "glacial: ice-contact",
    "glacial: outwash",
    "glacial: glaciolacustrine",
    "glacial: glaciomarine",
    "glacial",
    "colluvial",
    "mass wasting",
    "residual",
    "deltaic",
    "estuarine",
    "shoreline",
    "tidal",
    "marginal marine",
    "marine",
    "nonmarine",
    "volcanic",
    "anthropogenic",
]
HazardType = Literal[
    "flooding",
    "collapse",
    "swelling",
    "landslide",
    "liquefaction",
    "subsidence",
    "other",
]

UUIDStr = Annotated[str, Field(json_schema_extra={"format": "uuid"})]
Bbox = Annotated[
    tuple[float, float, float, float],
    Field(description="minx, miny, maxx, maxy in EPSG:4326 degrees"),
]

# Every data response says which data release answered it (#192).
ReleaseId = Annotated[
    str | None,
    Field(
        description="The data release that answered (see `/release`). Null while the API "
        "reads the pipeline's tables, before any release has been published.",
        examples=["20261122-153000"],
    ),
]

# Attribute values straight from the source data. Unparseable attrs come
# back as {"_raw": <the stored string>}.
Attrs = Annotated[
    dict[str, Any],
    Field(description="The feature's attributes, as the source data has them"),
]


class Geometry(RootModel[dict[str, Any]]):
    """A GeoJSON geometry (RFC 7946) in EPSG:4326 lon/lat, as DuckDB's
    ST_AsGeoJSON writes it. Map unit features are Polygons or MultiPolygons."""

    # Validated as a plain dict, so a big /report isn't checked coordinate
    # by coordinate; the schema still describes the GeoJSON shape.
    model_config = ConfigDict(
        json_schema_extra={
            "required": ["type"],
            "properties": {
                "type": {
                    "type": "string",
                    "enum": [
                        "Point",
                        "MultiPoint",
                        "LineString",
                        "MultiLineString",
                        "Polygon",
                        "MultiPolygon",
                        "GeometryCollection",
                    ],
                },
                "coordinates": {"type": "array", "items": {}},
                "geometries": {"type": "array", "items": {"type": "object"}},
            },
        }
    )


class Error(BaseModel):
    """What every 4xx except 422 returns."""

    detail: str


class Health(BaseModel):
    ok: bool


class DataRelease(BaseModel):
    """The published snapshot of the data that the API serves. It changes
    only when a new release is published or an old one is restored, never
    while the pipeline works."""

    id: str | None = Field(
        description="The release's id, which data responses give as `release`. Null while "
        "the API reads the pipeline's tables, before any release has been published.",
        examples=["20261122-153000"],
    )
    snapshot_at: datetime | None = Field(
        description="When the release's tables were read from the pipeline"
    )
    current_since: datetime | None = Field(
        description="When it became the served release"
    )
    datasets: int | None = Field(description="Datasets in the release")
    map_units: int | None = Field(description="Map unit descriptions in the release")
    features: int | None = Field(
        description="Polygons and other features in the release"
    )
    tiles_url: str = Field(
        description="The release's map tiles: a PMTiles archive on this site, read with HTTP "
        "range requests and no credentials. Its path never changes, so it can be "
        "cached for as long as the release is served.",
        examples=["/tiles/20261122-153000/features.pmtiles"],
    )
    report_max_area_km2: float | None = Field(
        default=None,
        description="The largest box `/report` summarises without polygons, in km² "
        "(the area of the lon/lat box on a sphere); a larger one is a 400. Null "
        "when there is no cap. A map reads it to say a box is too large before "
        "asking for it.",
        examples=[250000.0],
    )


class Ready(BaseModel):
    """Whether the API can reach what its data endpoints need."""

    ok: bool = Field(description="True when every check passed")
    checks: dict[str, bool] = Field(
        description="Each check and whether it passed: `postgres` (log in and run the "
        "credential lookups every request needs) and `s3` (read the data bucket)"
    )


class DatasetInfo(BaseModel):
    """A published map: one row of the dataset catalog."""

    id: UUIDStr
    title: str | None
    authors: str | None
    publisher: str | None
    series: str | None
    publication_date: str | None = Field(
        description="As the source gives it: usually a year, sometimes a full date or free text"
    )
    map_scale: str | None = Field(description="As the source gives it, e.g. `1:24,000`")
    classification: Classification
    source_url: str | None = Field(
        description="The publication's page at its publisher"
    )


class DescriptionFrom(BaseModel):
    """Where a borrowed description comes from (#224). The sheet has no
    description of its own for this code, so it shows the same unit's from
    a neighboring map by the same publisher. Borrowing needs evidence beyond
    a shared code, which neighboring maps sometimes reuse for different
    units: see `via`."""

    unit_id: UUIDStr = Field(
        description="The lending unit, on the other map: a `/units` id"
    )
    unit_code_norm: str = Field(description="Its normalised code")
    via: Literal["group", "seam"] = Field(
        description="The evidence that it's the same unit. `group`: the sheet names the "
        "unit, and the name agrees with the other map's, so both are in one "
        "unit group. `seam`: the sheet doesn't name it, but its polygons "
        "continue across the shared map edge into the same code on the "
        "touching map."
    )
    dataset: DatasetInfo = Field(description="The map the description is from")
    label: str = Field(
        description="A caption to show with the text, e.g. `Description from Open-File "
        "Report 22-15D, a neighboring map`"
    )


# -------------------------------------------------------------- unit groups

GroupKind = Annotated[
    str,
    Field(
        description="How the members are one unit: `same_text`, copies of one description "
        "(editorial edits, PDF or OCR variants); or `same_unit`, one unit that each "
        "map describes in its own words",
        examples=["same_text"],
    ),
]


class UnitGroupMember(BaseModel):
    """The unit on one map of its group."""

    unit_id: UUIDStr | None = Field(description="Its id, as `/units` gives it")
    unit_code: str | None = Field(description="Its code exactly as this map gives it")
    unit_code_norm: str
    name: str | None
    has_features: bool = Field(description="Whether this map has polygons of the unit")
    feature_count: int | None = Field(
        description="How many polygons on this map carry the unit's code. Null when the "
        "map's codes haven't been indexed."
    )
    feature_codes: list[str] = Field(
        description="The codes those polygons carry. The map tiles' `unit_code` property "
        "holds the same values: filter on `dataset_id` and these to draw it."
    )
    text_variant: int | None = Field(
        description="Which of the group's texts this map has: maps whose descriptions are "
        "copies of one text share the number"
    )
    dataset: DatasetInfo


class UnitGroupLabel(BaseModel):
    """The row that names the whole group."""

    unit_id: UUIDStr
    unit_code_norm: str
    name: str | None


class UnitGroup(BaseModel):
    """One map unit that a publisher mapped on several neighbouring maps: the
    same code, and the same text or the same named unit, on adjoining or
    overlapping sheets. The tiles' `unit_group` property holds `id`, so a
    filter on it draws the unit on every map at once."""

    id: int = Field(
        description="The group's id in this data release. Ids can change "
        "between releases."
    )
    kind: GroupKind | None
    member_count: int = Field(
        description="Maps the unit is on: the length of `members`"
    )
    text_variants: int = Field(
        description="How many different texts its maps describe it with: 1 when they carry "
        "copies of one description. A `/units` hit shows the text that matched "
        "best; each map's own is on that map (`/features/at`, or "
        "`collapse=false`)."
    )
    label: UnitGroupLabel | None = Field(
        description="The row chosen to name the group, when one has been"
    )
    members: list[UnitGroupMember] = Field(
        description="The unit on each map, this one first"
    )


# ------------------------------------------------------------------ /report


class ReportFeature(BaseModel):
    unit_label: str | int | float | None = Field(
        description="The feature's map unit code: `attrs[unit_column]`. "
        "Null when the dataset has no `unit_column`."
    )
    source_layer: str | None = Field(
        description="Layer the feature came from in the source data"
    )
    attrs: Attrs
    geometry: Geometry | None


class ReportUnit(BaseModel):
    """One unit code among a dataset's features in the bbox."""

    unit_code: str = Field(
        description="The code as the features carry it in `unit_column`, trimmed, a whole "
        "number without `.0`. The map tiles' `unit_code` property holds the same."
    )
    feature_count: int = Field(
        description="Features with this code that intersect the bbox"
    )
    unit_id: UUIDStr | None = Field(
        description="The map unit the code belongs to, as a `/units` id. Null when no unit "
        "in the dataset's description of map units has the code. A composite "
        "label (`Qal/Tb`) gives its first described unit: its own, else the "
        "first of its parts that is described, else its own undescribed row, "
        "else its first part."
    )
    unit_code_norm: str | None = Field(description="That unit's normalised code")
    name: str | None = Field(
        description="That unit's name. When the sheet doesn't name it and `description_from` "
        "is set, the other map's name."
    )
    description_from: DescriptionFrom | None = Field(
        None,
        description="Set when the sheet has no description for this code and borrows "
        "the same unit's from a neighboring map. Null when it has its own, "
        "or has none at all.",
    )
    group_id: int | None = Field(
        None,
        description="The unit group that unit is in: `unit_groups` has it once, with "
        "its features on every map in the bbox. Null when it's on one map.",
    )


class ReportGroupMap(BaseModel):
    """A group's unit on one map in the bbox."""

    dataset_id: UUIDStr
    title: str | None
    unit_id: UUIDStr | None
    unit_code_norm: str
    unit_codes: list[str] = Field(description="The codes its features carry here")
    feature_count: int = Field(description="Its features that intersect the bbox")


class ReportUnitGroup(BaseModel):
    """One unit mapped on several neighbouring maps, counted once."""

    group_id: int
    kind: GroupKind | None
    unit_id: UUIDStr | None = Field(
        description="The unit that names the group: its chosen label, else the member with "
        "the most features in the bbox"
    )
    unit_code_norm: str
    name: str | None
    member_count: int = Field(
        description="Maps the unit is on in all, in the bbox or not"
    )
    feature_count: int = Field(
        description="Its features in the bbox, summed over its maps"
    )
    maps: list[ReportGroupMap] = Field(
        description="Its maps with features in the bbox, most features first"
    )


class ReportDataset(DatasetInfo):
    unit_column: str | None = Field(
        description="The attribute in `attrs` that holds each feature's map unit code"
    )
    extent: Bbox = Field(
        description="The whole dataset's extent, not just the part in the bbox"
    )
    feature_count: int | None = Field(description="Features in the whole dataset")
    feature_count_in_bbox: int
    units: list[ReportUnit] = Field(
        description="The unit codes of the features in the bbox, most features first. "
        "Empty when the dataset has no `unit_column`."
    )
    features: list[ReportFeature] | None = Field(
        None,
        description="Only with `geometry=true`: every feature in the bbox, with geometry",
    )


class Report(BaseModel):
    bbox: Bbox
    geometry: bool = Field(description="Whether `features` were asked for")
    datasets: list[ReportDataset] = Field(
        description="Datasets with at least one feature in the bbox, most features first"
    )
    unit_groups: list[ReportUnitGroup] = Field(
        default_factory=list,
        description="The units in the bbox that are mapped on several maps (unit groups), "
        "each once, most features first. The same units are in `datasets`, "
        "split by map, with their `group_id`.",
    )
    release: ReleaseId


# ----------------------------------------------------------------- /reports

ReportStatus = Literal["queued", "running", "done", "failed"]


class ReportRequest(BaseModel):
    """What to report on: the parameters of `GET /report`."""

    model_config = ConfigDict(extra="forbid")

    minx: float = Field(ge=-180, le=180, description="West edge")
    miny: float = Field(ge=-90, le=90, description="South edge")
    maxx: float = Field(ge=-180, le=180, description="East edge; greater than minx")
    maxy: float = Field(ge=-90, le=90, description="North edge; greater than miny")
    classification: Classification | None = Field(
        None, description="Only datasets mapped as this kind of geology"
    )
    geometry: bool = Field(
        False,
        description="Also return every feature in the box with its GeoJSON geometry. "
        "An area cap applies (10,000 km² by default).",
    )
    formats: list[OutputFormat] = Field(
        default_factory=list,
        description="Files to make besides the JSON result, each downloaded from "
        "`files` once the report is done: `gpkg` (the polygons in the box, cut to it, "
        "with their units and source maps, as a GeoPackage), `geojson` and `shp` (the "
        "same as GeoJSON or a zipped shapefile), and `summary` (a page of the units in "
        "the box with their descriptions and a map image, `summary.html`, and its data, "
        "`summary.json`). The polygon files leave out maps whose publishers haven't "
        "allowed redistribution (`withheld_datasets`). Any format puts the box under "
        "the same area cap as `geometry`.",
    )


class ReportFile(BaseModel):
    """One file a done report job made (`formats`)."""

    format: OutputFormat = Field(description="The format it was asked for as")
    name: str = Field(
        description="`geology.gpkg`, `geology.geojson`, `geology_shp.zip`, "
        "`summary.html` or `summary.json`"
    )
    content_type: str
    bytes: int
    download_url: str = Field(
        description="A presigned link to the file, as for `download_url`. "
        "`summary.html` opens in the browser; the others download."
    )


class ReportJob(BaseModel):
    """A report job and, once it's done, where to download its result."""

    id: UUIDStr
    kind: Literal["report"]
    status: ReportStatus = Field(
        description="`queued`, then `running`, then `done` or `failed`. Poll until it is "
        "one of the last two."
    )
    params: ReportRequest
    release: str | None = Field(
        description="The data release the report reads: the one being served when it was "
        "submitted, which its result names too. Null before any release has "
        "been published."
    )
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    queue_seconds: float | None = Field(description="From submitted to started")
    run_seconds: float | None = Field(description="From started to finished")
    attempts: int = Field(description="Times the worker has started it")
    error: str | None = Field(description="Why it failed")
    result_bytes: int | None = Field(description="Size of the gzipped result file")
    download_url: str | None = Field(
        description="Only when `done`: a presigned link to the result, the JSON "
        "`GET /report` returns for these parameters, served gzipped "
        "(`Content-Encoding: gzip`) as an attachment named "
        "`rocktalk-report-<id>.json`. It needs no API key and expires at "
        "`download_expires_at`; ask for the report again for a fresh one. "
        "`GET /reports/{id}/result` serves the same through the API."
    )
    download_expires_at: datetime | None
    files: list[ReportFile] = Field(
        default_factory=list,
        description="Only when `done`: the files `params.formats` asked for, each with "
        "a presigned link that expires with `download_url`",
    )
    withheld_datasets: list[str] = Field(
        default_factory=list,
        description="Only when `done` with polygon files: the datasets with polygons in "
        "the box that those files leave out, because their publishers haven't allowed "
        "RockTalk to redistribute the data. The summary still covers them.",
    )


class ReportJobList(BaseModel):
    limit: int
    offset: int
    reports: list[ReportJob] = Field(description="Newest first")


# ------------------------------------------------------------- /features/at


class ReportDatasetInfo(DatasetInfo):
    unit_column: str | None = Field(
        description="The attribute in `attrs` that holds each feature's map unit code"
    )


class FeatureUnit(BaseModel):
    """The map unit a feature belongs to, with its best description. When
    the sheet has none for the code, the same unit's description on a
    neighboring map, labelled by `description_from`."""

    id: UUIDStr | None = Field(
        description="The unit's id on this map, as `/units` gives it. Null when this map "
        "has no row for the code, so everything here is borrowed "
        "(`description_from`)."
    )
    unit_code_norm: str
    name: str | None
    full_name: str | None
    age: str | None = Field(description="Age as the source states it")
    geomaterial: str | None = Field(description="Lithology as the source states it")
    geomaterial_std: str | None = Field(
        description="The GeMS GeoMaterialDict term the unit's lithology was harmonised to"
    )
    description: str | None
    description_source: DescriptionSource = Field(
        description="Where the description came from: the other map's source when it's "
        "borrowed"
    )
    description_from: DescriptionFrom | None = Field(
        None,
        description="Set when the description is borrowed from the same unit on a "
        "neighboring map. Name, age and lithology are then this map's own "
        "where it has them, and the other map's where it doesn't.",
    )
    group: UnitGroup | None = Field(
        description="The same unit on neighbouring maps; null when it's on this map only"
    )


class FeatureHere(BaseModel):
    dataset: ReportDatasetInfo
    source_layer: str | None = Field(
        description="Layer the feature came from in the source data"
    )
    unit_code: str | None = Field(
        description="`attrs[unit_column]`, as `/report` gives it"
    )
    unit: FeatureUnit | None = Field(
        description="The map unit the code belongs to; null when none has it and no "
        "neighboring map's description is borrowed for it. For a composite "
        "label, the unit `/report` gives as its `unit_id`"
    )
    distance: float = Field(
        description="Degrees from the point to the feature: 0 inside it"
    )
    attrs: Attrs


class FeaturesAt(BaseModel):
    lon: float
    lat: float
    tolerance: float
    features: list[FeatureHere] = Field(
        description="Per dataset, the features that contain the point, or else the nearest "
        "within the tolerance. In the order of `dataset_id` when it is given."
    )
    release: ReleaseId


# ------------------------------------------------------------------- /units


class RecordQuote(BaseModel):
    quote: str = Field(
        description="The words of the description the value was read from"
    )
    sentence: str = Field(
        description="The sentence (or clause) of the description around them"
    )


class RecordGeoMaterial(RecordQuote):
    term: str = Field(
        description="The dominant lithology as a GeMS GeoMaterialDict term"
    )
    hkey: str = Field(description="Its HierarchyKey")


class RecordAgeValue(RecordQuote):
    certainty: str | None = Field(description="stated, queried or inferred")
    method: str | None = Field(
        description="How a numeric age was measured: radiocarbon, "
        "Ar-Ar, ... or unstated"
    )
    max_ma: float = Field(description="Oldest bound, Ma")
    min_ma: float = Field(description="Youngest bound, Ma")


class RecordAge(BaseModel):
    max_ma: float = Field(
        description="The oldest bound of any age the description gives, Ma"
    )
    min_ma: float = Field(description="The youngest bound of any, Ma")
    max_name: str | None
    min_name: str | None
    values: list[RecordAgeValue]


class RecordThicknessValue(RecordQuote):
    kind: str | None = Field(description="total, typical, local, exposed or maximum")
    part: str | None = Field(
        description="The named member or part it applies to; null for the whole unit"
    )
    min_m: float | None
    max_m: float | None
    qualifier: Literal["range", "about", "at_most", "at_least", "exact"]


class RecordThickness(BaseModel):
    min_m: float | None = Field(
        description="The least the unit is said to be, in metres, "
        "over the statements about the whole unit"
    )
    max_m: float | None = Field(
        description="The most it is said to be. Null when no "
        'statement bounds it ("at least 30 m")'
    )
    values: list[RecordThicknessValue]


class RecordDeposition(RecordQuote):
    environments: list[Environment]
    basis: str | None = Field(
        description="stated, or inferred from evidence the text gives"
    )


class RecordHazard(RecordQuote):
    type: HazardType


class UnitRecord(BaseModel):
    """What the unit's description says, read into fields (#236): by hand
    (#243), or by a model (#239). Each value quotes the words it came from;
    a model's values are kept only where those words are in the text."""

    source: Literal["human", "model"] = Field(description="Hand-labelled, or a model's")
    model: str | None = Field(
        description="The model version that wrote it; null for a hand-labelled record"
    )
    scheme_version: str | None
    geomaterial: RecordGeoMaterial | None
    age: RecordAge | None
    thickness: RecordThickness | None
    deposition: list[RecordDeposition]
    hazards: list[RecordHazard]


class Unit(BaseModel):
    """A map unit from a dataset's description of map units, with the best
    description available for it."""

    id: UUIDStr
    unit_code: str | None = Field(
        description="The unit's code exactly as the source gives it, e.g. `Qal?`"
    )
    unit_code_norm: str = Field(
        description="Normalised code: the key that joins the unit to its features"
    )
    name: str | None
    full_name: str | None
    age: str | None = Field(description="Age as the source states it")
    geomaterial: str | None = Field(
        description="Lithology as the source states it: a GeMS GeoMaterial, an NCGMP09 "
        "GeneralLithology, or the source's own term"
    )
    geomaterial_std: str | None = Field(
        description="The GeMS GeoMaterialDict term the unit's lithology was harmonised to"
    )
    rank: float = Field(
        description="Relevance score; results are sorted by it, highest first"
    )
    snippet_html: str | None = Field(
        description="Up to two fragments of the description around the matched terms, "
        "HTML-escaped, with matches wrapped in `<mark>`. For a borrowed "
        "description (`description_from`), its start, HTML-escaped."
    )
    description_source: DescriptionSource = Field(
        description="Where the description came from. When a unit has several, "
        "only the most trusted one is searched. For a borrowed description, "
        "the other map's source."
    )
    description_from: DescriptionFrom | None = Field(
        None,
        description="Set when this map has no description for the unit (it was found "
        "by its name) and borrows the same unit's from a neighboring map.",
    )
    extraction_confidence: float | None = Field(
        description="0 to 1, for machine-extracted descriptions. Null for curated sources."
    )
    has_features: bool = Field(
        description="Whether `/units/{unit_id}/features` returns any polygons for this unit"
    )
    feature_codes: list[str] = Field(
        description="The codes the unit's polygons carry: its own, also queried (`Qal?`), "
        "composite labels that name it (`Qal/Tb`), another letter case. The map "
        "tiles' `unit_code` property holds the same values, so a style filter "
        "on `dataset_id` and these codes draws the unit."
    )
    feature_count: int | None = Field(
        description="How many polygons carry this unit's code, with no bbox applied. "
        "Null when the dataset's codes haven't been indexed, so only "
        "`/units/{unit_id}/features` can tell."
    )
    dataset: DatasetInfo
    text_unit_id: UUIDStr = Field(
        description="The unit whose description `snippet_html`, `description_source` and "
        "`extraction_confidence` are from: for a unit mapped on several maps "
        "with copies of one text, the cleanest copy, which can be another map's; "
        "else `id`"
    )
    group: UnitGroup | None = Field(
        description="The same unit on neighbouring maps; null when it's on this map only. "
        "With `collapse`, the group is this one hit: the member that matched "
        "best, listed first in `members`."
    )
    record: UnitRecord | None = Field(
        None,
        description="Thickness, deposition, hazards, age and lithology read from this "
        "unit's own description, each with its quote. Null for a unit with "
        "no record yet.",
    )


class UnitSearchResults(BaseModel):
    q: str
    bbox: Bbox | None
    collapse: bool = Field(description="Whether a unit on several maps is one hit")
    limit: int
    offset: int
    units: list[Unit]
    release: ReleaseId


class UnitFeatureProperties(BaseModel):
    unit_id: UUIDStr
    dataset_id: UUIDStr
    unit_code: str
    source_layer: str | None
    attrs: Attrs


class UnitFeature(BaseModel):
    type: Literal["Feature"]
    geometry: Geometry | None
    properties: UnitFeatureProperties


class UnitFeatureCollection(BaseModel):
    """A GeoJSON FeatureCollection, with the unit's ids as foreign members."""

    type: Literal["FeatureCollection"]
    unit_id: UUIDStr
    dataset_id: UUIDStr
    unit_code: str
    truncated: bool = Field(description="True when `limit` cut the features short")
    features: list[UnitFeature]
    release: ReleaseId


class UnitExtent(BaseModel):
    unit_id: UUIDStr
    dataset_id: UUIDStr
    unit_code: str
    feature_count: int = Field(description="Polygons carrying the unit's codes")
    bbox: Bbox | None = Field(description="Their extent; null when there are none")
    release: ReleaseId


# ---------------------------------------------------------------- /coverage


class DatasetCoverage(BaseModel):
    """How well a dataset's feature unit codes join to its map units."""

    dataset_id: UUIDStr
    title: str | None
    codes_in_features: int = Field(description="Distinct unit codes in the features")
    codes_matched: int = Field(description="Codes that match a map unit")
    codes_with_description: int = Field(
        description="Codes whose map unit has a description"
    )
    match_rate: float | None = Field(description="codes_matched / codes_in_features")
    description_rate: float | None = Field(
        description="codes_with_description / codes_in_features"
    )
    features: int
    features_matched: int
    codes_matched_fallback: int = Field(
        description="Codes matched only after case-folding or splitting a composite label"
    )
    unmatched_codes: list[str]
    codes_described_via_group: int = Field(
        description="Codes with no description of their own that borrow the same unit's "
        "from a neighboring map (#224). Not in codes_with_description."
    )
    description_rate_with_groups: float | None = Field(
        description="(codes_with_description + codes_described_via_group) / codes_in_features"
    )


class Coverage(BaseModel):
    datasets: list[DatasetCoverage] = Field(description="Worst match rate first")


class Me(BaseModel):
    """Who a request's credentials belong to. A login token gives the user;
    an API key gives the key, plus its owner if it has one."""

    user_id: UUIDStr | None = Field(
        description="The user's account: theirs, or the key owner's"
    )
    email: str | None = Field(
        description="The user's email, as the identity provider gave it"
    )
    api_key_id: UUIDStr | None = Field(
        description="The API key that was sent, if one was"
    )
    api_key_name: str | None = Field(
        description="What the key is for, as its creator named it"
    )


# ----------------------------------------------------------- /session/tiles


class TileSession(BaseModel):
    """The signed cookies the response sets for the map tiles (#184)."""

    expires_at: datetime = Field(
        description="When the cookies stop working. Ask for new ones before then"
    )
    resource: str = Field(
        description="The URLs they open, as a CloudFront policy resource: `*` matches anything"
    )
    cookies: dict[str, str] = Field(
        description="The cookies, by name, for clients that send a `Cookie` header themselves"
    )
