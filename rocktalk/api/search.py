"""Unit description search (issue #11): SQL builders and helpers.

Kept free of env / DB / S3 setup so tests can import it directly; the
endpoints in ``main.py`` wire these to Postgres and DuckDB.

GET /units first resolves the search's tsquery (``build_tsquery_sql``):
``websearch_to_tsquery``, widened by ``ts_rewrite`` with geologic synonyms
and spelling variants (``SYNONYM_GROUPS``) unless the caller turns that
off. Then it runs one Postgres query (``build_units_sql``) with that
tsquery as a value:
  1. ``description_tsv @@ tsquery`` hits the GIN index on ``map_unit``
     (migration 011);
  2. a NOT EXISTS against a row ``map_unit_best`` would rank higher for the
     same (dataset, unit) (a described row, then a more trusted
     ``description_source``) keeps only what it would pick, without
     materialising DISTINCT ON over the whole table. With migration 031
     it reads only ``idx_map_unit_best`` (``no_description``);
  3. the bbox filter on ``dataset`` (``idx_dataset_bbox``);
  4. rank + LIMIT in an inner query, so ``ts_headline`` (which re-parses the
     description) only runs on the rows returned.

A release published since #201 holds ``unit_search``: the best rows' search
columns alone, with each row's group (``unit_search_table_sql``). The search
then reads that table for steps 1 and 2, and ``map_unit`` only for the rows
it returns.

Where the data has the units' records (#236), the query also returns each
hit's (``map_unit_extraction.summary``, via ``unit_record``), and the record
filters (``max_thickness_m``, ``environments``, ``hazards``) join it.

After it, ``FEATURE_CODES_SQL`` and ``UNIT_CODES_SQL`` fetch the feature
unit codes of the datasets on the page (``feature_unit_codes``, #7), and
``match_feature_codes`` decides which polygons belong to each unit.

GET /units/{id}/features filters the dataset's feature parquet in DuckDB by
the raw codes ``match_feature_codes`` gives the unit (``build_features_sql``).
GET /units returns those raw codes too (``feature_codes``), which the map
matches against the tiles' ``unit_code`` property to highlight a unit
without fetching its polygons (#101).
"""

from __future__ import annotations

import html
import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from .features import intersects_sql, json_path, unit_filter_sql  # noqa: F401 (json_path re-exported)


DESCRIPTION_SOURCES = (
    "gems_dmu",
    "lookup_table",
    "attribute",
    "fgdc_metadata",
    "pdf_text",
    "doc_text",
    "pdf_ocr",
    "llm_extracted",
    "manual",
)

# Sentinels ts_headline wraps matches in. Control characters never occur in
# the descriptions we store, so the snippet can be HTML-escaped first and the
# sentinels swapped for <mark> afterwards (description text is untrusted).
HL_START = "\x02"
HL_STOP = "\x03"
HEADLINE_OPTIONS = (
    f"StartSel={HL_START}, StopSel={HL_STOP}, "
    'MaxWords=35, MinWords=15, MaxFragments=2, FragmentDelimiter=" … "'
)

MAX_LIMIT = 200

# Terms that should find each other. English stemming already joins plurals
# and verb forms (varves/varved, deposits/deposit); these are what it can't:
# an -ium noun and its -ial adjective ('alluvium' stems to alluvium,
# 'alluvial' to alluvi), spelling variants, and names for the same material.
# On the corpus in Nov 2026, 'alluvium' alone missed 1,990 units that only
# say "alluvial", and 'till' missed 160 described only as diamicton.
#
# A multi-word term is a phrase, so it expands only a quoted phrase in the
# query ("volcanic mudflow"), never the same words given separately. Terms
# are lower-case letters and spaces, because they are spliced into SQL text.
SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("alluvium", "alluvial"),
    ("colluvium", "colluvial"),
    ("till", "diamicton", "diamict"),
    ("loess", "loessial", "loessal"),
    ("eolian", "aeolian"),
    ("caliche", "calcrete"),
    ("lahar", "volcanic mudflow", "volcanic debris flow"),
    ("volcaniclastic", "volcanoclastic"),
    ("gray", "grey"),
    ("sulfur", "sulphur"),
)


