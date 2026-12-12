"""Step 2: which RockTalk GeMS datasets does Macrostrat already hold?

Reads rocktalk_gems.csv and Macrostrat's public source lists (GET only):

  prod  https://macrostrat.org/api/v2/defs/sources?all&format=geojson_bare
  dev   https://dev.macrostrat.org/api/pg/sources_metadata   (the table behind
        https://dev.macrostrat.org/dev/map/sources; includes is_finalized)

and writes coverage_match.csv. Matching, first hit wins:

  1. id        a shared identifier: DOI, handle, USGS Pubs path, NGMDB id,
               or AZGS library collection id
  2. url       the same URL after normalising
  3. title     normalised title, plus year and publisher
  4. bbox      footprints overlap > 80% both ways at a similar scale.
               Flagged `review`, never counted as a match.

A title match whose year or publisher disagrees is also `review`.

    uv run python demo/macrostrat/match_coverage.py [--refresh]
"""

import csv
import json
import re
import sys
import unicodedata
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).parent
CACHE = HERE / "cache"
SOURCES = {
    "prod": "https://macrostrat.org/api/v2/defs/sources?all&format=geojson_bare",
    "dev": "https://dev.macrostrat.org/api/pg/sources_metadata",
}

ID_PATTERNS = [
    ("doi", re.compile(r"\b(10\.\d{4,9}/[^\s|\"<>,;]+)", re.I)),
    ("handle", re.compile(r"handle(?:\.net)?/(\d{4,6}/\d+)", re.I)),
    ("ngmdb", re.compile(r"proddesc_(\d+)", re.I)),
    ("azgs", re.compile(r"\b(A[A-Z]{3}-\d{10,}-\d+)\b")),
    ("usgspubs", re.compile(r"pubs\.(?:er\.)?usgs\.gov/publication/([a-z0-9]+)", re.I)),
    (
        "usgspubs",
        re.compile(
            r"pubs\.usgs\.gov/((?:sim|imap|of|mf|gq|pp|sir|ds|bul)/[\w/.-]+)", re.I
        ),
    ),
]


def identifiers(*fields) -> set[str]:
    blob = " ".join(str(f) for f in fields if f)
    out = set()
    for kind, rx in ID_PATTERNS:
        for m in rx.findall(blob):
            v = m.lower().rstrip("./)")
            if kind == "usgspubs":
                v = re.sub(r"/(index\.html?)?$", "", v)
            out.add(f"{kind}:{v}")
    return out


def norm_url(u: str) -> str:
    u = re.sub(r"^https?://(www\.)?", "", (u or "").strip().lower())
    return re.sub(r"[/#?]+$", "", u)


