"""Step 1: list RockTalk's ingested GeMS datasets.

Reads the RockTalk catalog in a read-only session and writes
rocktalk_gems.csv next to this file.

    uv run python demo/macrostrat/inventory.py
"""

import csv
import os
import re
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

HERE = Path(__file__).parent
OUT = HERE / "rocktalk_gems.csv"

SQL = """
WITH d AS (
    SELECT * FROM dataset
     WHERE status = 'ingested' AND schema_family IN ('gems', 'gems_partial')
), files AS (
    SELECT df.dataset_id, fr.id, fr.url, fr.storage_key, fr.file_type,
           fr.file_size, fr.checksum,
           EXISTS (SELECT 1 FROM archive_member a
                    WHERE a.filereference_id = fr.id
                      AND a.kind IN ('gdb', 'gdb-dir')) AS has_gdb
      FROM dataset_file df
      JOIN filereference fr ON fr.id = df.filereference_id
     WHERE df.dataset_id IN (SELECT id FROM d)
       AND fr.status = 'downloaded' AND fr.storage_key IS NOT NULL
), gdb AS (
    -- the geodatabase archive: one whose members include a .gdb, the
    -- publisher's own <name>.gdb.zip first, then the largest
    SELECT DISTINCT ON (dataset_id) *,
           count(*) OVER (PARTITION BY dataset_id) AS gdb_archives
      FROM files WHERE has_gdb
     ORDER BY dataset_id, (file_type = 'gdb.zip') DESC, file_size DESC NULLS LAST
), links AS (
    SELECT d.id AS dataset_id,
           string_agg(DISTINCT COALESCE(p.resolved_url, p.url), ' | ') AS urls
      FROM d
      JOIN link l ON l.source_page_id = d.source_page_id
      JOIN page p ON p.id = l.destination_page_id
     WHERE p.url NOT LIKE '%ngmdb.usgs.gov/ngm-bin/%'
     GROUP BY d.id
), units AS (
    SELECT dataset_id, count(*) AS units,
           count(*) FILTER (WHERE COALESCE(description, '') <> '') AS described
      FROM map_unit_best WHERE dataset_id IN (SELECT id FROM d)
     GROUP BY dataset_id
)
SELECT d.id AS dataset_id,
       substring(d.source_url FROM 'proddesc_(\\d+)')::int AS ngmdb_id,
       d.title, d.authors, d.publisher, d.series,
       COALESCE(i.publication_year::text, d.publication_date) AS year,
       d.map_scale, d.source_url, links.urls AS publisher_urls,
       d.bbox_minx, d.bbox_miny, d.bbox_maxx, d.bbox_maxy,
       d.feature_count, d.schema_family, d.classification, d.source_crs,
       units.units AS unit_count, units.described AS units_described,
       t.terms_class, t.basis AS terms_basis, t.evidence AS terms_evidence,
       gdb.storage_key AS gdb_s3_key, gdb.checksum AS gdb_sha256,
       gdb.file_size AS gdb_bytes, gdb.gdb_archives
  FROM d
  LEFT JOIN ngmdb_item i
         ON i.ngmdb_id = substring(d.source_url FROM 'proddesc_(\\d+)')::int
  LEFT JOIN dataset_terms t ON t.dataset_id = d.id
  LEFT JOIN gdb ON gdb.dataset_id = d.id
  LEFT JOIN links ON links.dataset_id = d.id
  LEFT JOIN units ON units.dataset_id = d.id
 ORDER BY d.publisher, d.title
"""

DOI_RE = re.compile(r"(?:doi\.org/|doi:)\s*(10\.\d{4,9}/[^\s|\"<>]+)", re.I)
HANDLE_RE = re.compile(r"handle(?:\.net)?/(\d+/\d+)", re.I)


def doi_of(*fields) -> str:
    """A DOI, or failing that a handle (as hdl:<prefix>/<n>), from any URL field."""
    blob = " ".join(f for f in fields if f)
    if m := DOI_RE.search(blob):
        return m.group(1).rstrip(".,)")
    if m := HANDLE_RE.search(blob):
        return "hdl:" + m.group(1)
    return ""


def main():
    load_dotenv()
    eng = create_engine(
        os.environ["CONNECTION_STRING"],
        connect_args={
            "options": "-c default_transaction_read_only=on "
            "-c search_path=rocktalk,public"
        },
    )
    with eng.connect() as conn:
        rows = [dict(r) for r in conn.execute(text(SQL)).mappings()]
    for r in rows:
        r["doi"] = doi_of(r["publisher_urls"], r["source_url"])
        if r["terms_evidence"]:
            r["terms_evidence"] = " ".join(r["terms_evidence"].split())
    cols = list(rows[0])
    cols.insert(cols.index("publisher_urls") + 1, cols.pop(cols.index("doi")))
    with OUT.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)

    print(f"{len(rows)} datasets -> {OUT}")
    by_pub = Counter(r["publisher"] for r in rows)
    ok = Counter(
        r["publisher"]
        for r in rows
        if r["terms_class"] in ("public_domain", "attribution")
    )
    nogdb = Counter(r["publisher"] for r in rows if not r["gdb_s3_key"])
    print(f"{'publisher':55} {'gems':>5} {'terms ok':>8} {'no gdb':>6}")
    for pub, n in by_pub.most_common():
        print(f"{pub[:55]:55} {n:5} {ok[pub]:8} {nogdb[pub]:6}")
    print(f"{'TOTAL':55} {len(rows):5} {sum(ok.values()):8} {sum(nogdb.values()):6}")


if __name__ == "__main__":
    main()