def _synonym_rule_sql(groups: tuple[tuple[str, ...], ...]) -> tuple[str, str]:
    """The two rule queries ``ts_rewrite(query, select)`` runs, in order.

    ts_rewrite applies its rules one after another, and a later rule also
    rewrites lexemes inside an earlier rule's substitute ('till' becomes
    'till | diamicton', then 'diamicton' is expanded again), so one pass
    piles up duplicates. Two passes don't: first every term becomes its
    group's token, then every token becomes the whole group. A token holds a
    space, which no lexeme parsed from the query can.
    """
    for g in groups:
        for term in g:
            if not re.fullmatch(r"[a-z]+( [a-z]+)*", term):
                raise ValueError(f"synonym {term!r}: use lower-case letters and spaces")
    rows = ", ".join(
        f"('{term}', 'syn {i}')" for i, g in enumerate(groups) for term in g
    )
    to_token = (
        "SELECT phraseto_tsquery('english', t), quote_literal(g)::tsquery"
        f" FROM (VALUES {rows}) v(t, g)"
    )
    to_group = (
        "SELECT quote_literal(g)::tsquery,"
        " string_agg('(' || phraseto_tsquery('english', t)::text || ')', ' | ')::tsquery"
        f" FROM (VALUES {rows}) v(t, g) GROUP BY g"
    )
    return to_token, to_group


SYNONYM_TOKEN_SQL, SYNONYM_GROUP_SQL = _synonym_rule_sql(SYNONYM_GROUPS)

EARTH_RADIUS_KM = 6371.0088  # IUGG mean radius


def bbox_area_km2(minx: float, miny: float, maxx: float, maxy: float) -> float:
    """Area of a lon/lat box on a sphere, R² · Δλ · (sin φ₂ − sin φ₁)."""
    return (
        EARTH_RADIUS_KM**2
        * math.radians(maxx - minx)
        * (math.sin(math.radians(maxy)) - math.sin(math.radians(miny)))
    )


def is_valid_bbox(minx: float, miny: float, maxx: float, maxy: float) -> bool:
    """A box the API accepts, at /units and /report alike: in lon/lat range,
    min below max, so none crosses the antimeridian."""
    return -180 <= minx < maxx <= 180 and -90 <= miny < maxy <= 90


def parse_bbox(
    bbox: str | None,
    minx: float | None,
    miny: float | None,
    maxx: float | None,
    maxy: float | None,
) -> tuple[float, float, float, float] | None:
    """Return a validated bbox from ``bbox=minx,miny,maxx,maxy`` or the four
    separate params, or None if neither is given. Raises ValueError."""
    parts = (minx, miny, maxx, maxy)
    if bbox:
        if any(p is not None for p in parts):
            raise ValueError("give either bbox= or minx/miny/maxx/maxy, not both")
        try:
            vals = [float(v) for v in bbox.split(",")]
        except ValueError:
            raise ValueError("bbox must be four comma-separated numbers") from None
        if len(vals) != 4:
            raise ValueError("bbox must be four comma-separated numbers")
        parts = tuple(vals)
    elif all(p is None for p in parts):
        return None
    elif any(p is None for p in parts):
        raise ValueError("minx, miny, maxx and maxy must be given together")
    x0, y0, x1, y1 = parts
    if not is_valid_bbox(x0, y0, x1, y1):
        raise ValueError("invalid bbox")
    return (x0, y0, x1, y1)


def _like_escape(s: str) -> str:
    return re.sub(r"([\\%_])", r"\\\1", s)


@dataclass
class UnitSearch:
    q: str
    bbox: tuple[float, float, float, float] | None = None
    geomaterial: str | None = None
    sources: list[str] = field(default_factory=list)  # empty = all
    min_confidence: float | None = None
    fuzzy: bool = False
    synonyms: bool = True
    limit: int = 50
    offset: int = 0
    collapse: bool = True  # one hit per unit group (#222), where the data has groups
    # On the units' records (#236): only units whose record has a thickness
    # of at most this many metres, any of these environments, any of these
    # hazard types.
    max_thickness_m: float | None = None
    environments: list[str] = field(default_factory=list)
    hazards: list[str] = field(default_factory=list)

    @property
    def on_records(self) -> bool:
        return (
            self.max_thickness_m is not None
            or bool(self.environments)
            or bool(self.hazards)
        )


def better_row_sql(no_description: bool = False) -> str:
    """Whether row ``b`` ranks above row ``mu`` of the same (dataset, unit)
    in ``map_unit_best``'s order (migration 018): described first, then the
    more trusted source. ``no_description`` reads migration 031's stored
    column instead of the text's length."""
    if no_description:
        return """(b.no_description, map_unit_source_rank(b.description_source))
                     < (mu.no_description, map_unit_source_rank(mu.description_source))"""
    # octet_length() reads the stored length without detoasting the text.
    return """(coalesce(octet_length(b.description), 0) = 0,
                        map_unit_source_rank(b.description_source))
                     < (coalesce(octet_length(mu.description), 0) = 0,
                        map_unit_source_rank(mu.description_source))"""


