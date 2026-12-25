"""Triage list: every RockTalk map Macrostrat probably lacks, GeMS or not.

Writes triage.csv, one row per NGMDB record (a record can hold several maps:
one Washington record holds hundreds). Matching is match_coverage.py's, run on
all ingested datasets instead of the GeMS ones, plus a looser title comparison
that can only move a record to `check_first`.

  macrostrat_status
    likely_missing  nothing in either Macrostrat source list matches
    check_first     a possible match (footprint or similar title); see
                    macrostrat_candidate
    listed_no_data  dev.macrostrat.org lists the citation, but not finalized
                    and with no features
  Records with a solid match are left out.

  effort  from effort_points: Low 0-1, Medium 2-3, High 4+. effort_reasons
          gives every point. Terms are not effort: see terms_class.

Read-only on the catalog and the bucket. Inputs are cached in cache/triage/;
--refresh fetches them again (about 6 minutes, most of it unit_join_coverage).

    uv run python demo/macrostrat/triage.py [--refresh]
"""

import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlsplit

import pandas as pd
from dotenv import load_dotenv

import match_coverage as mc

HERE = Path(__file__).parent
CACHE = HERE / "cache" / "triage"
OUT = HERE / "triage.csv"

QUERIES = {
    "ds": """SELECT id::text, source_page_id::text, source_url, title, authors,
        publisher, series, publication_date, map_scale, classification,
        bbox_minx, bbox_miny, bbox_maxx, bbox_maxy, feature_count, source_crs,
        source_layer, unit_column, s3_feature_key, schema_family
        FROM dataset WHERE status = 'ingested'""",
    "df": """SELECT df.dataset_id::text, df.filereference_id::text fid, f.url,
        f.file_type, f.file_size, f.checksum, f.storage_key
        FROM dataset d JOIN dataset_file df ON df.dataset_id = d.id
        JOIN filereference f ON f.id = df.filereference_id
        WHERE d.status = 'ingested' AND f.status = 'downloaded'
          AND f.storage_key IS NOT NULL""",
    "am": """SELECT filereference_id::text fid, kind, path FROM archive_member
        WHERE kind IN ('gdb','gdb-dir','shp','e00','coverage-dir','coverage','mdb')""",
    "uc": """SELECT dataset_id::text, match_rate, description_rate_with_groups
        FROM unit_join_coverage""",
    "mu": """SELECT dataset_id::text, count(*) units,
        count(*) FILTER (WHERE COALESCE(description, '') <> '') described,
        string_agg(DISTINCT description_source, ' ') srcs
        FROM map_unit_best GROUP BY 1""",
    "te": "SELECT dataset_id::text, terms_class, basis, evidence FROM dataset_terms",
    "li": """SELECT l.source_page_id::text, COALESCE(p.resolved_url, p.url) url
        FROM link l JOIN page p ON p.id = l.destination_page_id
        WHERE p.url NOT LIKE '%ngmdb.usgs.gov/ngm-bin/%'
          AND l.source_page_id IN
              (SELECT source_page_id FROM dataset WHERE status = 'ingested')""",
    "ng": """SELECT ngmdb_id, title, authors, publisher, series,
        publication_year, map_scale FROM ngmdb_item""",
}
GDB = {"gdb", "gdb-dir"}
# words too common in map titles to count as agreement
STOP = set(
    "geologic geology geological map maps of the and in quadrangle quadrangles "
    "county counties area part a an preliminary digital data database gis for to "
    "with parts surficial bedrock state 75 from compilation sheet".split()
)
RIGHTS_ONLY = {"119031"}  # in terms_excluded.csv for its terms, not its data
TERMS_ORDER = ["public_domain", "attribution", "unknown", "restricted"]  # loosest first


