"""Aquifer-system descriptions for Indiana DNR county maps (#21).

Each county's catalog entry (resolvers/indiana_dnr.py) has an "Additional
Text" PDF, a few letter-size pages with the same shape every time::

    **Unconsolidated Aquifer Systems of Adams County, Indiana**
    by ... (author, date, two or three introductory paragraphs)

    **Till Veneer Aquifer System**
    The Till Veneer Aquifer System has the most limited ground-water ...

    **Bluffton Till Aquifer Subsystem**
    Areas where unconsolidated materials are generally greater than ...

    **Registered Significant Ground-Water Withdrawal Facilities**
    **Map Use and Disclaimer Statement**

A bold line is a heading, and the text under it, up to the next heading,
is that aquifer system's description. A heading may wrap onto a second
bold line, and may name two systems ("Wabash River and Tributaries Outwash
Aquifer System / White River and Tributaries Outwash System").

The shapefile never carries the text. Its polygons name their system in
``AQ_SYSTEM`` (or a misspelling of it), and most layers also number it in
``NUM``. Where the county's FGDC metadata documents ``NUM``, that is the
dataset's unit column (tag_unit_columns.py, #155), and the ingester stored
each number's enumerated-domain definition, which is the system's name
again, as the *description* of an ``fgdc_metadata`` row. Elsewhere the name
column is the unit column.

So a unit is a code and its names: the polygons' own, then the FGDC one
(the two can differ: Warrick's metadata calls 0 "Dissected Till and
Residuum", its polygons and its text "Unglaciated Southern Hills and
Lowlands"). Each name is matched to a heading, and the best match wins:

``heading``    the same words ("Aquifer" and "System" don't count;
               "Subsystem" does), in any order;
``base``       the same once a parenthesised qualifier is set aside. The
               maps split "Bluffton Complex" from "Bluffton Complex (over
               buried valley with some potential)", and most texts describe
               the two under one heading;
``combined``   one of the names of a heading that names several;
``fuzzy``      one word misspelt ("Till Veener"), cut short by the DBF
               field ("Backwater Depo") or left out ("Whitewater River
               Outwash" for "Whitewater River Valley Outwash"). These score
               under the review threshold.

Rows go to ``map_unit`` as ``pdf_text`` with ``unit_kind``
``hydrostratigraphic`` and a ``source_locator`` of ``{"extractor":
"indiana_aqsys", "page", "bbox", "heading", "match"}``. The dataset's
``fgdc_metadata`` rows are tagged hydrostratigraphic too, and the name they
hold as a description moves to ``name``; left where it was, a described
row of a better-ranked source, it would hide the text in ``map_unit_best``.

Run:
    uv run python rocktalk/descriptions/indiana_aqsys.py text.pdf --names "Till Veneer;Bluffton Till"
    uv run python rocktalk/descriptions/indiana_aqsys.py --all --dry-run
    uv run python rocktalk/descriptions/indiana_aqsys.py --all
    uv run python rocktalk/descriptions/indiana_aqsys.py --dataset-id <uuid>
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

if __package__ in (None, ""):  # run as rocktalk/descriptions/indiana_aqsys.py
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rocktalk"))

import pymupdf

import connect
import s3_cache
from descriptions.extract_pdf_dmu import (
    DEFAULT_REVIEW_CSV,
    UnitRow,
    upsert_map_unit,
    write_review_queue,
)
from units.unit_codes import normalize_unit_code, unit_value

log = logging.getLogger("indiana_aqsys")

EXTRACTOR = "indiana_aqsys"
CATALOG = "indiana_dnr_aqsys"  # resolvers/indiana_dnr.py CATALOG
UNIT_KIND = "hydrostratigraphic"

CONFIDENCE = {"heading": 0.95, "combined": 0.85, "base": 0.8, "fuzzy": 0.6}
# What a match loses when its heading has the same words in another order.
REORDERED = 0.05


# ---------------------------------------------------------------------------
# The text PDF: headings and the paragraphs under them
# ---------------------------------------------------------------------------


@dataclass
class Section:
    heading: str
    page: int  # 1-based
    bbox: list[float]  # the heading's, PDF points
    paragraphs: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(self.paragraphs)


def _is_bold(span: dict) -> bool:
    return bool(span["flags"] & 16) or "bold" in span["font"].lower()


def _lines(doc) -> list[dict]:
    """Every text line, top to bottom: page (1-based), bbox, text, bold."""
    out = []
    for pno, page in enumerate(doc, start=1):
        rows = []
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", ()):
                text = re.sub(
                    r"\s+", " ", "".join(s["text"] for s in line["spans"])
                ).strip()
                spans = [s for s in line["spans"] if s["text"].strip()]
                if not text:
                    continue
                rows.append(
                    {
                        "page": pno,
                        "bbox": [round(v, 1) for v in line["bbox"]],
                        "text": text,
                        "bold": all(_is_bold(s) for s in spans),
                        "size": max(s["size"] for s in spans),
                    }
                )
        rows.sort(key=lambda r: (round(r["bbox"][1]), r["bbox"][0]))
        out.extend(rows)
    return out


def _join(a: str, b: str) -> str:
    """Two lines of one paragraph: "near-" + "surface" keeps its hyphen.
    Not ``textlines.join_lines``, which needs a lower-case start: a text
    layer also breaks a compound before a capital ("Wisconsin-" / "Age")."""
    return a + b if re.search(r"\w-$", a) else f"{a} {b}"


_SENTENCE_END = re.compile(r"[.:;?!\"”)]$")


def read_sections(path: Path | str) -> list[Section]:
    """The PDF's headings (bold lines; a heading wrapped over two lines is
    one) with the paragraphs that follow each."""
    with pymupdf.open(path) as doc:
        lines = _lines(doc)
    sections: list[Section] = []
    prev = None
    for ln in lines:
        gap = (
            ln["bbox"][1] - prev["bbox"][3]
            if prev is not None and prev["page"] == ln["page"]
            else None
        )
        if ln["bold"]:
            if (
                sections
                and prev is not None
                and prev["bold"]
                and gap is not None
                and gap < ln["size"]
            ):  # the heading's second line
                s = sections[-1]
                s.heading = f"{s.heading} {ln['text']}"
                b = s.bbox
                s.bbox = [
                    min(b[0], ln["bbox"][0]),
                    b[1],
                    max(b[2], ln["bbox"][2]),
                    ln["bbox"][3],
                ]
            else:
                sections.append(Section(ln["text"], ln["page"], list(ln["bbox"])))
        elif sections and not re.fullmatch(r"\d+", ln["text"]):  # not a page number
            paras = sections[-1].paragraphs
            new_page = prev is not None and prev["page"] != ln["page"]
            carries_on = paras and (
                (gap is not None and gap < 0.6 * ln["size"])
                or (new_page and not _SENTENCE_END.search(paras[-1]))
            )
            if carries_on and not prev["bold"]:
                paras[-1] = _join(paras[-1], ln["text"])
            else:
                paras.append(ln["text"])
        prev = ln
    return sections


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

_QUALIFIER_RE = re.compile(r"\(([^)]*)\)")
_NOISE = {"aquifer", "aquifers", "system", "systems"}


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in _NOISE)


@dataclass(frozen=True)
class Name:
    """An aquifer system's name as its words: ``full`` with a parenthesised
    qualifier's words, ``base`` without, ``parts`` the base split at '/'."""

    full: tuple[str, ...]
    base: tuple[str, ...]
    parts: tuple[tuple[str, ...], ...]

    @property
    def qualified(self) -> bool:
        return self.full != self.base


