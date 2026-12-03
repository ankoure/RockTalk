"""Corpus report: how many FGDC metadata files enumerate the unit column (#5).

Triage sampled three FGDC files (USGS of06_1276_1a.txt, USGS I-1420
platte.txt, AKDGGS PIR2002-1C.txt) and found no Enumerated_Domain_Value at
all, so before relying on ``fgdc_metadata`` descriptions this measures it:
for every FGDC file (XML or indented text) in every archive, count the
attributes, the attributes with an enumerated domain, and whether the
*unit* attribute has one with definitions.

The unit attribute is the dataset's ``unit_column`` when known (corpus
mode), else any attribute named like a unit-code column (MapUnit, PTYPE,
GLG_SYM, UnitSymbol, ...).

Run:
    uv run python rocktalk/ingest/fgdc_edom_report.py a.zip dir/ metadata.xml   # local files
    uv run python rocktalk/ingest/fgdc_edom_report.py --corpus [--limit N]      # DB + S3
    ... --csv out.csv   # one row per FGDC file as well as the summary
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

if __package__ in (
    None,
    "",
):  # run as rocktalk/ingest/fgdc_edom_report.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ingest import detect_schema
import s3_cache
from ingest import sidecars


log = logging.getLogger("fgdc_edom_report")

# Attribute labels that name a unit-code column: the families' unit columns
# plus anything unit/symbol/label-ish (MD BENED's UNIT_LABEL, ...).
UNIT_LABELS = {c.lower() for f in detect_schema.FAMILIES for c in f.unit_columns}
UNIT_LABEL_RE = re.compile(
    r"unit|sym|ptype|label|glg|lithcode|formation", re.IGNORECASE
)


def _is_unit_label(label: str) -> bool:
    return label.lower() in UNIT_LABELS or bool(UNIT_LABEL_RE.search(label))


@dataclass
class FileStats:
    origin: str
    path: str
    attributes: int
    attributes_with_edom: int
    edom_values: int
    unit_attribute: str | None
    unit_edom_values: int
    unit_edom_with_definitions: int


def scan_text(
    text: str, origin: str, path: str, unit_column: str | None = None
) -> FileStats:
    domains = sidecars.parse_fgdc_domains(text)
    if unit_column:
        cands = [k for k in domains if k.lower() == unit_column.lower()]
    else:
        cands = [k for k in domains if _is_unit_label(k)]
    # The candidate with the largest enumerated domain, if any has one.
    unit = max(cands, key=lambda k: len(domains[k]), default=None)
    pairs = domains.get(unit, []) if unit else []
    return FileStats(
        origin=origin,
        path=path,
        attributes=len(domains),
        attributes_with_edom=sum(1 for v in domains.values() if v),
        edom_values=sum(len(v) for v in domains.values()),
        unit_attribute=unit,
        unit_edom_values=len(pairs),
        unit_edom_with_definitions=sum(1 for _, d in pairs if d),
    )


def scan_root(
    root: Path, origin: str, unit_column: str | None = None
) -> list[FileStats]:
    out = []
    for m in sidecars.build_manifest(root):
        if m.kind != "xml-fgdc":
            continue
        p = root / m.path if root.is_dir() else root
        out.append(scan_text(sidecars._read_text(p), origin, m.path, unit_column))
    return out


def summarize(stats: list[FileStats]) -> dict:
    n = len(stats)
    return {
        "fgdc_files": n,
        "origins": len({s.origin for s in stats}),
        "files_with_any_edom": sum(1 for s in stats if s.attributes_with_edom),
        "files_with_unit_attribute": sum(1 for s in stats if s.unit_attribute),
        "files_with_unit_edom": sum(1 for s in stats if s.unit_edom_values),
        "files_with_unit_edom_definitions": sum(
            1 for s in stats if s.unit_edom_with_definitions
        ),
        "share_with_unit_edom_definitions": round(
            sum(1 for s in stats if s.unit_edom_with_definitions) / n, 3
        )
        if n
        else 0.0,
    }


def _local(paths: list[Path]) -> list[FileStats]:
    from ingest import ingest_features as ing  # archive expansion (zip / tar / .tar.Z)

    stats: list[FileStats] = []
    work = Path(tempfile.mkdtemp(prefix="edom_"))
    try:
        for i, p in enumerate(paths):
            root = ing.expand_archive(Path(p), work / f"src_{i}")
            stats += scan_root(root, str(p))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return stats


def _corpus(limit: int | None) -> list[FileStats]:
    """Every downloaded non-document file of every dataset, from S3."""
    import boto3
    from dotenv import load_dotenv
    from sqlalchemy import create_engine, text

    from ingest import ingest_features as ing

    load_dotenv()
    connection, bucket = os.getenv("CONNECTION_STRING"), os.getenv("BUCKET_NAME")
    if not (connection and bucket):
        raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")
    profile = os.getenv("AWS_PROFILE")
    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    s3 = session.client("s3")
    engine = create_engine(connection)
    with engine.connect() as conn:
        rows = (
            conn.execute(
                text("""
            SELECT DISTINCT ON (fr.id) fr.id, fr.url, fr.storage_key, fr.file_type,
                   d.unit_column
              FROM dataset_file df
              JOIN filereference fr ON fr.id = df.filereference_id
              JOIN dataset d ON d.id = df.dataset_id
             WHERE fr.status = 'downloaded' AND fr.storage_key IS NOT NULL
             ORDER BY fr.id
        """)
            )
            .mappings()
            .all()
        )
    rows = [r for r in rows if not ing._is_document(r)][:limit]

    stats: list[FileStats] = []
    for n, r in enumerate(rows, 1):
        work = Path(tempfile.mkdtemp(prefix="edom_"))
        try:
            local = ing._download_from_s3(s3, bucket, r["storage_key"], work / "dl")
            root = ing.expand_archive(local, work / "x")
            stats += scan_root(root, r["url"], r["unit_column"])
        except Exception as e:
            log.warning("skipping %s: %s", r["url"], e)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if n % 25 == 0:
            log.info("%d/%d files, %d FGDC so far", n, len(rows), len(stats))
    return stats


def main():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "paths", nargs="*", type=Path, help="archives, directories or metadata files"
    )
    ap.add_argument(
        "--corpus", action="store_true", help="scan every downloaded file (DB + S3)"
    )
    ap.add_argument("--limit", type=int, help="corpus mode: at most N files")
    ap.add_argument("--csv", type=Path, help="also write one row per FGDC file here")
    args = ap.parse_args()
    if not (args.paths or args.corpus):
        ap.error("give paths or --corpus")

    stats = _corpus(args.limit) if args.corpus else _local(args.paths)
    if args.csv:
        with open(args.csv, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(FileStats.__dataclass_fields__))
            w.writeheader()
            w.writerows(asdict(s) for s in stats)
    json.dump(summarize(stats), sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    with s3_cache.exit_on_cap():
        main()