def fetch_inputs(refresh: bool) -> dict[str, pd.DataFrame]:
    CACHE.mkdir(parents=True, exist_ok=True)
    todo = [k for k in QUERIES if refresh or not (CACHE / f"{k}.pkl").exists()]
    if todo:
        from sqlalchemy import create_engine, text

        eng = create_engine(
            os.environ["CONNECTION_STRING"],
            connect_args={
                "options": "-c default_transaction_read_only=on "
                "-c search_path=rocktalk,public"
            },
        )
        with eng.connect() as conn:
            for k in todo:
                rows = conn.execute(text(QUERIES[k])).mappings().all()
                pd.DataFrame(rows).to_pickle(CACHE / f"{k}.pkl")
    out = {k: pd.read_pickle(CACHE / f"{k}.pkl") for k in QUERIES}
    for k in ("te", "ng"):  # NULL text as None, not NaN
        out[k] = out[k].astype(object).where(out[k].notna(), None)
    return out


def fetch_layers(ds: pd.DataFrame, refresh: bool) -> dict[str, dict[str, int]]:
    """Source layer -> polygon count, from each dataset's saved polygons."""
    path = CACHE / "layers.json"
    if path.exists() and not refresh:
        return json.loads(path.read_text())
    import boto3
    import pyarrow.parquet as pq
    from pyarrow import fs

    ses = boto3.Session(profile_name=os.environ.get("AWS_PROFILE") or None)
    c = ses.get_credentials().get_frozen_credentials()
    s3 = fs.S3FileSystem(
        access_key=c.access_key,
        secret_key=c.secret_key,
        session_token=c.token,
        region=os.environ.get("AWS_REGION") or None,
    )

    def one(row):
        t = pq.read_table(
            f"{os.environ['BUCKET_NAME']}/{row.s3_feature_key}",
            columns=["source_layer"],
            filesystem=s3,
            partitioning=None,
        )
        return row.id, dict(Counter(t["source_layer"].to_pylist()))

    with ThreadPoolExecutor(16) as ex:
        out = dict(ex.map(one, ds.itertuples()))
    path.write_text(json.dumps(out))
    return out


def tokens(title) -> frozenset:
    t = mc.norm_title(re.sub(r"\[.*?\]", "", title or ""))
    return frozenset(w for w in t.split() if w not in STOP)


def stub(s: dict) -> bool:
    """A dev source that is only a citation so far."""
    return s["env"] == "dev" and not s.get("is_finalized") and not s.get("features")


def describe(s: dict) -> str:
    title = " ".join((s.get("ref_title") or s.get("name") or "").split())
    return f"{s['env']}:{s['source_id']} {title[:140]} ({s.get('ref_year') or 'n.d.'})"


class Matcher:
    def __init__(self, refresh: bool):
        mc.CACHE = CACHE
        self.sources = mc.macrostrat_sources(refresh)
        self.idx = [defaultdict(list) for _ in range(3)]
        for s in self.sources:
            for i in s["ids"]:
                self.idx[0][i].append(s)
            if s["nurl"]:
                self.idx[1][s["nurl"]].append(s)
            if s["ntitle"]:
                self.idx[2][s["ntitle"]].append(s)
        self.tok = [
            (tokens(t), s)
            for s in self.sources
            for t in {s.get("ref_title"), s.get("name")} - {None, ""}
        ]

    def __call__(self, row: dict) -> tuple[str, str, str]:
        """-> (status, basis, candidate)"""
        status, basis, hits, _ = mc.match(row, *self.idx, self.sources)
        if status == "present":
            held = [s for s in hits if not stub(s)]
            if held:
                return "present", basis, describe(held[0])
            return "listed_no_data", basis, describe(hits[0])
        if status == "review":
            return "check_first", basis, describe(hits[0])
        mine, best, src = tokens(row["title"]), 0.0, None
        for theirs, s in self.tok:
            if mine and theirs:
                j = len(mine & theirs) / len(mine | theirs)
                if j > best:
                    best, src = j, s
        same_year = src and str(src.get("ref_year") or "")[:4] == row["year"][:4]
        if best >= 0.7 or (best >= 0.6 and same_year):
            return "check_first", f"similar title ({best:.2f})", describe(src)
        return "likely_missing", "", ""


