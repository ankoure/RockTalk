"""Step 3: fill a freshly provisioned local Macrostrat's reference tables.

`macrostrat schema provision` builds empty tables. The map pipeline reads
intervals, lithologies, minerals and the stratigraphic lexicon, so this loads
them from Macrostrat's public API (`/api/v2/defs/*?all`, CC-BY 4.0), keeping
Macrostrat's ids:

  defs/refs                  -> macrostrat.refs
  defs/intervals             -> macrostrat.intervals, timescales_intervals
  defs/timescales            -> macrostrat.timescales
  defs/lithologies           -> macrostrat.liths
  defs/lithology_attributes  -> macrostrat.lith_atts
  defs/minerals              -> macrostrat.minerals
  defs/strat_name_concepts   -> macrostrat.strat_names_meta
  defs/strat_names           -> macrostrat.strat_names, lookup_strat_names

Columns the API does not publish are filled with 0 or NULL; see GAPS below and
SETUP_NOTES.md. Refuses any database that is not on localhost.

    uv run python demo/macrostrat/load_reference.py [--database NAME] [--refresh]
"""

import json
import sys
import tomllib
import urllib.request
from pathlib import Path

import psycopg

HERE = Path(__file__).parent
CACHE = HERE / "cache" / "defs"
API = "https://macrostrat.org/api/v2/defs/{}?all"
ENDPOINTS = [
    "refs",
    "intervals",
    "timescales",
    "lithologies",
    "lithology_attributes",
    "minerals",
    "strat_name_concepts",
    "strat_names",
]

# What the public API leaves out, and what goes in its place.
GAPS = """
  liths: lith_equiv, comp_coef, initial_porosity, bulk_density  -> 0
  lith_atts: equiv, lith_att_fill                              -> 0
  intervals: rank, orig_color                                  -> NULL
  refs: compilation_code -> '', rgeom -> NULL
  minerals: min_type -> '', paragenesis -> NULL
  strat_names: places, old ids -> NULL
  strat_names_meta: orig_id -> 0; empty b_int / t_int -> 0, as in production
    (loaded with FK triggers off: a fresh insert of 0 fails the NOT VALID FKs)
  lookup_strat_names: parent, tree -> 0; name_no_lith, gsc_lexicon -> NULL
"""


def local_dsn(database: str | None) -> str:
    cfg = tomllib.loads((HERE / "macrostrat.toml").read_text())
    env = cfg["local"]
    if env.get("env_class") != "local":
        raise SystemExit('macrostrat.toml [local] must have env_class = "local"')
    db = env["database"]
    if db["host"] not in ("localhost", "127.0.0.1"):
        raise SystemExit(f"refusing non-local database host {db['host']!r}")
    return psycopg.conninfo.make_conninfo(
        host=db["host"],
        port=db["port"],
        user=db["user"],
        password=db["password"],
        dbname=database or db.get("database", "macrostrat"),
    )


def defs(name: str, refresh: bool) -> list[dict]:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"{name}.json"
    if refresh or not path.exists():
        req = urllib.request.Request(
            API.format(name), headers={"User-Agent": "reference-load/0.1"}
        )
        with urllib.request.urlopen(req, timeout=600) as r:
            path.write_bytes(r.read())
    return json.loads(path.read_text())["success"]["data"]


def blank(v):
    return None if v in ("", None) else v


