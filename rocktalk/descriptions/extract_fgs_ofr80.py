"""Florida state geologic map unit descriptions from Open-File Report 80 (#25).

NGMDB record 54101 is FGS Map Series 146, the 2001 Geologic Map of the
State of Florida, "[See report at Open-File Report 80.]". Its GIS is the
ArcGIS layer FGS_PUBLIC/MapServer/6 (schema family `fgs`), which has a
code, name, age and rock list per unit but no description. OFR 80, "Text
to accompany the geologic map of Florida" (Scott, 2001), describes every
map unit in one prose entry, under System / Series / Stage headings:

    Upper Eocene- Priabonian Stage
    To - Ocala Limestone- Dall and Harris (1892) referred to the ...

This writes one `pdf_text` map_unit row per layer code from those entries,
through `extract_pdf_dmu.write_map_units` (same row shape as #6).

The generic extractor finds about 25 of the 37 codes here: it needs a
space before the dash ('Ocala Limestone- Dall' is missed), and the scan's
OCR misreads underlined codes ('The' for Thc, 'TOuc' for TQuc, 'Q!!' for
Qa, and 'Q!! Qbd Q!!: .Q!' for the one entry covering Qu, Qbd, Qal and
Qtr). Entries are resolved against the layer's codes, in passes:

  1. exact     the head's code is a layer code
  2. ocr       an O->Q / e->c look-alike is a layer code whose layer name
               shares a word with the entry name ('The' + Coosawhatchie)
  3. name      the only undescribed layer code whose layer name is
               contained in the entry name ('Anastasia Formation' -> Qa)
  4. cited     a head whose codes are unreadable takes the undescribed
               codes cited in its body ('... deposits (Qal)'), when there
               are exactly as many as unreadable codes

Only the lithostratigraphic section is read (from "LITHOSTRATIGRAPHIC
UNITS" to "REFERENCES"); a heading ends the entry before it, so a
Series' introductory prose is never attached to a unit.

Usage:
    # Local: OFR 80 and the layer (GeoJSON export or any OGR source)
    python rocktalk/descriptions/extract_fgs_ofr80.py OFR80.pdf --gis arcgis_layer.geojson

    # Database: every `fgs` dataset that has OFR 80 among its files.
    # Run after ingest_features.py (codes come from its attribute rows).
    python rocktalk/descriptions/extract_fgs_ofr80.py [--dataset-id UUID] [--dry-run]
"""

from __future__ import annotations

import argparse
import itertools
import json
import logging
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pymupdf

if __package__ in (
    None,
    "",
):  # run as rocktalk/descriptions/extract_fgs_ofr80.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import s3_cache
from descriptions.extract_pdf_dmu import (
    UnitRow,
    _name_tokens,
    codes_from_gis,
    write_map_units,
)
from units.unit_codes import normalize_unit_code


log = logging.getLogger("extract_fgs_ofr80")

OFR80_URL_RE = re.compile(r"/FGS_Publications/OFR/OFR0*80\.pdf$", re.IGNORECASE)