# The release's search table (#201), which publish_release.py builds.
SEARCH_TABLE = "unit_search"


def unit_search_table_sql(schema: str, groups: bool) -> list[str]:
    """The statements that build ``schema``'s search table from its
    ``map_unit`` (and ``unit_group_member``, where ``groups``). ``schema``
    is a release's, already quoted if it needs to be.

    A broad term matches a quarter of the units, and ranking them needs
    each match's tsvector. In ``map_unit`` that read 7,800 of the table's
    12,500 pages for 'sand', on a database whose shared buffers hold 3,400,
    because each row also carries its description and thirty other columns.
    This table has the rows the search could return (no better row of the
    same unit, the check ``build_units_sql`` otherwise makes per query),
    the columns it filters and ranks on, and each row's group, so the search
    reads half the pages and joins neither ``map_unit`` nor
    ``unit_group_member`` to find its hits. A release never changes, so
    nothing has to keep the table current.

    ``description_tsv`` is stored MAIN, in the row, as migration 031 has it
    in ``map_unit``: out of line, each match would cost a random read.
    """
    t = f"{schema}.{SEARCH_TABLE}"
    group_id = "gm.group_id" if groups else "NULL::integer"
    group_join = (
        f"""
          LEFT JOIN {schema}.unit_group_member gm
                 ON gm.dataset_id = mu.dataset_id AND gm.unit_code_norm = mu.unit_code_norm"""
        if groups
        else ""
    )
    select = f"""
        SELECT mu.id, mu.dataset_id, mu.unit_code_norm, {group_id} AS group_id,
               mu.name, mu.geomaterial, mu.geomaterial_std, mu.description_source,
               mu.extraction_confidence, mu.description_tsv
          FROM {schema}.map_unit mu{group_join}
         WHERE mu.unit_code_norm IS NOT NULL
           AND NOT EXISTS (
                SELECT 1 FROM {schema}.map_unit b
                 WHERE b.dataset_id = mu.dataset_id
                   AND b.unit_code_norm = mu.unit_code_norm
                   AND {better_row_sql()})"""
    return [
        f"CREATE TABLE {t} AS {select}\n          WITH NO DATA",
        f"ALTER TABLE {t} ALTER COLUMN description_tsv SET STORAGE MAIN",
        # In (dataset, unit) order, so a bbox search's matches share pages.
        f"INSERT INTO {t} {select}\n         ORDER BY mu.dataset_id, mu.unit_code_norm",
        f"CREATE UNIQUE INDEX ON {t} (id)",
        # For a bbox's datasets: without it a broad term in a small box
        # reads every match of the term.
        f"CREATE INDEX ON {t} (dataset_id)",
        f"CREATE INDEX ON {t} USING gin (description_tsv)",
        f"CREATE INDEX ON {t} USING gin (name gin_trgm_ops)",
    ]


def _tsquery_sql(s: UnitSearch, params: dict) -> str:
    """The query's tsquery, widened with synonyms unless they're off."""
    tsquery = "websearch_to_tsquery('english', :q)"
    if s.synonyms:
        params.update(syn_token=SYNONYM_TOKEN_SQL, syn_group=SYNONYM_GROUP_SQL)
        tsquery = f"ts_rewrite(ts_rewrite({tsquery}, :syn_token), :syn_group)"
    return tsquery


def build_tsquery_sql(s: UnitSearch) -> tuple[str, dict]:
    """SQL + bind params whose one row's ``tsquery`` is the search's tsquery
    as text, which ``build_units_sql`` and ``build_snippets_sql`` take.

    The search runs in two steps so that Postgres plans it knowing the
    query (#201). ``ts_rewrite`` is volatile, so given the tsquery as an
    expression the planner can't estimate the matches: it assumed 361 for
    'sand' (16,600 matched) and chose nested loops that took 3 s. Given the
    value, it estimates from description_tsv's statistics and switches to
    hash joins on a broad term.

    The statement also sets ``plan_cache_mode`` for the rest of the
    transaction. psycopg prepares a statement once it has run five times,
    and Postgres may then plan it once for any value, blind again."""
    params: dict = {"q": s.q}
    return (
        "SELECT set_config('plan_cache_mode', 'force_custom_plan', true),"
        f" ({_tsquery_sql(s, params)})::text AS tsquery"
    ), params


