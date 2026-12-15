"""Steps 4-5 checks: counts against RockTalk, and descriptions RockTalk can add.

Writes

  ingested_counts.csv        per ingested map: what the local Macrostrat holds
                             (polygons, lines, points, legend rows, described /
                             aged / lithology-matched legend rows) beside
                             RockTalk's polygon and unit counts
  description_additions.csv  map units Macrostrat holds with no description for
                             which RockTalk read one from the map's PDF
                             (map_unit.description_source pdf_text / pdf_ocr)

description_additions.csv covers two places:

  local  the maps ingested here, joined on the unit code (MapUnit);
  prod / dev  Arizona maps Macrostrat already serves, read from its public
         legend API and joined on the unit name, which is all that API gives.

The text itself is written only for datasets whose RockTalk terms class is
public_domain or attribution; other rows carry the unit and the length.
Reads RockTalk read-only, reads the local Macrostrat, and GETs the public API.
Nothing is written to any Macrostrat table.

    uv run python demo/macrostrat/compare.py [--database NAME] [--no-remote]
"""

import csv
import json
import os
import re
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

sys.path.insert(0, str(Path(__file__).parent))
from ingest_maps import dsn, local_config  # noqa: E402

HERE = Path(__file__).parent
OK_TERMS = ("public_domain", "attribution")
LEGEND_API = {
    "prod": "https://macrostrat.org/api/v2/geologic_units/map/legend?source_id={}",
    "dev": "https://dev.macrostrat.org/api/v2/geologic_units/map/legend?source_id={}",
}


def empty(v) -> bool:
    return v is None or str(v).strip() in ("", "None", "nan", "NaN")


def norm(s) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).split())


def rocktalk_engine():
    load_dotenv(HERE.parents[1] / ".env")
    return create_engine(
        os.environ["CONNECTION_STRING"],
        connect_args={
            "options": "-c default_transaction_read_only=on "
            "-c search_path=rocktalk,public"
        },
    )


def rocktalk_units(conn, dataset_ids: list[str]) -> dict[str, list[dict]]:
    """Per dataset: each unit code's DMU row and its PDF-read row, if any."""
    rows = (
        conn.execute(
            text("""
        SELECT m.dataset_id::text, m.unit_code_raw, m.unit_code_norm, m.name,
               m.description, m.description_source, m.source_locator
          FROM map_unit m
         WHERE m.dataset_id = ANY(CAST(:ids AS uuid[]))
           AND m.description_source IN ('gems_dmu', 'pdf_text', 'pdf_ocr')
    """),
            {"ids": dataset_ids},
        )
        .mappings()
        .all()
    )
    by = defaultdict(lambda: defaultdict(dict))
    for r in rows:
        kind = "dmu" if r["description_source"] == "gems_dmu" else "pdf"
        by[r["dataset_id"]][r["unit_code_norm"]][kind] = dict(r)
    return {d: list(codes.values()) for d, codes in by.items()}


def addition_row(env, source_id, slug, ds, unit, legend_id, basis) -> dict:
    pdf = unit["pdf"]
    ok = ds["terms_class"] in OK_TERMS
    loc = pdf["source_locator"] or {}
    return {
        "macrostrat_env": env,
        "macrostrat_source_id": source_id,
        "macrostrat_slug": slug or "",
        "macrostrat_legend_id": legend_id or "",
        "ngmdb_id": ds["ngmdb_id"],
        "rocktalk_dataset_id": ds["dataset_id"],
        "title": ds["title"],
        "unit_code": pdf["unit_code_raw"] or pdf["unit_code_norm"],
        "unit_name": (unit.get("dmu") or pdf)["name"] or "",
        "join": basis,
        "description_source": pdf["description_source"],
        "source_page": loc.get("page", "") if isinstance(loc, dict) else "",
        "source_file": (
            loc.get("file") or loc.get("member") or "" if isinstance(loc, dict) else ""
        ),
        "description_chars": len(pdf["description"]),
        "terms_class": ds["terms_class"],
        "description": " ".join(pdf["description"].split()) if ok else "",
        "text_withheld": "" if ok else f"terms class {ds['terms_class']}",
    }