_START_RE = re.compile(r"^LITHOSTRATIGRAPHIC UNITS$")
_END_RE = re.compile(r"^REFERENCES$")
_RUNNING_HEAD_RE = re.compile(
    r"^(FLORIDA GEOLOGICAL SURVEY|OPEN FILE REPORT NO\. ?80)$"
)
_PAGE_NUMBER_RE = re.compile(r"^\d{1,3}$")
_SYSTEM_RE = re.compile(r"^[A-Z][A-Z\- ]+ SYSTEMS?$")
# Series / Stage headings start with an epoch or Upper / Middle / Lower,
# so a body line that happens to end in 'Series' never closes an entry.
_EPOCH = r"(?:Upper|Middle|Lower|Paleocene|Eocene|Oligocene|Miocene|Pliocene|Pleistocene|Holocene)\b"
_SERIES_RE = re.compile(rf"^(?P<age>{_EPOCH}[^.]*?)\s+Series$")
_STAGE_RE = re.compile(rf"^(?P<age>{_EPOCH}[^.]*?)\s+Stage$")
# 'To - Ocala Limestone- Dall', 'TQu -', '- Key Largo Limestone - The',
# 'Q!! Qbd Q!!: .Q!- Undifferentiated Quaternary Sediments- Much of'.
_HEAD_RE = re.compile(
    r"^(?P<codes>(?:[^\s-]{1,6}\s+){0,3}[^\s-]{1,6})?\s*-(?:\s+(?P<rest>[A-Z].*)|\s*)$"
)
# Name / description split: the first dash followed by a space. A name
# has no sentence stop, but may abbreviate Saint ('St. Marks Formation').
_NAME_RE = re.compile(
    r"^(?P<name>[A-Z](?:[^.;]|(?<=\bSt)\.){2,90}?)\s*-\s+(?P<body>.+)$", re.S
)
_CITED_RE = re.compile(r"\(([A-Z][A-Za-z]{0,5})\)")
# OCR look-alikes seen in OFR 80's underlined codes.
_LOOKALIKES = {"O": "Q", "0": "Q", "e": "c"}

CONFIDENCE = {"exact": 0.95, "ocr": 0.85, "name": 0.8, "cited": 0.7}


@dataclass
class Line:
    text: str
    page: int  # 1-based
    bbox: list[float]


@dataclass
class Entry:
    codes: list[str]  # code tokens as read (may be OCR garbage)
    text: str  # head remainder + continuation lines
    page: int
    bbox: list[float]
    age_text: str | None
    name: str | None = None
    description: str | None = None
    resolved: dict[str, str] = field(default_factory=dict)  # layer code -> method

    @property
    def unresolved(self) -> int:
        return max(0, len(self.codes) - len(self.resolved))


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------


def read_lines(doc: pymupdf.Document) -> list[Line]:
    """Every text line of the document, in reading order, with its bbox."""
    out = []
    for pno, page in enumerate(doc, start=1):
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                text = "".join(s["text"] for s in line["spans"]).strip()
                if text:
                    out.append(Line(text, pno, [round(v, 1) for v in line["bbox"]]))
    return out


def _clean_age(age: str) -> str:
    return re.sub(r"\s*-\s*", " - ", age).strip()


def _append(text: str, line: str) -> str:
    """Join a continuation line; 'Mollusk-' + 'bearing' -> 'Mollusk-bearing'."""
    if not text:
        return line
    if re.search(r"[A-Za-z]-$", text):
        return text + line
    return f"{text} {line}"


def parse_entries(lines: list[Line]) -> list[Entry]:
    """Unit entries of the lithostratigraphic section, names split off."""
    entries: list[Entry] = []
    current: Entry | None = None
    in_section = False
    series = stage = None
    for ln in lines:
        t = ln.text.replace("·", "").strip()
        if not in_section:
            in_section = bool(_START_RE.match(t))
            continue
        if _END_RE.match(t):
            break
        if (
            _RUNNING_HEAD_RE.match(t)
            or _PAGE_NUMBER_RE.match(t)
            or not re.search(r"[A-Za-z0-9]", t)
        ):
            continue
        heading = _SYSTEM_RE.match(t) or _SERIES_RE.match(t) or _STAGE_RE.match(t)
        if heading:
            current = None
            if _SYSTEM_RE.match(t):
                # TQ units sit under the System heading, before any Series.
                series, stage = re.sub(r"\s+SYSTEMS?$", "", t).title(), None
            elif _SERIES_RE.match(t):
                series, stage = _clean_age(_SERIES_RE.match(t)["age"]), None
            elif _STAGE_RE.match(t):
                stage = _clean_age(_STAGE_RE.match(t)["age"])
            continue
        m = _HEAD_RE.match(t)
        if m:
            current = Entry(
                codes=(m["codes"] or "").split(),
                text=m["rest"] or "",
                page=ln.page,
                bbox=ln.bbox,
                age_text=stage or series,
            )
            entries.append(current)
        elif current is not None:
            current.text = _append(current.text, t)

    out = []
    for e in entries:
        m = _NAME_RE.match(re.sub(r"\s+", " ", e.text).strip())
        if not m:
            log.warning("p%d: no 'Name - description' in entry %r", e.page, e.text[:80])
            continue
        e.name, e.description = m["name"].strip(), m["body"].strip()
        out.append(e)
    return out