def build_units_sql(
    s: UnitSearch,
    tsquery: str,
    groups: bool = False,
    no_description: bool = False,
    records: bool = False,
    search_table: bool = False,
) -> tuple[str, dict]:
    """SQL + bind params for GET /units. ``tsquery`` is the search's
    tsquery as ``build_tsquery_sql`` gave it.

    ``groups`` says the data has unit groups (``unit_groups.group_tables``):
    each hit then carries its ``group_id``, and with ``s.collapse`` a group
    is one hit, its best-ranked member, so ``limit`` and ``offset`` count
    units rather than copies of them. The members' DISTINCT ON sorts every
    match, where the plain search only keeps the top ``limit``; for a broad
    term that's tens of thousands of narrow rows.

    ``no_description`` says ``map_unit`` has that column (migration 031).
    The check for a better row of the same unit then reads only
    ``idx_map_unit_best``. Without it, the check reads each sibling row
    from the table, which cost 2 of the 3 s 'sand' took on live (#201).

    ``records`` says the data has the units' records (``map_unit_extraction``
    and ``model_run``, #236): each hit then carries its record's summary,
    and the record filters apply. Without them a record filter matches
    nothing, since no unit has a record.

    ``search_table`` says the data has ``unit_search``
    (``unit_search_table_sql``), which holds only the rows the better-row
    check would keep, with their groups. The hits are then found there, and
    ``no_description`` no longer matters."""
    params: dict = {"tsq": tsquery, "limit": s.limit, "offset": s.offset}
    if search_table:
        # `mu` is the search table while the hits are found.
        where = ["d.status = 'ingested'"]
    else:
        where = [
            "mu.unit_code_norm IS NOT NULL",
            "d.status = 'ingested'",
            f"""NOT EXISTS (
                SELECT 1 FROM map_unit b
                 WHERE b.dataset_id = mu.dataset_id
                   AND b.unit_code_norm = mu.unit_code_norm
                   AND {better_row_sql(no_description)})""",
        ]

    if s.fuzzy:
        params["q"] = s.q
        # Typo-tolerant formation names ("Morison Fm") via pg_trgm's %
        # operator (GIN-indexed); OR'd so the planner can BitmapOr both indexes.
        where.append("(mu.description_tsv @@ tq.q OR mu.name % :q)")
        score = "ts_rank_cd(mu.description_tsv, tq.q, 32) + similarity(mu.name, :q)"
    else:
        where.append("mu.description_tsv @@ tq.q")
        score = "ts_rank_cd(mu.description_tsv, tq.q, 32)"

    if s.bbox is not None:
        params.update(minx=s.bbox[0], miny=s.bbox[1], maxx=s.bbox[2], maxy=s.bbox[3])
        where += [
            "d.bbox_minx <= :maxx",
            "d.bbox_maxx >= :minx",
            "d.bbox_miny <= :maxy",
            "d.bbox_maxy >= :miny",
        ]
    if s.geomaterial:
        params["geomaterial"] = f"%{_like_escape(s.geomaterial)}%"
        # The source's own lithology term, or its GeMS GeoMaterial (#12).
        where.append(
            "(mu.geomaterial ILIKE :geomaterial"
            " OR mu.geomaterial_std ILIKE :geomaterial)"
        )
    if s.sources:
        for i, src in enumerate(s.sources):
            params[f"src{i}"] = src
        where.append(
            "mu.description_source IN ("
            + ", ".join(f":src{i}" for i in range(len(s.sources)))
            + ")"
        )
    if s.min_confidence is not None:
        params["min_confidence"] = s.min_confidence
        # Curated sources carry no confidence; only machine extraction does.
        where.append(
            "(mu.extraction_confidence IS NULL"
            " OR mu.extraction_confidence >= :min_confidence)"
        )
    record_join = ""
    if s.on_records and not records:
        where.append("FALSE")
    elif s.on_records:
        record_join = "\n      JOIN map_unit_extraction x ON x.map_unit_id = mu.id"
        if s.max_thickness_m is not None:
            # Stated as at most this thick: "at least 30 m" has no upper bound.
            params["max_thickness_m"] = s.max_thickness_m
            where.append("x.thickness_max_m <= :max_thickness_m")
        if s.environments:
            params["environments"] = list(s.environments)
            where.append("x.environments && CAST(:environments AS text[])")
        if s.hazards:
            params["hazards"] = list(s.hazards)
            where.append("x.hazards && CAST(:hazards AS text[])")

    params["hl_opts"] = HEADLINE_OPTIONS
    conditions = "\n       AND ".join(where)
    unit_cols = """mu.id, mu.dataset_id, mu.unit_code_raw, mu.unit_code_norm,
           mu.name, mu.full_name, mu.age_text, mu.geomaterial, mu.geomaterial_std,
           mu.description, mu.description_source, mu.extraction_confidence,
           (coalesce(octet_length(mu.description), 0) > 0
            AND coalesce(mu.paragraph_style, '') NOT ILIKE 'heading%') AS described"""
    source = SEARCH_TABLE if search_table else "map_unit"
    group_col, group_join = "NULL::integer", ""
    if search_table:
        group_col = "mu.group_id"
    elif groups:
        group_col = "gm.group_id"
        group_join = """
      LEFT JOIN unit_group_member gm
             ON gm.dataset_id = mu.dataset_id AND gm.unit_code_norm = mu.unit_code_norm"""
    if groups and s.collapse:
        # A group's best-ranked member stands for it. An ungrouped unit is
        # its own group: NULL group_ids are equal to DISTINCT ON, so the
        # second key keeps them apart.
        hits = f"""matches AS (
    SELECT mu.id, mu.dataset_id, mu.unit_code_norm, {group_col} AS group_id, {score} AS rank
      FROM {source} mu
      JOIN dataset d ON d.id = mu.dataset_id{record_join}{group_join}
     CROSS JOIN tq
     WHERE {conditions}
),
best AS (
    SELECT DISTINCT ON (group_id, CASE WHEN group_id IS NULL THEN id END) *
      FROM matches
     ORDER BY group_id, CASE WHEN group_id IS NULL THEN id END,
              rank DESC, dataset_id, unit_code_norm
),
hits AS (
    SELECT {unit_cols}, b.rank, b.group_id
      FROM (SELECT * FROM best ORDER BY rank DESC, dataset_id, unit_code_norm
             LIMIT :limit OFFSET :offset) b
      JOIN map_unit mu ON mu.id = b.id
)"""
    elif search_table:
        hits = f"""top AS (
    SELECT mu.id, {score} AS rank, {group_col} AS group_id
      FROM {source} mu
      JOIN dataset d ON d.id = mu.dataset_id{record_join}
     CROSS JOIN tq
     WHERE {conditions}
     ORDER BY rank DESC, mu.dataset_id, mu.unit_code_norm
     LIMIT :limit OFFSET :offset
),
hits AS (
    SELECT {unit_cols}, t.rank, t.group_id
      FROM top t
      JOIN map_unit mu ON mu.id = t.id
)"""
    else:
        hits = f"""hits AS (
    SELECT {unit_cols},
           {score} AS rank, {group_col} AS group_id
      FROM map_unit mu
      JOIN dataset d ON d.id = mu.dataset_id{record_join}{group_join}
     CROSS JOIN tq
     WHERE {conditions}
     ORDER BY rank DESC, mu.dataset_id, mu.unit_code_norm
     LIMIT :limit OFFSET :offset
)"""
    if records:
        record_cols = (
            "xr.label_source AS record_source, xr.scheme_version AS record_scheme, "
            "xr.summary AS record_summary, mr.version AS record_model"
        )
        record_out = """
  LEFT JOIN map_unit_extraction xr ON xr.map_unit_id = h.id
  LEFT JOIN model_run mr ON mr.id = xr.model_run_id"""
    else:
        record_cols = (
            "NULL::text AS record_source, NULL::text AS record_scheme, "
            "NULL::jsonb AS record_summary, NULL::text AS record_model"
        )
        record_out = ""
    sql = f"""
WITH tq AS NOT MATERIALIZED (SELECT CAST(:tsq AS tsquery) AS q),
{hits}
SELECT h.id::text AS id, h.dataset_id::text AS dataset_id,
       h.unit_code_raw, h.unit_code_norm, h.name, h.full_name, h.age_text,
       h.geomaterial, h.geomaterial_std, h.description_source, h.extraction_confidence,
       h.described, h.rank, h.group_id,
       ts_headline('english', coalesce(h.description, ''), tq.q,
                   :hl_opts) AS snippet,
       d.title, d.authors, d.publisher, d.series, d.publication_date,
       d.map_scale, d.source_url, d.classification,
       d.s3_feature_key IS NOT NULL AS has_parquet, d.unit_column,
       {record_cols}
  FROM hits h
  JOIN dataset d ON d.id = h.dataset_id{record_out}
 CROSS JOIN tq
 ORDER BY h.rank DESC, h.dataset_id, h.unit_code_norm
"""
    return sql, params