def local_side(mconn, rconn, plan, inv):
    """Counts for the ingested maps, and their units with no description."""
    counts, additions = [], []
    units = rocktalk_units(rconn, [p["dataset_id"] for p in plan])
    cur = mconn.cursor()
    for p in plan:
        cur.execute(
            "SELECT source_id, is_finalized FROM maps.sources WHERE slug = %s",
            (p["slug"],),
        )
        row = cur.fetchone()
        if row is None:
            continue
        sid, finalized = row
        n = {}
        for t in ("polygons", "lines", "points", "legend"):
            cur.execute(f"SELECT count(*) FROM maps.{t} WHERE source_id = %s", (sid,))
            n[t] = cur.fetchone()[0]
        cur.execute(
            """
            SELECT count(*) FILTER (WHERE coalesce(btrim(descrip), '') <> ''),
                   count(*) FILTER (WHERE b_interval IS NOT NULL),
                   count(*) FILTER (WHERE cardinality(lith_ids) > 0),
                   count(*) FILTER (WHERE cardinality(strat_name_ids) > 0)
              FROM maps.legend WHERE source_id = %s""",
            (sid,),
        )
        described, aged, lith, strat = cur.fetchone()
        staging = f"sources.{p['slug'].replace('-', '_')}_polygons"
        cur.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = 'sources' "
            "AND table_name = %s AND column_name = 'mapunit'",
            (staging.split(".")[1],),
        )
        staged = []
        if cur.fetchone():  # Upper Geyser Basin's polygons have no MapUnit field
            cur.execute(f"""
                SELECT mapunit, max(name),
                       bool_or(coalesce(btrim(descrip), '') <> ''), count(*)
                  FROM {staging} WHERE omit IS NOT TRUE GROUP BY mapunit""")
            staged = cur.fetchall()
        cur.execute(f"SELECT count(*) FROM {staging} WHERE omit IS TRUE")
        omitted = cur.fetchone()[0]
        ds = inv[p["dataset_id"]]
        counts.append(
            {
                "slug": p["slug"],
                "ngmdb_id": p["ngmdb_id"],
                "source_id": sid,
                "finalized": finalized,
                "macrostrat_polygons": n["polygons"],
                "rocktalk_polygons": int(p["rocktalk_polygons"]),
                "polygons_match": n["polygons"] == int(p["rocktalk_polygons"]),
                "macrostrat_lines": n["lines"],
                "macrostrat_points": n["points"],
                "staged_polygons_omitted": omitted,
                "macrostrat_map_units": len(staged),
                "macrostrat_legend_rows": n["legend"],
                "legend_described": described,
                "legend_with_age": aged,
                "legend_with_lith": lith,
                "legend_with_strat_name": strat,
                "rocktalk_units": int(p["rocktalk_units"]),
                "rocktalk_units_described": int(p["rocktalk_units_described"]),
            }
        )
        by_code = {
            norm(u.get("dmu", u.get("pdf"))["unit_code_norm"]): u
            for u in units.get(p["dataset_id"], [])
        }
        for mapunit, name, has_descrip, _ in staged:
            u = by_code.get(norm(mapunit))
            if (
                u
                and "pdf" in u
                and not has_descrip
                and not empty(u["pdf"]["description"])
            ):
                additions.append(
                    addition_row("local", sid, p["slug"], ds, u, None, "unit code")
                )
    return counts, additions


