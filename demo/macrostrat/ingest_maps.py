"""Step 4b: ingest the planned maps into the LOCAL Macrostrat, with its own CLI.

Per map in ingest_plan.csv (see plan_ingest.py):

  1. macrostrat maps ingest <slug> <gdb> --pipeline gems --meta-path <gdb> --merge-key mapunit
  2. glue SQL: maps.sources.scale / ingested_by and the maps_metadata.ingest_process
     row. `macrostrat maps staging ingest` writes these inline and then uploads
     to object storage, which this local setup doesn't have (SETUP_NOTES.md).
  3. macrostrat maps staging normalize add-metadata-csv   (metadata from RockTalk)
  4. macrostrat maps sources normalize <slug>
  5. macrostrat maps staging normalize --slug <slug> omit-source-layer ...
     for polygon layers that aren't the geologic map (DataSourcePolys, cross sections)
  6. macrostrat maps process pipeline <slug>

then, once for the batch: `macrostrat bounds build` and `macrostrat topo update`.

Nothing here writes to RockTalk, and the CLI only ever sees a config file whose
environments are all env_class = "local" on localhost (checked below).

    uv run python demo/macrostrat/ingest_maps.py --batch pilot
    uv run python demo/macrostrat/ingest_maps.py --only azgs-119797-stockton-hill
    uv run python demo/macrostrat/ingest_maps.py --batch pilot --from 3   # resume at a step
"""

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import psycopg

HERE = Path(__file__).parent
LOGS = HERE / "cache" / "logs"
CONFIG = HERE / "macrostrat.toml"
MACROSTRAT = Path(
    os.environ.get(
        "MACROSTRAT_BIN",
        HERE.parents[2] / "macrostrat" / ".venv" / "bin" / "macrostrat",
    )
)

# Polygon layers in a GeMS database that are not the geologic map itself.
# Their CLI stages every spatial layer; these are then marked omit.
# The GeMS feature classes that are part of the map. Every other staged layer
# is marked omit: cross sections (CSA...), the correlation chart (CMU...),
# annotation classes (...Anno, staged as polygons), topology error classes
# (T_1_...), base-map layers, and the GeMS classes that aren't map units
# (DataSourcePolys, overlay polygons, CartographicLines). Compared lowercase.
MAP_LAYERS = {
    "polygons": ["mapunitpolys"],
    "lines": ["contactsandfaults", "geologiclines", "isovaluelines", "mapunitlines"],
    "points": [
        "orientationpoints",
        "orientationpoint",
        "genericpoints",
        "geochronpoints",
        "fossilpoints",
        "stations",
        "genericsamples",
        "mapunitpoints",
    ],
}


def is_map_layer(name: str, keep) -> bool:
    """True for a GeMS map layer, or one named `<Quadrangle>_<layer>`.

    Pennsylvania's Northern Anthracite release holds thirteen quadrangles in
    one geodatabase (`Avoca_MapUnitPolys`, `Scranton_MapUnitPolys`, ...) over
    one DMU. A cross-section or correlation prefix is still not the map.
    """
    name = name.lower()
    if name in keep:
        return True
    prefix, _, layer = name.rpartition("_")
    return layer in keep and not re.match(r"(cs|cmu|xs|cross)", prefix)


METADATA_COLUMNS = [
    "slug",
    "name",
    "url",
    "ref_title",
    "authors",
    "ref_year",
    "ref_source",
    "isbn_doi",
    "license",
    "scale_denominator",
]


def local_config() -> dict:
    """The [local] database settings; refuses a config with any non-local environment."""
    cfg = tomllib.loads(CONFIG.read_text())
    envs = {k: v for k, v in cfg.items() if isinstance(v, dict) and k != "default"}
    for name, env in envs.items():
        host = env.get("database", {}).get("host")
        if env.get("env_class") != "local" or host not in ("localhost", "127.0.0.1"):
            raise SystemExit(
                f"{CONFIG}: environment [{name}] is not a local one "
                "(env_class = 'local' on localhost); remove it"
            )
    return cfg["local"]["database"]