def file_format(f, kinds: set) -> str:
    """What the file holds, best first."""
    if kinds & GDB or f.file_type == "gdb.zip":
        return "file geodatabase"
    if f.file_type == "gpkg":
        return "GeoPackage"
    if "shp" in kinds or f.file_type == "shp.zip":
        return "shapefile"
    if "mdb" in kinds or f.file_type == "mdb":
        return "personal geodatabase"
    if kinds & {"e00", "coverage", "coverage-dir"} or f.file_type == "e00":
        return "ArcInfo coverage/E00"
    if f.file_type == "arcgis_service":
        return "ArcGIS service export"
    if f.file_type == "kmz":
        return "KMZ"
    return ""


FORMAT_RANK = [
    "file geodatabase",
    "GeoPackage",
    "shapefile",
    "ArcGIS service export",
    "personal geodatabase",
    "ArcInfo coverage/E00",
    "KMZ",
]


def pick_sources(files: list, layers: dict, gems: bool) -> tuple[list, bool]:
    """The archives to ingest, the main one first, and whether the polygons'
    layer name confirms the choice. A GeMS map's geodatabase wins; otherwise
    the files holding the layers RockTalk read, most polygons first."""
    ranked = sorted(
        files, key=lambda f: (FORMAT_RANK.index(f["format"]), -(f["size"] or 0))
    )
    if len(files) == 1:
        return ranked, True
    if gems and ranked[0]["format"] in FORMAT_RANK[:2]:
        return ranked, len(
            [f for f in files if f["format"] == ranked[0]["format"]]
        ) == 1
    n = {
        f["key"]: sum(c for lay, c in layers.items() if lay.lower() in f["stems"])
        for f in files
    }
    if any(n.values()):
        return sorted(ranked, key=lambda f: -n[f["key"]]), True
    return ranked, False


def trial_results() -> dict[str, str]:
    """NGMDB id -> how its trial ingest into the local Macrostrat went."""
    notes = {}
    logs = (HERE / "cache" / "logs").glob("results*.json")
    for p in sorted(logs, key=lambda p: p.stat().st_mtime):
        for r in json.loads(p.read_text()):
            if r.get("note"):
                notes.setdefault(r["slug"], []).append(r["note"])
    out = {}
    for r in csv.DictReader((HERE / "ingested_counts.csv").open()):
        n = "; ".join(dict.fromkeys(notes.get(r["slug"], [])))
        if r["legend_described"] == "0":
            n = "; ".join(filter(None, [n, "legend has no descriptions in Macrostrat"]))
        out[r["ngmdb_id"]] = (
            f"ingested with workaround: {n}" if n else "ingested cleanly"
        )
    return out


def direct(url: str) -> str:
    """The publisher's URL, out of NGMDB's click counter if it is in one."""
    if "count_pub_refs" in (url or ""):
        return parse_qs(urlsplit(url).query).get("url", [url])[0]
    return url


def year_of(v) -> str:
    return "" if v is None or pd.isna(v) else str(v).removesuffix(".0")