def parse_name(text: str | None) -> Name | None:
    if not text or not text.strip():
        return None
    bare = _QUALIFIER_RE.sub(" ", text)
    base = _tokens(bare)
    if not base:
        return None
    parts = tuple(p for p in (_tokens(p) for p in bare.split("/")) if p)
    return Name(_tokens(text), base, parts if len(parts) > 1 else ())


def _same(a: tuple[str, ...], b: tuple[str, ...]) -> float | None:
    """0 for the same words in the same order, REORDERED for another order
    ("Crawford Upland / Wabash Lowland Till" for "Wabash Lowland / Crawford
    Upland Till"), None otherwise."""
    if a == b:
        return 0.0
    if set(a) == set(b) or "".join(a) == "".join(b):  # ... or "PlateauTill"
        return REORDERED
    return None


def _close(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    """One word misspelt, or one word (never 'subsystem') left out."""
    if ("subsystem" in a) != ("subsystem" in b):
        return False
    if len(a) == len(b):
        diff = [(x, y) for x, y in zip(a, b) if x != y]
        if len(diff) != 1:
            return False
        x, y = sorted(diff[0], key=len)
        return (len(x) >= 4 and y.startswith(x)) or (
            SequenceMatcher(None, x, y).ratio() >= 0.75
        )
    short, long = sorted((a, b), key=len)
    if len(long) - len(short) != 1 or len(short) < 2:
        return False
    return any(long[:i] + long[i + 1 :] == short for i in range(len(long)))


def match_name(name: Name, sections: list[tuple[Section, Name]]):
    """(section, method, confidence) of the heading that names ``name``,
    or None. The tiers are tried in the order of the module docstring, and
    within a tier the first heading in the document wins."""
    tiers = (
        ("heading", lambda s: _same(name.full, s.full)),
        ("base", lambda s: _same(name.base, s.base)),
        (
            "combined",
            lambda s: min(
                (d for d in (_same(name.base, p) for p in s.parts) if d is not None),
                default=None,
            ),
        ),
        (
            "fuzzy",
            lambda s: (
                0.0 if any(_close(name.base, p) for p in (s.base, *s.parts)) else None
            ),
        ),
    )
    for method, test in tiers:
        for sec, sname in sections:
            penalty = test(sname)
            if penalty is not None:
                conf = CONFIDENCE[method] - penalty
                if method == "combined" and name.qualified:
                    conf = min(conf, CONFIDENCE["base"])
                return sec, method, round(conf, 2)
    return None


# ---------------------------------------------------------------------------
# Units -> rows
# ---------------------------------------------------------------------------


@dataclass
class Unit:
    code_raw: str
    code_norm: str | None
    names: tuple[str, ...]  # the polygons' name(s) for the code, then FGDC's


def units_from_names(names: list[str]) -> list[Unit]:
    """Units of a layer tagged with its name column: the name is the code."""
    return [Unit(n, normalize_unit_code(n), (n,)) for n in names if n and n.strip()]


# The name column, as the counties spell it (tag_unit_columns.COLUMN_TIERS).
NAME_COLUMNS = ("aq_system", "aq_systems", "aq_sytems", "aquifer_sy")


def units_from_attrs(
    attrs, unit_column: str, fgdc_names: dict[str, str] | None = None
) -> list[Unit]:
    """Units from feature attribute dicts: each value of ``unit_column``
    with the names its polygons carry and the one FGDC gives its code."""
    want = unit_column.lower()
    found: dict[str, tuple[str, dict[str, None]]] = {}
    for a in attrs:
        raw = unit_value(a, want)
        norm = normalize_unit_code(raw)
        if norm is None:
            continue
        names = found.setdefault(norm, (raw, {}))[1]
        for col in NAME_COLUMNS:
            n = unit_value(a, col)
            if n:
                names.setdefault(n)
    out = []
    for norm in sorted(found):
        raw, names = found[norm]
        fgdc = (fgdc_names or {}).get(norm)
        if fgdc:
            names.setdefault(fgdc)
        out.append(Unit(raw, norm, tuple(names)))
    return out


def extract(path: Path | str, units: list[Unit]) -> tuple[list[UnitRow], dict]:
    """Rows for the ``units`` the PDF at ``path`` describes, and a report
    of what matched how and what didn't."""
    named = [
        (s, n) for s in read_sections(path) if (n := parse_name(s.heading)) is not None
    ]
    rows, matched, unmatched = [], [], []
    used: set[int] = set()
    for u in units:
        hits = [
            (hit, n)
            for n in u.names
            if u.code_norm
            and (name := parse_name(n)) is not None
            and (hit := match_name(name, named)) is not None
            and hit[0].text
        ]
        if not hits:
            unmatched.append(
                {
                    "code": u.code_raw,
                    "names": list(u.names),
                    "reason": "no heading for this name"
                    if u.names
                    else "no name for this code",
                }
            )
            continue
        (sec, method, conf), via = max(hits, key=lambda h: h[0][2])
        used.add(id(sec))
        rows.append(
            UnitRow(
                unit_code_raw=u.code_raw,
                unit_code_norm=u.code_norm,
                name=u.names[0],
                age_text=None,
                description=sec.text,
                page=sec.page,
                bbox=sec.bbox,
                extraction_confidence=conf,
                match_method=method,
                verified=True,
            )
        )
        rows[-1].heading = sec.heading  # type: ignore[attr-defined]
        matched.append(
            {"code": u.code_raw, "name": via, "heading": sec.heading, "match": method}
        )
    report = {
        "sections": len(named),
        "units": len(units),
        "with_description": len(rows),
        "matched": matched,
        "unmatched": unmatched,
        # Systems the text describes that the layer doesn't have (often
        # "Coal Mine Spoil"), besides the title and the closing sections.
        "unused_headings": [s.heading for s, _ in named if id(s) not in used],
    }
    return rows, report


def _row_json(r: UnitRow) -> dict:
    d = asdict(r)
    d["heading"] = getattr(r, "heading", None)
    return d


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


def aqsys_datasets(conn, ids: list[str] | None = None) -> list[str]:
    """Ingested datasets whose record matched an entry of the catalog."""
    from sqlalchemy import text

    rows = conn.execute(
        text("""
        SELECT DISTINCT d.id::text, d.title
          FROM dataset d
          JOIN catalog_match cm ON cm.seed_page_id = d.source_page_id
         WHERE cm.resolver = :catalog AND cm.status = 'matched'
           AND d.status = 'ingested'
           AND (CAST(:ids AS text[]) IS NULL OR d.id::text = ANY(:ids))
         ORDER BY d.title
    """),
        {"catalog": CATALOG, "ids": ids},
    )
    return [r[0] for r in rows]


def dataset_units(
    conn, s3, bucket, dataset_id: str, workdir: Path
) -> list[Unit] | None:
    """The dataset's units (``units_from_attrs``), or None when its layer
    has no unit column (Lake County's has only geometry and ID fields).

    The FGDC name of a code is in its row's ``name`` once this extractor
    has run, and in ``description`` before.
    """
    from sqlalchemy import text

    from ingest.feature_parquet import feature_attrs

    row = conn.execute(
        text("SELECT s3_feature_key, unit_column FROM dataset WHERE id = :id"),
        {"id": dataset_id},
    ).first()
    if not row or not row[0] or not row[1]:
        return None
    fgdc = dict(
        conn.execute(
            text("""
        SELECT unit_code_norm, coalesce(name, description) FROM map_unit
         WHERE dataset_id = :id AND description_source = 'fgdc_metadata'
           AND unit_code_norm IS NOT NULL
    """),
            {"id": dataset_id},
        ).all()
    )
    attrs = feature_attrs(s3, bucket, row[0], workdir)
    return units_from_attrs(attrs, row[1], fgdc) or None


def text_pdfs(conn, dataset_id: str) -> list[dict]:
    """The PDFs of the dataset's catalog entry, the "Additional Text" one
    (``*_text.pdf``) first; the other is the map sheet."""
    from sqlalchemy import text

    rows = conn.execute(
        text("""
        SELECT DISTINCT fr.id::text AS id, fr.url, fr.storage_key
          FROM dataset d
          JOIN catalog_match cm ON cm.seed_page_id = d.source_page_id
          JOIN filereference fr ON fr.resolver = cm.resolver
                               AND fr.catalog_key = cm.catalog_key
         WHERE d.id = :id AND cm.resolver = :catalog
           AND fr.status = 'downloaded' AND fr.file_type = 'pdf'
    """),
        {"id": dataset_id, "catalog": CATALOG},
    ).mappings()
    return sorted(
        (dict(r) for r in rows),
        key=lambda r: ("text" not in r["url"].rsplit("/", 1)[-1].lower(), r["url"]),
    )


def write_rows(conn, dataset_id: str, rows: list[UnitRow]) -> dict:
    """Replace this extractor's rows for the dataset with ``rows``, and tag
    every row of the dataset hydrostratigraphic (module docstring)."""
    from sqlalchemy import text

    conn.execute(
        text("""
        DELETE FROM map_unit
         WHERE dataset_id = :id AND source_locator->>'extractor' = :x
    """),
        {"id": dataset_id, "x": EXTRACTOR},
    )
    for r in rows:
        upsert_map_unit(
            conn,
            dataset_id,
            raw=r.unit_code_raw,
            norm=r.unit_code_norm,
            name=r.name,
            age=None,
            description=r.description,
            source=r.description_source,
            filereference_id=r.filereference_id,  # type: ignore[attr-defined]
            locator={
                "extractor": EXTRACTOR,
                "filereference_id": r.filereference_id,  # type: ignore[attr-defined]
                "page": r.page,
                "bbox": r.bbox,
                "heading": getattr(r, "heading", None),
                "match": r.match_method,
            },
            confidence=r.extraction_confidence,
        )
    renamed = conn.execute(
        text("""
        UPDATE map_unit SET name = description, description = NULL, updated_at = NOW()
         WHERE dataset_id = :id AND description_source = 'fgdc_metadata'
           AND name IS NULL AND description IS NOT NULL
    """),
        {"id": dataset_id},
    ).rowcount
    tagged = conn.execute(
        text("""
        UPDATE map_unit SET unit_kind = :kind, updated_at = NOW()
         WHERE dataset_id = :id AND unit_kind <> :kind
    """),
        {"id": dataset_id, "kind": UNIT_KIND},
    ).rowcount
    return {"written": len(rows), "fgdc_names_moved": renamed, "tagged": tagged}


def run_dataset(
    engine, s3, bucket, dataset_id: str, *, dry_run: bool, review_csv: Path
) -> dict:
    rows: list[UnitRow] = []
    report: dict = {}
    with tempfile.TemporaryDirectory(prefix="indiana_aqsys_") as tmp:
        with engine.connect() as conn:
            units = dataset_units(conn, s3, bucket, dataset_id, Path(tmp))
            refs = text_pdfs(conn, dataset_id) if units else []
        if units is None:
            return {"dataset_id": dataset_id, "status": "no_unit_column"}
        for i, ref in enumerate(refs):
            local = s3_cache.download_file(
                s3, bucket, ref["storage_key"], Path(tmp) / f"doc_{i}.pdf"
            )
            rows, report = extract(local, units)
            if rows:  # the text PDF; the map sheet names no unit in a heading
                for r in rows:
                    r.filereference_id = ref["id"]  # type: ignore[attr-defined]
                report["url"] = ref["url"]
                break
    report = {
        "dataset_id": dataset_id,
        "status": "done" if rows else ("no_text" if refs else "no_pdf"),
        "units": len(units),
        "with_description": len(rows),
        **{k: v for k, v in report.items() if k not in ("units", "with_description")},
    }
    if rows and not dry_run:
        with engine.begin() as conn:
            report.update(write_rows(conn, dataset_id, rows))
        report["queued_for_review"] = write_review_queue(
            rows,
            review_csv,
            context={
                "dataset_id": dataset_id,
                "filereference_id": rows[0].filereference_id,  # type: ignore[attr-defined]
                "member": "",
            },
        )
    if dry_run:
        report["rows"] = [_row_json(r) for r in rows]
    return report


def run(
    dataset_ids: list[str] | None, *, dry_run: bool, review_csv: Path
) -> list[dict]:
    engine, s3, bucket = connect.engine_s3_bucket()
    with engine.connect() as conn:
        ids = aqsys_datasets(conn, dataset_ids)
    log.info("%d Indiana DNR aquifer-system datasets", len(ids))
    reports = []
    for ds in ids:
        rep = run_dataset(
            engine, s3, bucket, ds, dry_run=dry_run, review_csv=review_csv
        )
        log.info(
            "%s: %s, %s of %s units described",
            ds,
            rep["status"],
            rep.get("with_description", 0),
            rep.get("units", 0),
        )
        reports.append(rep)
    return reports


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("path", nargs="?", help="local text PDF")
    ap.add_argument("--names", help="system names separated by ';' (with a local PDF)")
    ap.add_argument("--all", action="store_true", help="every Indiana DNR dataset")
    ap.add_argument("--dataset-id", action="append", help="one dataset (repeatable)")
    ap.add_argument(
        "--dry-run", action="store_true", help="read and report, write nothing"
    )
    ap.add_argument("--review-csv", type=Path, default=DEFAULT_REVIEW_CSV)
    ap.add_argument("--out", help="write the JSON report here (default: stdout)")
    args = ap.parse_args(argv)

    if args.path:
        names = [n.strip() for n in (args.names or "").split(";")]
        rows, report = extract(args.path, units_from_names(names))
        result: object = {"report": report, "rows": [_row_json(r) for r in rows]}
    elif args.all or args.dataset_id:
        result = run(args.dataset_id, dry_run=args.dry_run, review_csv=args.review_csv)
    else:
        ap.error("give a PDF path, --dataset-id or --all")
    out = json.dumps(result, indent=1, default=str)
    if args.out:
        Path(args.out).write_text(out)
    else:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