def fetch_legend(env: str, source_id: str) -> list[dict]:
    cache = HERE / "cache" / "legend" / f"{env}_{source_id}.json"
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(
            LEGEND_API[env].format(source_id),
            headers={"User-Agent": "coverage-check/0.1"},
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            cache.write_bytes(r.read())
        time.sleep(0.5)
    data = json.loads(cache.read_text())
    return (data.get("success") or {}).get("data") or []


def remote_side(rconn, inv, publisher: str):
    """Maps Macrostrat already serves: legend rows with no description that
    RockTalk has a PDF-read description for. Joined on the unit name."""
    matches = [
        m
        for m in csv.DictReader((HERE / "coverage_match.csv").open())
        if m["publisher"] == publisher and m["status"] == "present"
    ]
    units = rocktalk_units(rconn, [m["dataset_id"] for m in matches])
    additions, summary = [], []
    for m in matches:
        mine = [
            u
            for u in units.get(m["dataset_id"], [])
            if "pdf" in u and not empty(u["pdf"]["description"])
        ]
        if not mine:
            continue
        ds = inv[m["dataset_id"]]
        ids = dict(s.split(":") for s in m["macrostrat_source_ids"].split()[::-1])
        env = "prod" if "prod" in ids else "dev"
        # several Macrostrat sources can share a publication (plates); take each
        srcs = [
            s.split(":")[1]
            for s in m["macrostrat_source_ids"].split()
            if s.startswith(env + ":")
        ]
        for sid in srcs:
            try:
                legend = fetch_legend(env, sid)
            except Exception as e:
                summary.append((m["ngmdb_id"], env, sid, f"legend not read: {e}"))
                continue
            by_name = defaultdict(list)
            for row in legend:
                by_name[norm(row.get("map_unit_name"))].append(row)
            n_added = 0
            for u in mine:
                names = {norm((u.get("dmu") or {}).get("name")), norm(u["pdf"]["name"])}
                rows = [r for nm in names if nm for r in by_name.get(nm, [])]
                if rows and all(empty(r.get("descrip")) for r in rows):
                    additions.append(
                        addition_row(
                            env,
                            sid,
                            m["macrostrat_slugs"].split(" ")[0] if env == "dev" else "",
                            ds,
                            u,
                            rows[0].get("legend_id"),
                            "unit name",
                        )
                    )
                    n_added += 1
            described = sum(not empty(r.get("descrip")) for r in legend)
            summary.append(
                (
                    m["ngmdb_id"],
                    env,
                    sid,
                    f"{len(legend)} legend rows, {described} described; "
                    f"RockTalk adds {n_added}",
                )
            )
    return additions, summary


def write(path: Path, rows: list[dict], header: list[str] | None = None):
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=header or list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main():
    args = sys.argv[1:]
    database = args[args.index("--database") + 1] if "--database" in args else None
    inv = {
        r["dataset_id"]: r for r in csv.DictReader((HERE / "rocktalk_gems.csv").open())
    }
    plan = list(csv.DictReader((HERE / "ingest_plan.csv").open()))

    with (
        rocktalk_engine().connect() as rconn,
        psycopg.connect(dsn(local_config(), database)) as mconn,
    ):
        counts, additions = local_side(mconn, rconn, plan, inv)
        summary = []
        if "--no-remote" not in args:
            more, summary = remote_side(rconn, inv, "Arizona Geological Survey")
            additions += more

    write(HERE / "ingested_counts.csv", counts)
    header = [
        "macrostrat_env",
        "macrostrat_source_id",
        "macrostrat_slug",
        "macrostrat_legend_id",
        "ngmdb_id",
        "rocktalk_dataset_id",
        "title",
        "unit_code",
        "unit_name",
        "join",
        "description_source",
        "source_page",
        "source_file",
        "description_chars",
        "terms_class",
        "description",
        "text_withheld",
    ]
    write(HERE / "description_additions.csv", additions, header)

    print(
        f"{'slug':36} {'polys':>11} {'lines':>6} {'pts':>5} {'legend':>6} "
        f"{'descr':>5} {'age':>4} {'lith':>4} | RockTalk units/described"
    )
    for c in counts:
        polys = f"{c['macrostrat_polygons']}/{c['rocktalk_polygons']}"
        print(
            f"{c['slug']:36} {polys:>11} {c['macrostrat_lines']:>6} "
            f"{c['macrostrat_points']:>5} {c['macrostrat_legend_rows']:>6} "
            f"{c['legend_described']:>5} {c['legend_with_age']:>4} "
            f"{c['legend_with_lith']:>4} | {c['rocktalk_units']}/"
            f"{c['rocktalk_units_described']}"
            f"{'' if c['polygons_match'] else '   <- polygon counts differ'}"
        )
    print(f"\ndescription additions: {len(additions)} units")
    by = defaultdict(int)
    for a in additions:
        by[(a["macrostrat_env"], a["ngmdb_id"], a["title"][:50], a["terms_class"])] += 1
    for k, n in sorted(by.items(), key=lambda kv: -kv[1]):
        print(f"  {n:3} {k}")
    for s in summary:
        print("  legend", *s)


if __name__ == "__main__":
    main()