def unit_record(r: Mapping) -> dict | None:
    """A ``build_units_sql`` row's record, as ``models.UnitRecord`` has it;
    None when the unit has none."""
    if r.get("record_source") is None:
        return None
    summary = r.get("record_summary") or {}
    if isinstance(summary, str):
        summary = json.loads(summary)
    return {
        "source": r["record_source"],
        "model": r.get("record_model"),
        "scheme_version": r.get("record_scheme"),
        "geomaterial": summary.get("geomaterial"),
        "age": summary.get("age"),
        "thickness": summary.get("thickness"),
        "deposition": summary.get("deposition") or [],
        "hazards": summary.get("hazards") or [],
    }


def build_snippets_sql(tsquery: str, unit_ids: Iterable[str]) -> tuple[str, dict]:
    """SQL + bind params for the snippets of some other rows, for the same
    query (``tsquery`` from ``build_tsquery_sql``): a grouped hit shows its
    text's canonical copy (#221), which can be another map's row."""
    params: dict = {
        "tsq": tsquery,
        "ids": sorted(set(unit_ids)),
        "hl_opts": HEADLINE_OPTIONS,
    }
    return (
        """
WITH tq AS NOT MATERIALIZED (SELECT CAST(:tsq AS tsquery) AS q)
SELECT mu.id::text AS id, mu.description_source, mu.extraction_confidence,
       ts_headline('english', coalesce(mu.description, ''), tq.q, :hl_opts) AS snippet
  FROM map_unit mu
 CROSS JOIN tq
 WHERE mu.id = ANY(CAST(:ids AS uuid[]))
""",
        params,
    )