# --------------------------------------------------------------------------
# Resolving codes against the layer
# --------------------------------------------------------------------------


def _lookalikes(token: str):
    slots = [(c, _LOOKALIKES[c]) if c in _LOOKALIKES else (c,) for c in token]
    for combo in itertools.product(*slots):
        cand = "".join(combo)
        if cand != token:
            yield cand


def _shares_word(a: str | None, b: str | None) -> bool:
    return bool(_name_tokens(a) & _name_tokens(b))


def resolve(entries: list[Entry], layer: dict[str, str | None]) -> None:
    """Fill ``Entry.resolved`` with layer codes (see the module docstring)."""
    by_norm = {normalize_unit_code(c): c for c in layer}
    taken: set[str] = set()

    def take(e: Entry, code: str, method: str):
        e.resolved[code] = method
        taken.add(code)

    # 1-2: the head's own codes.
    for e in entries:
        for tok in e.codes:
            code = by_norm.get(normalize_unit_code(tok))
            if code and code not in taken:
                take(e, code, "exact")
                continue
            for cand in _lookalikes(tok):
                code = by_norm.get(normalize_unit_code(cand))
                if code and code not in taken and _shares_word(layer[code], e.name):
                    take(e, code, "ocr")
                    break

    # 3: name, for heads with an unreadable code or none at all.
    for e in entries:
        if e.codes and not e.unresolved:
            continue
        have = _name_tokens(e.name)
        hits = [
            c
            for c in layer
            if c not in taken and (want := _name_tokens(layer[c])) and want <= have
        ]
        if len(hits) == 1:
            take(e, hits[0], "name")

    # 4: codes cited in the body fill the remaining unreadable head codes.
    for e in entries:
        if not e.unresolved:
            continue
        cited = [
            by_norm[n]
            for n in dict.fromkeys(
                normalize_unit_code(c) for c in _CITED_RE.findall(e.description or "")
            )
            if n in by_norm and by_norm[n] not in taken
        ]
        if len(cited) == e.unresolved:
            for code in cited:
                take(e, code, "cited")


def extract(
    lines: list[Line], layer: dict[str, str | None]
) -> tuple[list[UnitRow], dict]:
    entries = parse_entries(lines)
    resolve(entries, layer)
    rows = [
        UnitRow(
            unit_code_raw=code,
            unit_code_norm=normalize_unit_code(code),
            name=e.name,
            age_text=e.age_text,
            description=e.description,
            page=e.page,
            bbox=e.bbox,
            extraction_confidence=CONFIDENCE[method],
            match_method=f"ofr80_{method}",
            verified=True,
        )
        for e in entries
        for code, method in e.resolved.items()
    ]
    described = {r.unit_code_raw for r in rows}
    report = {
        "entries": len(entries),
        "layer_codes": len(layer),
        "matched": len(described),
        "by_method": {
            m: sum(1 for e in entries for v in e.resolved.values() if v == m)
            for m in CONFIDENCE
        },
        "unmatched_codes": sorted(set(layer) - described),
        "unresolved_entries": [
            f"p{e.page}: {' '.join(e.codes) or '-'} {e.name}"
            for e in entries
            if e.unresolved or not e.resolved
        ],
        "description_source": "pdf_text",
    }
    return rows, report


def extract_file(
    path: Path, layer: dict[str, str | None]
) -> tuple[list[UnitRow], dict]:
    with pymupdf.open(path) as doc:
        return extract(read_lines(doc), layer)


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