def dsn(db: dict, database: str | None = None) -> str:
    return psycopg.conninfo.make_conninfo(
        host=db["host"],
        port=db["port"],
        user=db["user"],
        password=db["password"],
        dbname=database or db.get("database", "macrostrat"),
    )


def cli(log: Path, *args: str, check: bool = True) -> int:
    """Run the macrostrat CLI against the local environment, appending to a log."""
    env = dict(
        os.environ,
        MACROSTRAT_CONFIG=str(CONFIG),
        MACROSTRAT_ENV="local",
        NO_COLOR="1",
        TERM="dumb",
        COLUMNS="200",
    )
    for k in list(env):  # no ambient connection settings from RockTalk's .env
        if k.startswith("PG") or k in ("CONNECTION_STRING", "DATABASE_URL"):
            env.pop(k)
    with log.open("a") as f:
        f.write(f"\n$ macrostrat {' '.join(args)}\n")
        f.flush()
        code = subprocess.run(
            [str(MACROSTRAT), *args],
            env=env,
            stdout=f,
            stderr=subprocess.STDOUT,
            cwd=HERE,
        ).returncode
    if code and check:
        raise RuntimeError(f"macrostrat {' '.join(args[:3])} exited {code}; see {log}")
    return code


def glue(conn, p: dict) -> None:
    """What `maps staging ingest` does in SQL around its call to `maps ingest`."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE maps.sources SET scale = %s, ingested_by = %s WHERE slug = %s "
            "RETURNING source_id",
            (p["scale"], "rocktalk-demo", p["slug"]),
        )
        (source_id,) = cur.fetchone()
        cur.execute(
            """INSERT INTO maps_metadata.ingest_process
                   (state, source_id, ingested_by, ingest_pipeline, comments)
               VALUES ('ingested', %s, 'rocktalk-demo', 'Gems pipeline', %s)
               ON CONFLICT (source_id) DO NOTHING""",
            (
                source_id,
                f"RockTalk demo; NGMDB {p['ngmdb_id']}; "
                f"archive sha256 {p['gdb_sha256']}",
            ),
        )
    conn.commit()


def clean_copy(gdb: Path) -> Path:
    """A GeoPackage with only the GeMS map layers of a geodatabase, for the
    geodatabases `maps ingest` crashes on.

    Two crashes seen (SETUP_NOTES.md, snag 13): layers of one geometry type
    whose field names differ only in case (`Type` / `TYPE`), and a field name
    with a percent sign. Field names here get one spelling per name and lose
    `%` and markup. Features without coordinates are dropped and Z values
    too. The DMU is still read from the original geodatabase.
    """
    import re
    import warnings

    import geopandas
    import pyogrio

    out = gdb.parent / "clean.gpkg"
    out.unlink(missing_ok=True)
    keep = {name for names in MAP_LAYERS.values() for name in names}
    spelling: dict[str, str] = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name, geometry_type in pyogrio.list_layers(gdb):
            if not geometry_type or not is_map_layer(name, keep):
                continue
            df = geopandas.read_file(gdb, layer=name)
            # Selden Canyon has a station at (nan nan nan): it reads as a 3D
            # point, and the 2D staging column refuses it.
            df = df[df.geometry.notna() & ~df.geometry.is_empty]
            df = df[df.geometry.bounds.notna().all(axis=1)]
            if df.empty:
                continue
            df = df.set_geometry(df.geometry.force_2d())
            renames = {}
            for col in df.columns:
                if col == df.geometry.name:
                    continue
                tidy = re.sub(r"<[^>]*>", "", col).replace("%", "pct").strip()
                renames[col] = spelling.setdefault(tidy.lower(), tidy)
            df.rename(columns=renames).to_file(out, layer=name, driver="GPKG")
    return out


def drop_legend_copies(conn, p: dict, result: dict) -> None:
    """Delete the staged polygon copies a repeated legend code makes.

    `maps ingest --pipeline gems` joins polygons to the DMU on MapUnit alone, so
    a code with n legend rows stages each of its polygons n times. Oregon's
    statewide compilation repeats codes once per source map (Qal 211 times):
    119,903 polygons became 3,639,814. The copy kept is the one whose legend row
    cites the polygon's own source, then the one with the longest description.
    Acts only when more polygons are staged than the geodatabase holds, and
    must end at exactly that number.
    """
    import pyogrio

    gdb = HERE / p["gdb_path"]
    keep = MAP_LAYERS["polygons"]
    layers = [
        name
        for name, geometry_type in pyogrio.list_layers(gdb)
        if geometry_type and is_map_layer(name, keep)
    ]
    expected = sum(
        pyogrio.read_info(gdb, layer=name, force_feature_count=True)["features"]
        for name in layers
    )
    name = f"{p['slug'].replace('-', '_')}_polygons"
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'sources' AND table_name = %s",
            (name,),
        )
        columns = {r[0] for r in cur.fetchall()}
        if not {"mapunit", "source_layer", "descrip"} <= columns:
            return
        count = f"SELECT count(*) FROM sources.{name} WHERE source_layer = ANY(%s)"
        cur.execute(count, (layers,))
        staged = cur.fetchone()[0]
        if staged <= expected:
            return
        feature = ["source_layer", "mapunit", "md5(ST_AsBinary(geom))"]
        feature += [c for c in ("mapunitpolys_id",) if c in columns]
        order = ["length(coalesce(descrip, '')) DESC", "_pkid"]
        if {"datasourceid", "descriptionsourceid"} <= columns:
            order.insert(0, "(descriptionsourceid = datasourceid) IS TRUE DESC")
        cur.execute(
            f"""
            DELETE FROM sources.{name} t USING (
              SELECT _pkid, row_number() OVER (
                       PARTITION BY {", ".join(feature)} ORDER BY {", ".join(order)}
                     ) AS copy
                FROM sources.{name} WHERE source_layer = ANY(%s)
            ) c
            WHERE c._pkid = t._pkid AND c.copy > 1""",
            (layers,),
        )
        cur.execute(count, (layers,))
        left = cur.fetchone()[0]
        if left != expected:
            raise RuntimeError(
                f"{staged} polygons staged, {left} after dropping legend copies, "
                f"{expected} in the geodatabase"
            )
    conn.commit()
    text = f"{staged - left} polygon copies from repeated legend codes dropped"
    result["note"] = "; ".join(filter(None, [result["note"], text]))


def omit_extra_layers(conn, log: Path, p: dict) -> None:
    prefix = p["slug"].replace("-", "_")
    for kind, keep in MAP_LAYERS.items():
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s)", (f"sources.{prefix}_{kind}",))
            if cur.fetchone()[0] is None:
                continue
            cur.execute(f"SELECT DISTINCT source_layer FROM sources.{prefix}_{kind}")
            layers = [r[0] for r in cur.fetchall() if not is_map_layer(r[0], keep)]
        conn.commit()
        if layers:
            args = [
                "maps",
                "staging",
                "normalize",
                "--slug",
                p["slug"],
                "--layer",
                kind,
                "omit-source-layer",
            ]
            for layer in layers:
                args += ["--source-layer", layer]
            cli(log, *args)


PROCESS_STEPS = [
    "bounds",
    "legend",
    "strat-names",
    "units",
    "liths",
    "lookup",
    "finalize",
]


# maps.points CHECK constraints: 0 <= dip <= 90, 0 <= strike <= 360,
# 0 <= dip_dir <= 360. One row outside them fails a map's whole insert.
OUT_OF_RANGE = {
    "dip": "dip < 0 OR dip > 90",
    "strike": "strike < 0 OR strike > 360",
    "dip_dir": "dip_dir < 0 OR dip_dir > 360",
}
# varchar widths in maps.* that staged text can exceed (lines.type is 100).
TOO_LONG = [
    ("lines", "type", 100),
    ("lines", "name", 255),
    ("lines", "direction", 40),
    ("points", "point_type", 100),
    ("points", "certainty", 100),
    ("polygons", "age", 255),
]


def fix_staging(conn, prefix: str, kind: str, conditions: dict, assignment: str) -> int:
    """UPDATE a local staging table where a condition holds, for the columns it has."""
    table = f"{prefix}_{kind}"
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'sources' AND table_name = %s",
            (table,),
        )
        have = {r[0] for r in cur.fetchall()}
        where = " OR ".join(c for col, c in conditions.items() if col in have)
        if not where:
            return 0
        cur.execute(
            f"UPDATE sources.{table} SET {assignment} "
            f"WHERE ({where}) AND omit IS NOT TRUE"
        )
        n = cur.rowcount
    conn.commit()
    return n


def process(conn, log: Path, slug: str, result: dict) -> None:
    """`maps process pipeline`, or `insert` with flags and then its steps singly.

    `pipeline` has no --allow-unattributed, and three things need a flag or a
    fix first:
    - a re-run: `pipeline` keeps the features already in `maps.*` ("already
      has data in the maps schema"), so `insert --delete-existing` replaces them;
    - no lithology: insert refuses a map whose `lith` is null on every polygon
      (an empty GeoMaterial column); `insert --allow-unattributed` takes it;
    - a negative dip or strike: `maps.points` has CHECK (dip >= 0), and one
      such row fails the whole insert after polygons and lines went in. Those
      staged points are marked omit, as their omit-source-layer does for layers.
    """

    def note(text):
        result["note"] = "; ".join(filter(None, [result["note"], text]))

    start = log.stat().st_size
    code = cli(log, "maps", "process", "pipeline", slug, check=False)
    out = log.read_bytes()[start:].decode(errors="replace")
    if code == 0 and "already has data in the maps schema" not in out:
        return
    flags = ["--delete-existing"]
    prefix = slug.replace("-", "_")
    for _ in range(5):
        start = log.stat().st_size
        if cli(log, "maps", "process", "insert", slug, *flags, check=False) == 0:
            break
        out = log.read_bytes()[start:].decode(errors="replace")
        refusal = re.search(r"Refusing to insert: (.+?) (?:is|are) null on all", out)
        if refusal and len(flags) == 1:
            flags.append("--allow-unattributed")
            what = "lithology" if refusal.group(1) == "lith" else refusal.group(1)
            note(f"no {what} in the DMU; inserted with --allow-unattributed")
        elif re.search(r'constraint "(dip|strike|direction)_', out):
            n = fix_staging(conn, prefix, "points", OUT_OF_RANGE, "omit = true")
            note(
                f"{n} points with a dip, strike or direction out of range left "
                "out (CHECK constraints on maps.points)"
            )
        elif m := re.search(
            r'column "(dip|strike|dip_dir)" is of type integer but expression is '
            "of type (?:text|character varying)",
            out,
        ):
            # A point layer with the value as text (labels) merged with one
            # that has it as a number makes the staged column text.
            col = m.group(1)
            with conn.cursor() as cur:
                cur.execute(
                    f"ALTER TABLE sources.{prefix}_points ALTER COLUMN {col} "
                    f"TYPE integer USING CASE WHEN {col} ~ '^\\s*-?[0-9.]+\\s*$' "
                    f"THEN round({col}::numeric)::integer END"
                )
            conn.commit()
            note(f"staged point {col} was text; cast to integer")
        elif "StringDataRightTruncation" in out:
            n = sum(
                fix_staging(
                    conn,
                    prefix,
                    kind,
                    {col: f"length({col}) > {limit}"},
                    f"{col} = left({col}, {limit})",
                )
                for kind, col, limit in TOO_LONG
            )
            note(f"{n} values cut to the width of their maps.* column")
        else:
            raise RuntimeError(f"macrostrat maps process insert failed; see {log}")
    else:
        raise RuntimeError(f"macrostrat maps process insert failed; see {log}")
    for step in PROCESS_STEPS:
        cli(log, "maps", "process", step, slug)


def run_map(conn, p: dict, first_step: int) -> dict:
    log = LOGS / f"{p['slug']}.log"
    if first_step <= 1:
        log.write_text("")
    gdb = str(HERE / p["gdb_path"])
    result = {
        "slug": p["slug"],
        "status": "ok",
        "failed_step": "",
        "error": "",
        "note": "",
    }

    def ingest():
        args = ["--pipeline", "gems", "--meta-path", gdb, "--merge-key", "mapunit"]
        if cli(log, "maps", "ingest", p["slug"], gdb, *args, check=False) == 0:
            return
        if not gdb.endswith(".gdb"):
            raise RuntimeError(f"macrostrat maps ingest exited non-zero; see {log}")
        result["note"] = (
            "maps ingest crashed on the geodatabase; ingested "
            "from a cleaned copy of its GeMS map layers"
        )
        cli(log, "maps", "ingest", p["slug"], str(clean_copy(Path(gdb))), *args)

    steps = [
        (1, "ingest", ingest),
        (2, "glue", lambda: glue(conn, p)),
        (
            3,
            "metadata",
            lambda: cli(
                log,
                "maps",
                "staging",
                "normalize",
                "add-metadata-csv",
                str(LOGS / "metadata.csv"),
            ),
        ),
        (
            4,
            "normalize",
            lambda: cli(log, "maps", "sources", "normalize", p["slug"], "--yes"),
        ),
        (5, "drop-copies", lambda: drop_legend_copies(conn, p, result)),
        (5, "omit-layers", lambda: omit_extra_layers(conn, log, p)),
        (6, "process", lambda: process(conn, log, p["slug"], result)),
    ]
    for n, name, step in steps:
        if n < first_step:
            continue
        print(f"  [{n}] {name}", flush=True)
        try:
            step()
        except Exception as e:  # record and move to the next map
            conn.rollback()
            result.update(status="failed", failed_step=name, error=str(e)[:300])
            print(f"      FAILED: {e}")
            break
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", choices=["pilot", "rest", "terms", "review", "all"])
    ap.add_argument("--prefix", help="only this publisher's maps, e.g. cgs")
    ap.add_argument("--only", action="append", default=[])
    ap.add_argument("--from", dest="first_step", type=int, default=1)
    ap.add_argument("--no-topology", action="store_true")
    a = ap.parse_args()
    if not a.batch and not a.only:
        ap.error("give --batch or --only")

    db = local_config()
    plan = list(csv.DictReader((HERE / "ingest_plan.csv").open()))
    todo = [
        p
        for p in plan
        if p["slug"] in a.only
        or (
            (a.batch == "all" or p["batch"] == a.batch)
            and a.prefix in (None, p["prefix"])
        )
    ]
    missing = [p["slug"] for p in todo if not p["gdb_path"]]
    if missing:
        print(f"no single geodatabase for {missing}; left out")
        todo = [p for p in todo if p["gdb_path"]]

    LOGS.mkdir(parents=True, exist_ok=True)
    with (LOGS / "metadata.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=METADATA_COLUMNS, extrasaction="ignore")
        w.writeheader()
        # maps.sources is varchar(255) for these (100 for isbn_doi, license);
        # one over-long author list fails add-metadata-csv for the whole file.
        widths = {
            "name": 255,
            "authors": 255,
            "ref_source": 255,
            "url": 255,
            "isbn_doi": 100,
            "license": 100,
        }
        w.writerows(
            {k: (v[: widths[k]] if k in widths else v) for k, v in p.items()}
            for p in todo
        )

    results = []
    with psycopg.connect(dsn(db)) as conn:
        for p in todo:
            print(p["slug"], flush=True)
            results.append(run_map(conn, p, a.first_step))

    ok = [r["slug"] for r in results if r["status"] == "ok"]
    if ok and not a.no_topology:
        log = LOGS / "_topology.log"
        print("bounds build / topo update", flush=True)
        for args in (["bounds", "build", *ok], ["topo", "update", *ok, "--yes"]):
            code = cli(log, *args, check=False)
            print(f"  macrostrat {' '.join(args[:2])}: exit {code}")
    name = f"results-{a.prefix or 'all'}-{a.batch or 'only'}.json"
    (LOGS / name).write_text(json.dumps(results, indent=1))
    failed = [r for r in results if r["status"] != "ok"]
    print(f"{len(ok)} ok, {len(failed)} failed")
    for r in results:
        if r["note"]:
            print(f"  {r['slug']}: {r['note']}")
    for r in failed:
        print(f"  {r['slug']}: {r['failed_step']}: {r['error']}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