UNIT_LOOKUP_SQL = """
SELECT mu.id::text AS id, mu.dataset_id::text AS dataset_id,
       mu.unit_code_raw, mu.unit_code_norm, mu.name,
       d.s3_feature_key, d.s3_feature_key IS NOT NULL AS has_parquet, d.unit_column
  FROM map_unit mu
  JOIN dataset d ON d.id = mu.dataset_id
 WHERE mu.id = CAST(:id AS uuid)
"""


# The best row of each unit of some datasets (map_unit_best's order,
# migration 018), for naming the units of features. `described` is
# UNIT_CODES_SQL's test: a unit without one may borrow a neighboring
# sheet's description (#224). {extra} adds columns; {norms} restricts to
# some codes.
UNIT_INFO_SQL = """
SELECT id::text AS id, dataset_id::text AS dataset_id, unit_code_norm, name,
       (coalesce(octet_length(description), 0) > 0
        AND coalesce(paragraph_style, '') NOT ILIKE 'heading%') AS described{extra}
  FROM map_unit_best
 WHERE dataset_id = ANY(CAST(:ids AS uuid[])){norms}
"""
UNIT_DETAIL_COLUMNS = (
    ", full_name, age_text, geomaterial, geomaterial_std,"
    " description, description_source"
)


def snippet_html(snippet: str | None) -> str | None:
    """HTML-escape a ts_headline snippet, then turn the sentinels into <mark>."""
    if snippet is None:
        return None
    s = html.escape(snippet, quote=True)
    return s.replace(HL_START, "<mark>").replace(HL_STOP, "</mark>")


def text_snippet_html(text: str | None, max_chars: int = 240) -> str | None:
    """The start of a description, cut at a word and HTML-escaped: the
    snippet of a borrowed description (#224), which the query's terms
    didn't match, so there is nothing to mark."""
    words = " ".join((text or "").split())
    if not words:
        return None
    if len(words) > max_chars:
        cut = words[:max_chars].rsplit(" ", 1)[0] or words[:max_chars]
        words = cut.rstrip(" ,;:.") + " …"
    return html.escape(words, quote=True)


# ------------------------------------------------- which polygons are a unit's


@dataclass(frozen=True)
class FeatureCode:
    """One distinct unit code in a dataset's features: a ``feature_unit_codes``
    row, written by the ingester with ``unit_codes.parse_unit_code`` (#7)."""

    raw: str  # the unit_column value, trimmed
    norm: str
    components: tuple[str, ...] = ()  # parts of a composite label ('Qal/Tb')
    n_features: int = 0
    unit_column: str | None = None