DATASETS_SQL = """
    SELECT DISTINCT d.id AS dataset_id, fr.id AS filereference_id, fr.url, fr.storage_key
      FROM dataset d
      JOIN dataset_file df ON df.dataset_id = d.id
      JOIN filereference fr ON fr.id = df.filereference_id
     WHERE d.schema_family = 'fgs'
       AND fr.status = 'downloaded' AND fr.storage_key IS NOT NULL
"""

LAYER_UNITS_SQL = """
    SELECT unit_code_raw, name FROM map_unit
     WHERE dataset_id = :did AND description_source = 'attribute'
       AND unit_code_raw IS NOT NULL
"""


def run_db(dataset_id: str | None, dry_run: bool) -> list[dict]:
    import boto3
    from dotenv import load_dotenv
    from sqlalchemy import create_engine, text

    load_dotenv()
    connection, bucket = os.getenv("CONNECTION_STRING"), os.getenv("BUCKET_NAME")
    if not (connection and bucket):
        raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")
    profile = os.getenv("AWS_PROFILE")
    s3 = (boto3.Session(profile_name=profile) if profile else boto3.Session()).client(
        "s3"
    )
    engine = create_engine(connection)

    sql, params = DATASETS_SQL, {}
    if dataset_id:
        sql, params = sql + " AND d.id = :did", {"did": dataset_id}
    with engine.connect() as conn:
        refs = [
            r
            for r in conn.execute(text(sql), params).mappings()
            if OFR80_URL_RE.search(r["url"])
        ]
    if not refs:
        log.info("no ingested `fgs` dataset has OFR 80 among its files; nothing to do")
        return []

    results = []
    for ref in refs:
        did = ref["dataset_id"]
        with engine.connect() as conn:
            layer = {
                r.unit_code_raw: r.name
                for r in conn.execute(text(LAYER_UNITS_SQL), {"did": did})
            }
        if not layer:
            results.append(
                {
                    "dataset_id": str(did),
                    "status": "skipped",
                    "reason": "no attribute map_unit rows; run ingest_features.py",
                }
            )
            continue
        with tempfile.TemporaryDirectory(prefix="ofr80_") as tmp:
            local = s3_cache.download_file(
                s3, bucket, ref["storage_key"], Path(tmp) / "OFR80.pdf"
            )
            rows, report = extract_file(local, layer)
        written = 0
        if not dry_run:
            with engine.begin() as conn:
                written = write_map_units(conn, did, ref["filereference_id"], rows)
        results.append(
            {
                "dataset_id": str(did),
                "filereference_id": str(ref["filereference_id"]),
                "written": written,
                "dry_run": dry_run,
                **report,
            }
        )
    return results


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path", nargs="?", help="local OFR 80 PDF")
    ap.add_argument("--gis", help="layer with the unit codes (local mode)")
    ap.add_argument("--layer")
    ap.add_argument("--code-col", default="GEOLOGICUNITCODE")
    ap.add_argument("--name-col", default="GEOLOGICUNITNAME")
    ap.add_argument("--out", help="write rows + report as JSON here (default: stdout)")
    ap.add_argument("--dataset-id", help="only this dataset (database mode)")
    ap.add_argument(
        "--dry-run", action="store_true", help="database mode: write nothing"
    )
    args = ap.parse_args(argv)

    if not args.path:
        print(json.dumps(run_db(args.dataset_id, args.dry_run), indent=2, default=str))
        return 0
    if not args.gis:
        ap.error("a local PDF needs --gis")
    layer = codes_from_gis(args.gis, args.layer, args.code_col, args.name_col).raw
    rows, report = extract_file(Path(args.path), layer)
    payload = json.dumps(
        {"report": report, "units": [asdict(r) for r in rows]}, indent=2
    )
    if args.out:
        Path(args.out).write_text(payload)
        print(json.dumps(report, indent=2))
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    with s3_cache.exit_on_cap():
        sys.exit(main())