def main():
    load_dotenv(HERE.parent.parent / ".env")
    refresh = "--refresh" in sys.argv
    t = fetch_inputs(refresh)
    ds, bucket = t["ds"], os.environ["BUCKET_NAME"]
    layers = fetch_layers(ds, refresh)
    match = Matcher(refresh)
    trial = trial_results()
    issues = {
        r["ngmdb_id"]: r["reason"]
        for r in csv.DictReader((HERE / "terms_excluded.csv").open())
    }

    kinds, stems = defaultdict(set), defaultdict(set)
    for m in t["am"].itertuples():
        kinds[m.fid].add(m.kind)
        stems[m.fid].add(PurePosixPath(m.path.replace("\\", "/")).stem.lower())
    files = defaultdict(dict)  # dataset -> storage key -> file
    for f in t["df"].itertuples():
        fmt = file_format(f, kinds[f.fid])
        if fmt:
            files[f.dataset_id][f.storage_key] = {
                "key": f.storage_key,
                "url": f.url,
                "size": None if pd.isna(f.file_size) else int(f.file_size),
                "sha": f.checksum,
                "format": fmt,
                "stems": stems[f.fid] | {PurePosixPath(f.url).stem.lower()},
            }
    by_id = {
        k: t[k].set_index("dataset_id").to_dict("index") for k in ("uc", "mu", "te")
    }
    urls = t["li"].groupby("source_page_id").url.agg(lambda u: sorted(set(u)))
    item = t["ng"].set_index("ngmdb_id").to_dict("index")
    ds["nid"] = ds.source_url.str.extract(r"proddesc_(\d+)")[0]

    out, left_out = [], Counter()
    for nid, g in ds.groupby("nid"):
        g = g.sort_values("feature_count", ascending=False)
        it, top = item.get(int(nid), {}), g.iloc[0]
        pages = urls.get(top.source_page_id, [])
        title = it.get("title") or top.title
        year = year_of(it.get("publication_year")) or year_of(top.publication_date)
        publisher = it.get("publisher") or top.publisher
        box = [
            g.bbox_minx.min(),
            g.bbox_miny.min(),
            g.bbox_maxx.max(),
            g.bbox_maxy.max(),
        ]
        base = {
            "publisher_urls": " | ".join(pages),
            "source_url": top.source_url,
            "doi": "",
            "publisher": publisher,
            "map_scale": it.get("map_scale") or top.map_scale,
        }
        keys = ("bbox_minx", "bbox_miny", "bbox_maxx", "bbox_maxy")
        status, basis, cand = match(
            base | {"title": title, "year": year} | dict(zip(keys, box))
        )
        # a record of several maps: does Macrostrat hold some of them singly?
        singly = 0
        if len(g) > 1 and status != "present":
            for r in g.itertuples():
                s, _, c = match(
                    base
                    | {"title": r.title, "year": year_of(r.publication_date)}
                    | {k: getattr(r, k) for k in keys}
                )
                singly += s == "present"
                if s == "present" and status == "likely_missing":
                    status, basis, cand = "check_first", "one of its maps", c
        left_out[status] += 1
        if status == "present":
            continue

        # files
        pool, lay = {}, Counter()
        for i in g.id:
            pool |= files[i]
            lay.update(layers[i])
        fams = set(g.schema_family.dropna())
        gems = bool(fams & {"gems", "gems_partial", "ncgmp09", "ak_gems"})
        srcs, sure = pick_sources(list(pool.values()), lay, gems)
        main_f = srcs[0]
        fmt = main_f["format"]

        # units and legend, over all the record's maps
        units = sum(by_id["mu"].get(i, {}).get("units", 0) for i in g.id)
        described = sum(by_id["mu"].get(i, {}).get("described", 0) for i in g.id)
        n_poly = int(g.feature_count.sum())

        def rate(col):
            pairs = [
                (float(by_id["uc"][i][col]), n)
                for i, n in zip(g.id, g.feature_count)
                if i in by_id["uc"] and pd.notna(by_id["uc"][i][col])
            ]
            w = sum(n for _, n in pairs)
            return sum(v * n for v, n in pairs) / w if w else 0.0

        joined, desc = rate("match_rate"), rate("description_rate_with_groups")

        # effort
        pts, why = 0, []

        def add(n, reason):
            nonlocal pts
            pts += n
            why.append(f"{reason} (+{n})" if n else reason)

        tried = trial.get(nid, "")
        gems_db = fmt in FORMAT_RANK[:2]
        if tried:
            add(1 if "workaround" in tried else 0, f"trial {tried.split(':')[0]}")
        elif fams & {"gems"} and gems_db:
            add(0, "GeMS database: Macrostrat's gems pipeline applies")
        elif gems and gems_db:
            add(1, "near-GeMS database: gems pipeline may need renames")
        elif fmt in ("file geodatabase", "GeoPackage", "shapefile"):
            add(2, f"non-GeMS {fmt}: fields and legend need mapping by hand")
        else:
            add(3, f"{fmt}: convert first, then map fields and legend")
        if desc < 0.2:
            add(2, "almost no unit descriptions found")
        elif desc < 0.8:
            add(1, f"descriptions for {desc:.0%} of unit codes")
        if joined < 0.8 and desc >= 0.2:
            add(1, f"only {joined:.0%} of polygon unit codes match a legend entry")
        if len(g) > 1:
            n = 2 if len(g) > 10 else 1
            add(n, f"{len(g)} maps in one record to split or load together")
        if nid in issues and nid not in RIGHTS_ONLY:
            add(4, f"known problem: {issues[nid]}")
        if len(lay) > 1 and len(g) == 1:
            add(1, f"polygons spread over {len(lay)} layers")
        effort = "Low" if pts <= 1 else "Medium" if pts <= 3 else "High"

        terms = [by_id["te"].get(i, {}) for i in g.id]
        worst = max(
            terms, key=lambda x: TERMS_ORDER.index(x.get("terms_class") or "unknown")
        )
        notes = []
        if "superseded" in title.lower():
            notes.append("title says superseded")
        if singly:
            notes.append(f"{singly} of its {len(g)} maps matched in Macrostrat")
        if not sure:
            notes.append("several archives could hold the polygons; check the S3 link")
        if nid in RIGHTS_ONLY:
            notes.append(issues[nid])
        out.append(
            {
                "ngmdb_id": int(nid),
                "title": " ".join(title.split()),
                "publisher": publisher,
                "year": year,
                "map_scale": base["map_scale"],
                "map_type": "/".join(sorted(set(g.classification.dropna()))),
                "macrostrat_status": status,
                "macrostrat_candidate": cand,
                "match_basis": basis,
                "effort": effort,
                "effort_points": pts,
                "effort_reasons": "; ".join(why),
                "trial_ingest": tried,
                "terms_class": worst.get("terms_class") or "unknown",
                # a leading dash reads as a formula in a spreadsheet
                "terms_evidence": " ".join(
                    (worst.get("evidence") or "").split()
                ).lstrip("-=+@ ")[:300],
                "source_format": fmt,
                "schema_family": "/".join(sorted(fams)),
                "maps_in_record": len(g),
                "polygons": n_poly,
                "map_units": units,
                "map_units_described": described,
                "s3_source_archive": f"s3://{bucket}/{main_f['key']}",
                "source_archive_mb": round(main_f["size"] / 1e6, 1)
                if main_f["size"]
                else "",
                "other_gis_files": len(srcs) - 1,
                "s3_rocktalk_polygons": f"s3://{bucket}/{top.s3_feature_key}",
                "source_download_url": direct(main_f["url"]),
                "source_page_url": direct(pages[0]) if pages else "",
                "ngmdb_url": top.source_url,
                "bbox_wsen": ",".join(f"{v:.4f}" for v in box),
                "notes": "; ".join(notes),
                "_sha": main_f["sha"],
                "triage_decision": "",
                "reviewer": "",
                "reviewer_notes": "",
            }
        )

    shared = defaultdict(list)
    for r in out:
        if r["_sha"]:
            shared[r["_sha"]].append(r["ngmdb_id"])
    for r in out:
        others = [n for n in shared.get(r.pop("_sha"), []) if n != r["ngmdb_id"]]
        if others:
            more = f" and {len(others) - 5} more" if len(others) > 5 else ""
            s = ", ".join(map(str, others[:5])) + more
            r["notes"] = "; ".join(
                filter(None, [r["notes"], f"same archive as NGMDB {s}"])
            )

    rank = {"likely_missing": 0, "listed_no_data": 1, "check_first": 2}
    out.sort(
        key=lambda r: (
            rank[r["macrostrat_status"]],
            r["effort_points"],
            TERMS_ORDER.index(r["terms_class"]),
            r["publisher"],
            r["title"],
        )
    )
    with OUT.open("w", newline="", encoding="utf-8-sig") as f:  # BOM: for Excel
        w = csv.DictWriter(f, fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)

    print(
        f"{len(out)} records -> {OUT}; all {sum(left_out.values())}: {dict(left_out)}"
    )
    d = pd.DataFrame(out)
    print(pd.crosstab(d.macrostrat_status, d.effort))
    print(pd.crosstab(d.terms_class, d.effort))


if __name__ == "__main__":
    main()