# The feature codes, and the map unit codes they can match, of some datasets.
FEATURE_CODES_SQL = """
SELECT dataset_id::text AS dataset_id, unit_code_raw, unit_code_norm,
       components, n_features, unit_column
  FROM feature_unit_codes
 WHERE dataset_id = ANY(CAST(:ids AS uuid[]))
"""
# `described` is feature_unit_match's has_description test on the unit's best
# row, with octet_length() for btrim() as in map_unit_best (migration 018):
# the writers strip text, and octet_length() doesn't detoast it.
UNIT_CODES_SQL = """
SELECT dataset_id::text AS dataset_id, unit_code_norm,
       (coalesce(octet_length(description), 0) > 0
        AND coalesce(paragraph_style, '') NOT ILIKE 'heading%') AS described
  FROM map_unit_best
 WHERE dataset_id = ANY(CAST(:ids AS uuid[]))
"""


def match_feature_codes(
    unit_norms: Iterable[str],
    codes: Iterable[FeatureCode],
    described: Iterable[str] = (),
) -> dict[str, list[FeatureCode]]:
    """Group one dataset's feature codes under the map unit each belongs to.

    The rules are the ``feature_unit_match`` view's (migrations 012, 021), so
    a unit's polygons are the ones the coverage metric counts as matched:

    1. the same ``unit_code_norm`` (so ``Qal?`` polygons are ``Qal``'s);
    2. else the same code in another case, if only one unit has it that way
       (``QAL`` -> ``Qal``, but ``tb`` is nobody's when ``Tb`` and ``TB``
       are both units);
    3. else each part of a composite label, by rule 1 then rule 2;
    4. a described unit (``described``: unit codes whose best row has a
       description) goes before an undescribed one. So when a composite's
       own row only names it (``Qlgb/Qafo``, from the GIS's unit table) and
       one of its parts is described (``Qlgb``, from the booklet), the label
       belongs to its parts first, as under rule 3, and to its own row last.

    One difference: the view counts a composite label once, against its
    first matching part. Here it belongs to every unit it names, since its
    polygons are partly each of them.
    """
    units_for = _unit_resolver(unit_norms, described)
    out: dict[str, list[FeatureCode]] = defaultdict(list)
    for fc in codes:
        for u in units_for(fc):
            out[u].append(fc)
    return dict(out)


def _unit_resolver(unit_norms: Iterable[str], described: Iterable[str] = ()):
    """``match_feature_codes``'s rules as a function: FeatureCode -> the
    units it belongs to, described ones first, then a composite label's in
    the order it names them. The first is the unit that labels the code."""
    norms = set(unit_norms)
    described = set(described)
    by_fold: dict[str, list[str]] = defaultdict(list)
    for n in norms:
        by_fold[n.lower()].append(n)  # unit_codes.fold_unit_code is str.lower

    def unit_for(code: str) -> str | None:
        if code in norms:
            return code
        folded = by_fold.get(code.lower(), [])
        return folded[0] if len(folded) == 1 else None

    def units_for(fc: FeatureCode) -> list[str]:
        unit = unit_for(fc.norm)
        if unit in described:
            return [unit]
        parts = sorted(
            (u for u in dict.fromkeys(map(unit_for, fc.components)) if u),
            key=lambda u: u not in described,
        )  # stable: label order otherwise
        if unit is None:
            return parts
        return [*parts, unit] if parts and parts[0] in described else [unit]

    return units_for


def code_units(
    unit_norms: Iterable[str],
    codes: Iterable[FeatureCode],
    described: Iterable[str] = (),
) -> dict[str, list[str]]:
    """Raw feature code -> the units its polygons belong to
    (``match_feature_codes`` turned around), for labelling a polygon by its
    code: the first is the label. A code that belongs to no unit is left out."""
    units_for = _unit_resolver(unit_norms, described)
    out: dict[str, list[str]] = {}
    for fc in codes:
        if units := units_for(fc):
            out.setdefault(fc.raw, units)
    return out


def group_code_units(
    feature_rows: Iterable[Mapping], unit_rows: Iterable[Mapping]
) -> dict[str, dict[str, list[str]]]:
    """``FEATURE_CODES_SQL`` and ``UNIT_CODES_SQL`` rows -> {dataset_id:
    {raw code: [unit_code_norm]}} (``code_units`` per dataset). A dataset
    with no feature codes recorded is left out; ``units_of_code`` falls back
    to the code itself for those."""
    codes = _codes_by_dataset(feature_rows)
    norms, described = _units_by_dataset(unit_rows)
    return {ds: code_units(norms[ds], fcs, described[ds]) for ds, fcs in codes.items()}