def norm_title(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode()
    t = t.lower()
    t = re.sub(r"\[?\(?\bv(?:ersion|\.)?\s*\d+(\.\d+)*\)?\]?", " ", t)  # v. 2.0
    t = re.sub(r"7\s*1/2|7\.5", "75", t)
    t = re.sub(r"\bminute\b|\bquadrangles?\b|\bquads?\b", " ", t)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


PUBLISHER_HINTS = {
    "Arizona Geological Survey": ("azgs", "arizona", "10150/"),
    "U.S. Geological Survey": ("usgs", "u.s. geological survey"),
}


def publisher_agrees(publisher: str, src: dict) -> bool:
    blob = " ".join(
        str(src.get(k) or "") for k in ("ref_source", "url", "isbn_doi", "slug", "name")
    ).lower()
    hints = PUBLISHER_HINTS.get(publisher)
    if hints is None:  # the publisher's distinctive words
        words = [
            w
            for w in re.findall(r"[a-z]{4,}", publisher.lower())
            if w
            not in (
                "geological",
                "survey",
                "bureau",
                "division",
                "department",
                "geology",
                "resources",
                "state",
                "university",
                "mineral",
                "mines",
                "natural",
            )
        ]
        hints = tuple(words[:2]) or (publisher.lower(),)
    return any(h in blob for h in hints)


def scale_class(denominator) -> str | None:
    """Macrostrat's scale words for a 1:N denominator."""
    if not denominator:
        return None
    n = int(denominator)
    return (
        "large"
        if n <= 250_000
        else "medium"
        if n <= 1_000_000
        else "small"
        if n <= 5_000_000
        else "tiny"
    )


def geom_bbox(geom) -> tuple | None:
    if not geom:
        return None
    xs, ys = [], []

    def walk(c):
        if not c:
            return
        if isinstance(c[0], (int, float)):
            xs.append(c[0])
            ys.append(c[1])
        else:
            for x in c:
                walk(x)

    walk(geom["coordinates"])
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def overlap(a, b) -> float:
    """Intersection over the larger box: 1.0 only for the same footprint."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0

    def area(r):
        return (r[2] - r[0]) * (r[3] - r[1])

    big = max(area(a), area(b))
    return w * h / big if big else 0.0


def fetch(name: str, refresh: bool) -> Path:
    CACHE.mkdir(exist_ok=True)
    path = CACHE / f"{name}_sources_match.json"
    if refresh or not path.exists():
        req = urllib.request.Request(
            SOURCES[name], headers={"User-Agent": "coverage-check/0.1"}
        )
        with urllib.request.urlopen(req, timeout=300) as r:
            path.write_bytes(r.read())
    return path


def macrostrat_sources(refresh: bool) -> list[dict]:
    """One row per (environment, source_id)."""
    out = []
    prod = json.loads(fetch("prod", refresh).read_text())
    for f in prod["features"]:
        s = dict(
            f["properties"],
            env="prod",
            bbox=geom_bbox(f["geometry"]),
            is_finalized=True,
            slug=None,
            license=None,
        )
        out.append(s)
    for s in json.loads(fetch("dev", refresh).read_text()):
        s = dict(s, env="dev", bbox=geom_bbox(s.pop("web_geom", None)))
        out.append(s)
    for s in out:
        s["ids"] = identifiers(s.get("url"), s.get("isbn_doi"), s.get("ref_source"))
        s["nurl"] = norm_url(s.get("url"))
        s["ntitle"] = norm_title(s.get("ref_title") or s.get("name"))
        s["scale_class"] = s.get("scale") or scale_class(s.get("scale_denominator"))
    return out


def match(r: dict, by_id, by_url, by_title, sources):
    """-> (status, basis, [sources], note)"""
    ids = identifiers(r["publisher_urls"], r["source_url"], r["doi"])
    hits = {id(s): s for i in ids for s in by_id.get(i, [])}
    if hits:
        shared = sorted(ids & set().union(*(s["ids"] for s in hits.values())))
        return "present", "id", list(hits.values()), " ".join(shared)

    urls = {norm_url(u) for u in (r["publisher_urls"] or "").split(" | ") if u}
    urls.add(norm_url(r["source_url"]))
    hits = {id(s): s for u in urls for s in by_url.get(u, [])}
    if hits:
        return "present", "url", list(hits.values()), ""

    nt = norm_title(r["title"])
    cands = by_title.get(nt, []) if len(nt) > 15 else []
    if cands:
        good = [
            s
            for s in cands
            if str(s.get("ref_year") or "")[:4] == r["year"][:4]
            and publisher_agrees(r["publisher"], s)
        ]
        if good:
            return "present", "title+year+publisher", good, ""
        return "review", "title", cands, "same title; year or publisher differs"

    if r["bbox_minx"]:
        box = tuple(
            float(r[k]) for k in ("bbox_minx", "bbox_miny", "bbox_maxx", "bbox_maxy")
        )
        m = re.search(r"1:([\d,]+)", r["map_scale"] or "")
        sc = scale_class(m.group(1).replace(",", "")) if m else None
        near = []
        for s in sources:
            if s["bbox"] and (sc is None or s["scale_class"] in (None, sc)):
                o = overlap(box, s["bbox"])
                if o > 0.8:
                    near.append((o, s))
        if near:
            near.sort(key=lambda t: -t[0])
            return (
                "review",
                "bbox",
                [s for _, s in near[:5]],
                "bbox overlap " + ", ".join(f"{o:.2f}" for o, _ in near[:5]),
            )
    return "missing", "", [], ""


def main():
    refresh = "--refresh" in sys.argv
    rows = list(csv.DictReader((HERE / "rocktalk_gems.csv").open()))
    sources = macrostrat_sources(refresh)
    by_id, by_url, by_title = defaultdict(list), defaultdict(list), defaultdict(list)
    for s in sources:
        for i in s["ids"]:
            by_id[i].append(s)
        if s["nurl"]:
            by_url[s["nurl"]].append(s)
        if s["ntitle"]:
            by_title[s["ntitle"]].append(s)

    out = []
    for r in rows:
        status, basis, hits, note = match(r, by_id, by_url, by_title, sources)
        envs = sorted({s["env"] for s in hits})
        dev = [s for s in hits if s["env"] == "dev"]
        out.append(
            {
                "ngmdb_id": r["ngmdb_id"],
                "dataset_id": r["dataset_id"],
                "publisher": r["publisher"],
                "title": r["title"],
                "year": r["year"],
                "map_scale": r["map_scale"],
                "schema_family": r["schema_family"],
                "terms_class": r["terms_class"],
                "feature_count": r["feature_count"],
                "status": status,
                "match_basis": basis,
                # where Macrostrat holds it: prod = public, dev = dev.macrostrat.org
                "macrostrat_env": "+".join(envs),
                "dev_finalized": (
                    ""
                    if not dev
                    else "yes"
                    if all(s.get("is_finalized") for s in dev)
                    else "no"
                ),
                "macrostrat_source_ids": " ".join(
                    f"{s['env']}:{s['source_id']}" for s in hits
                ),
                "macrostrat_slugs": " ".join(
                    sorted({s["slug"] for s in hits if s.get("slug")})
                ),
                "macrostrat_title": (
                    hits[0].get("ref_title") or hits[0].get("name") or ""
                )
                if hits
                else "",
                "macrostrat_features": " ".join(
                    str(s.get("features") or "") for s in hits
                ),
                "macrostrat_license": " | ".join(
                    sorted({s["license"] for s in hits if s.get("license")})
                ),
                "note": note,
            }
        )
    dest = HERE / "coverage_match.csv"
    with dest.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)

    print(f"{len(out)} datasets -> {dest}")
    print(
        f"Macrostrat sources: prod {sum(s['env'] == 'prod' for s in sources)}, "
        f"dev {sum(s['env'] == 'dev' for s in sources)}"
    )
    tot = Counter(o["status"] for o in out)
    print("all publishers:", dict(tot))
    print(f"\n{'publisher':50} {'missing':>7} {'present':>7} {'review':>6}")
    per = defaultdict(Counter)
    for o in out:
        per[o["publisher"]][o["status"]] += 1
    for pub, c in sorted(per.items(), key=lambda kv: -sum(kv[1].values())):
        print(f"{pub[:50]:50} {c['missing']:7} {c['present']:7} {c['review']:6}")

    az = [o for o in out if o["publisher"] == "Arizona Geological Survey"]
    print(f"\nArizona: {len(az)} GeMS datasets")
    print("  status:", dict(Counter(o["status"] for o in az)))
    print("  basis:", dict(Counter(o["match_basis"] or "-" for o in az)))
    print(
        "  where:",
        dict(
            Counter(
                (o["macrostrat_env"] or "-")
                + ("" if o["dev_finalized"] != "no" else " (dev not finalized)")
                for o in az
            )
        ),
    )
    review = sum(o["status"] == "review" for o in az) / len(az)
    print(f"  review share: {review:.1%}")
    print(
        "  missing x terms:",
        dict(Counter(o["terms_class"] for o in az if o["status"] == "missing")),
    )


if __name__ == "__main__":
    main()