def to_int(v, default=None):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def load(cur, table: str, cols: list[str], rows: list[tuple]) -> None:
    cur.execute(f"SELECT count(*) FROM {table}")
    if cur.fetchone()[0]:
        print(f"  {table}: already has rows, left alone")
        return
    with cur.copy(f"COPY {table} ({', '.join(cols)}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)
    print(f"  {table}: {len(rows)} rows")


def main():
    args = sys.argv[1:]
    refresh = "--refresh" in args
    database = args[args.index("--database") + 1] if "--database" in args else None
    data = {e: defs(e, refresh) for e in ENDPOINTS}

    with psycopg.connect(local_dsn(database)) as conn, conn.cursor() as cur:
        cur.execute("SELECT current_database(), inet_server_addr()")
        print("loading into", cur.fetchone())

        load(
            cur,
            "macrostrat.refs",
            ["id", "pub_year", "author", "ref", "doi", "url", "compilation_code"],
            [
                (
                    r["ref_id"],
                    r["pub_year"] or 0,
                    r["author"] or "",
                    r["ref"] or "",
                    r["doi"],
                    r["url"],
                    "",
                )
                for r in data["refs"]
            ],
        )

        load(
            cur,
            "macrostrat.intervals",
            [
                "id",
                "age_bottom",
                "age_top",
                "interval_name",
                "interval_abbrev",
                "interval_type",
                "interval_color",
            ],
            [
                (
                    i["int_id"],
                    i["b_age"],
                    i["t_age"],
                    i["name"],
                    i["abbrev"],
                    i["int_type"],
                    i["color"] or "",
                )
                for i in data["intervals"]
            ],
        )

        load(
            cur,
            "macrostrat.timescales",
            ["id", "timescale", "ref_id"],
            [
                (t["timescale_id"], t["timescale"], t["ref_id"] or 0)
                for t in data["timescales"]
            ],
        )

        known = {t["timescale_id"] for t in data["timescales"]}
        load(
            cur,
            "macrostrat.timescales_intervals",
            ["timescale_id", "interval_id"],
            sorted(
                {
                    (t["timescale_id"], i["int_id"])
                    for i in data["intervals"]
                    for t in i["timescales"]
                    if t["timescale_id"] in known
                }
            ),
        )

        load(
            cur,
            "macrostrat.liths",
            [
                "id",
                "lith",
                "lith_group",
                "lith_type",
                "lith_class",
                "lith_equiv",
                "lith_fill",
                "comp_coef",
                "initial_porosity",
                "bulk_density",
                "lith_color",
            ],
            [
                (
                    lith["lith_id"],
                    lith["name"],
                    blank(lith["group"]),
                    lith["type"],
                    lith["class"],
                    0,
                    lith["fill"] or 0,
                    0,
                    0,
                    0,
                    lith["color"],
                )
                for lith in data["lithologies"]
            ],
        )

        load(
            cur,
            "macrostrat.lith_atts",
            ["id", "lith_att", "equiv", "att_type", "lith_att_fill"],
            [
                (a["lith_att_id"], a["name"], 0, a["type"], 0)
                for a in data["lithology_attributes"]
            ],
        )

        load(
            cur,
            "macrostrat.minerals",
            [
                "id",
                "mineral",
                "mineral_type",
                "min_type",
                "hardness_min",
                "hardness_max",
                "crystal_form",
                "color",
                "lustre",
                "formula",
                "formula_tags",
                "url",
            ],
            [
                (
                    m["mineral_id"],
                    m["mineral"],
                    blank(m["mineral_type"]),
                    "",
                    blank(m["hardness_min"]),
                    blank(m["hardness_max"]),
                    blank(m["crystal_form"]),
                    (m["mineral_color"] or "")[:255] or None,
                    (m["lustre"] or "")[:255] or None,
                    (m["formula"] or "")[:155],
                    m["formula_tags"] or "",
                    (m["url"] or "")[:155],
                )
                for m in data["minerals"]
            ],
        )

        # 0 stands for "no interval" in production's b_int / t_int, which their
        # NOT VALID foreign keys allow for old rows but not for new ones. Load
        # these rows as production holds them, with FK triggers off.
        cur.execute("SET session_replication_role = replica")
        load(
            cur,
            "macrostrat.strat_names_meta",
            [
                "concept_id",
                "orig_id",
                "name",
                "geologic_age",
                "interval_id",
                "b_int",
                "t_int",
                "usage_notes",
                "other",
                "province",
                "url",
                "ref_id",
            ],
            [
                (
                    c["concept_id"],
                    0,
                    c["name"],
                    c["geologic_age"],
                    to_int(c["int_id"]),
                    to_int(c["b_int_id"], 0),
                    to_int(c["t_int_id"], 0),
                    c["usage_notes"],
                    c["other"],
                    c["province"],
                    (c["url"] or "")[:150],
                    to_int(c["refs"], 0),
                )
                for c in data["strat_name_concepts"]
            ],
        )

        cur.execute("SET session_replication_role = DEFAULT")

        names = data["strat_names"]
        load(
            cur,
            "macrostrat.strat_names",
            ["id", "concept_id", "strat_name", "rank", "ref_id"],
            [
                (
                    s["strat_name_id"],
                    s["concept_id"] or None,
                    s["strat_name"],
                    s["rank"],
                    s["ref_id"],
                )
                for s in names
            ],
        )

        load(
            cur,
            "macrostrat.lookup_strat_names",
            [
                "strat_name_id",
                "strat_name",
                "rank",
                "concept_id",
                "rank_name",
                "bed_id",
                "bed_name",
                "mbr_id",
                "mbr_name",
                "fm_id",
                "fm_name",
                "subgp_id",
                "subgp_name",
                "gp_id",
                "gp_name",
                "sgp_id",
                "sgp_name",
                "early_age",
                "late_age",
                "parent",
                "tree",
                "t_units",
                "b_period",
                "t_period",
                "ref_id",
                "c_interval",
            ],
            [
                (
                    s["strat_name_id"],
                    s["strat_name"],
                    s["rank"],
                    s["concept_id"] or 0,
                    s["strat_name_long"],
                    s["bed_id"],
                    blank(s["bed"]),
                    s["mbr_id"],
                    blank(s["mbr"]),
                    s["fm_id"],
                    blank(s["fm"]),
                    s["subgp_id"],
                    blank(s["subgp"]),
                    s["gp_id"],
                    blank(s["gp"]),
                    s["sgp_id"],
                    blank(s["sgp"]),
                    blank(s["b_age"]),
                    blank(s["t_age"]),
                    0,
                    0,
                    s["t_units"] or 0,
                    blank(s["b_period"]),
                    blank(s["t_period"]),
                    s["ref_id"] or 0,
                    blank(s["c_interval"]),
                )
                for s in names
            ],
        )

        # Sequences follow the loaded ids, so later inserts don't collide.
        for table, col in [
            ("macrostrat.intervals", "id"),
            ("macrostrat.liths", "id"),
            ("macrostrat.lith_atts", "id"),
            ("macrostrat.timescales", "id"),
            ("macrostrat.strat_names", "id"),
            ("macrostrat.strat_names_meta", "concept_id"),
            ("macrostrat.refs", "id"),
        ]:
            cur.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', '{col}'), "
                f"(SELECT max({col}) FROM {table}))"
            )
        conn.commit()
    print("columns the API does not publish:" + GAPS)


if __name__ == "__main__":
    main()