def units_of_code(
    by_dataset: Mapping[str, Mapping[str, list[str]]],
    dataset_id: str,
    raw: str | None,
    dataset_norms: set[str],
) -> list[str]:
    """The units a feature labelled ``raw`` belongs to, from
    ``group_code_units``. For a dataset whose feature codes aren't recorded,
    the unit whose code is ``raw`` exactly, if there is one."""
    if raw is None:
        return []
    by_code = by_dataset.get(dataset_id)
    if by_code is None:
        return [raw] if raw in dataset_norms else []
    return by_code.get(raw, [])


def group_feature_codes(
    feature_rows: Iterable[Mapping], unit_rows: Iterable[Mapping]
) -> dict[str, dict[str, list[FeatureCode]]]:
    """``FEATURE_CODES_SQL`` and ``UNIT_CODES_SQL`` rows -> {dataset_id:
    {unit_code_norm: [FeatureCode]}}. A dataset with no feature codes
    recorded is left out, which callers read as "not known"."""
    codes = _codes_by_dataset(feature_rows)
    norms, described = _units_by_dataset(unit_rows)
    return {
        ds: match_feature_codes(norms[ds], fcs, described[ds])
        for ds, fcs in codes.items()
    }


def _codes_by_dataset(feature_rows: Iterable[Mapping]) -> dict[str, list[FeatureCode]]:
    codes: dict[str, list[FeatureCode]] = defaultdict(list)
    for r in feature_rows:
        codes[r["dataset_id"]].append(_feature_code(r))
    return codes


def _units_by_dataset(
    unit_rows: Iterable[Mapping],
) -> tuple[dict[str, list[str]], dict[str, set[str]]]:
    """``UNIT_CODES_SQL`` rows -> each dataset's unit codes, and those of
    them that are described."""
    norms: dict[str, list[str]] = defaultdict(list)
    described: dict[str, set[str]] = defaultdict(set)
    for r in unit_rows:
        norms[r["dataset_id"]].append(r["unit_code_norm"])
        if r.get("described"):
            described[r["dataset_id"]].add(r["unit_code_norm"])
    return norms, described


def _feature_code(r: Mapping) -> FeatureCode:
    return FeatureCode(
        raw=r["unit_code_raw"],
        norm=r["unit_code_norm"],
        components=tuple(r["components"] or ()),
        n_features=r["n_features"],
        unit_column=r["unit_column"],
    )


@dataclass(frozen=True)
class UnitFeatures:
    """Where one unit's polygons are in its dataset's feature parquet."""

    unit_column: str | None
    raw_codes: tuple[str, ...]
    count: int | None  # None when the dataset's feature codes aren't recorded


def locate_unit_features(
    codes_by_dataset: Mapping[str, Mapping[str, list[FeatureCode]]],
    dataset_id: str,
    unit_code_norm: str,
    *,
    has_parquet: bool,
    dataset_unit_column: str | None,
) -> UnitFeatures | None:
    """The unit's feature codes from ``group_feature_codes``, or None if the
    dataset has no features to look in.

    A dataset ingested before feature_unit_codes existed, and not since
    backfilled (``unit_coverage.py --refresh``), has none recorded. Its
    polygons are then looked up by the unit's own code under the dataset's
    unit_column, and their number isn't known.
    """
    if not has_parquet:
        return None
    by_unit = codes_by_dataset.get(dataset_id)
    if by_unit is None:
        if not dataset_unit_column:
            return None
        return UnitFeatures(dataset_unit_column, (unit_code_norm,), None)
    fcs = by_unit.get(unit_code_norm, [])
    return UnitFeatures(
        fcs[0].unit_column if fcs else dataset_unit_column,
        tuple(fc.raw for fc in fcs),
        sum(fc.n_features for fc in fcs),
    )


def build_features_sql(
    url: str,
    unit_column: str,
    raw_codes: Iterable[str],
    bbox: tuple[float, float, float, float] | None,
    limit: int,
    has_covering: bool = False,
) -> tuple[str, list]:
    """DuckDB SQL + params for the features of one dataset parquet whose
    ``attrs[unit_column]`` is one of ``raw_codes`` (``unit_filter_sql``).
    With a bbox, only those intersecting it; ``has_covering`` says the file
    has the ``bbox`` column that lets DuckDB skip row groups (#101)."""
    where, params = unit_filter_sql(unit_column, raw_codes)
    sql = f"""
SELECT source_layer, attrs, ST_AsGeoJSON(geom) AS geom_json
  FROM read_parquet(?)
 WHERE {where}"""
    params = [url, *params]
    if bbox is not None:
        box_sql, box_params = intersects_sql(bbox, has_covering)
        sql += f"\n   AND {box_sql}"
        params.extend(box_params)
    sql += "\n LIMIT ?"
    params.append(limit)
    return sql, params
