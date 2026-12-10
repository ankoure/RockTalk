"""Records from unit descriptions by a trained model: a pipeline step (#236).

Runs after the harmoniser, scoped like the other workers::

    ingest_features.py -> harmonize_units.py run -> nlp/extract.py run -> publish_release.py

    uv run python rocktalk/nlp/extract.py run --backend records:<dir> --dataset-id <uuid>
    uv run python rocktalk/nlp/extract.py run --backend rules --publisher '%Utah%' --dry-run
    uv run python rocktalk/nlp/extract.py inputs --dataset-id <uuid> --out inputs.jsonl
    uv run python rocktalk/nlp/extract.py runs        # model runs, newest first
    uv run python rocktalk/nlp/extract.py report      # records and write-backs by model

A run reads every described map unit in scope (``--dataset-id``, repeatable,
or ``--publisher``, an ILIKE pattern; ``--all`` for everything). It skips:

* units with a hand-labelled record (``label_source = 'human'``, #243),
  which no model overwrites;
* units whose input this model version has already read: the record's
  ``input_sha256`` is the hash of the description and the context the model
  sees (code, name, age field). ``--redo`` reads them again.

Each distinct input goes to the model once, and its record is checked
against the description (nlp/record.py). The result goes to
``map_unit_extraction``, one row per unit, with the ``model_run`` that
wrote it (migration 033).

**Write-back.** The record's dominant GeoMaterial and its age bounds go to
``map_unit`` with method ``'model'``, separately for each:

* never over a ``source`` or ``manual`` answer;
* over a ``rule`` or ``llm`` answer only when it scored under the review cut
  (0.7, ``harmonize.REVIEW_THRESHOLD``), or where there's no answer;
* only a value that passed the checks: a GeoMaterial term with a
  lithology quote found in the text, an age read from a quote found there.

A unit that already holds a ``'model'`` answer from an earlier run gets the
rules' answer again when the rules now score at or above the cut, or when
this model's value didn't pass. harmonize_units.py keeps ``'model'``
answers while the rules stay under the cut.

**Backends** (``--backend``), each a model with a name and a version
(nlp/artifacts.py):

* ``records:<dir>``: records a model already wrote, for inference that ran
  elsewhere (the GPU on the workstation, #239). ``<dir>`` holds the model's
  ``card.md`` and ``records.jsonl``: one ``{"input_sha256", "record"}``
  per line. ``inputs`` writes the inputs to run it on. A model whose output
  is Label Studio predictions (the encoder) converts them with
  ``nlp.record.record_from_ls``.
* ``rules``: the rule pre-annotator (nlp/rules.py) as a record, the floor
  baseline (``rules-v1``, #239). For tests and trial runs: write it to a
  scratch database, not the live one.
* ``llm[:<claude model> | claude-code/<claude model> | ollama/<tag>]``: an
  LLM reads each input (nlp/llm_extract.py): through the Messages API, the
  Claude Code login, or a local Ollama server.

The trained models' own backends join ``BACKENDS`` with #239.

Every run that writes adds a ``model_run`` row, and prints a line for the
table in docs/nlp/results.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

if __package__ in (None, ""):  # run as rocktalk/nlp/extract.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import Connection, text

import connect
from provenance import git_commit
from harmonize import HARMONIZED_COLUMNS, above_cut, harmonize_unit
from harmonize.geomaterial import Term
from nlp import artifacts, record as REC

log = logging.getLogger("nlp.extract")

REPO = Path(__file__).resolve().parents[2]
BATCH = 64  # distinct inputs per model call, and per commit
NO_ANSWER = (None, "")
KEEP_ALWAYS = ("source", "manual")


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UnitInput:
    """What the model reads for one unit: its description, and the context
    beside it in the description of map units."""

    text: str
    unit_code: str | None = None
    name: str | None = None
    age_text: str | None = None

    @property
    def sha256(self) -> str:
        blob = json.dumps(
            [self.text, self.unit_code, self.name, self.age_text],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def as_json(self) -> dict:
        return {
            "input_sha256": self.sha256,
            "text": self.text,
            "unit_code": self.unit_code,
            "name": self.name,
            "age_text": self.age_text,
        }


def unit_input(u: dict) -> UnitInput:
    return UnitInput(
        u["description"],
        u.get("unit_code_raw") or u.get("unit_code_norm"),
        u.get("name"),
        u.get("age_text"),
    )


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------


class Extractor(Protocol):
    name: str
    version: str  # artifacts.model_version()
    corpus_version: str | None
    artifact_uri: str | None

    def extract(self, inputs: list[UnitInput]) -> list[dict | None]:
        """One schema-v1 record per input, or None where it has none."""


class RulesBaseline:
    """nlp.rules' suggestions as records: the floor every model must beat."""

    name = "rules"
    corpus_version = None
    artifact_uri = None

    def __init__(self, git_sha: str | None = None):
        self.version = f"{REC.R.VERSION}-{(git_sha or git_commit() or 'unknown')[:7]}"

    def extract(self, inputs: list[UnitInput]) -> list[dict | None]:
        return [REC.record_from_rules(i.text) for i in inputs]


class RecordsFile:
    """Records a model wrote elsewhere: ``<dir>/card.md`` names the model,
    ``<dir>/records.jsonl`` holds ``{"input_sha256", "record"}`` lines."""

    def __init__(self, path: Path, bucket: str | None = None):
        card = artifacts.read_card((path / artifacts.CARD).read_text(encoding="utf-8"))
        self.name, self.version, self.corpus_version = (
            card.name,
            card.version,
            card.corpus_version,
        )
        self.artifact_uri = (
            artifacts.model_uri(bucket, card.name, card.version) if bucket else None
        )
        self.records: dict[str, dict] = {}
        with open(path / "records.jsonl", encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row.get("record"), dict) or not row.get(
                    "input_sha256"
                ):
                    raise ValueError(
                        f"{path}/records.jsonl:{n}: needs input_sha256 and record"
                    )
                self.records[row["input_sha256"]] = row["record"]

    def extract(self, inputs: list[UnitInput]) -> list[dict | None]:
        return [self.records.get(i.sha256) for i in inputs]


BACKENDS: dict[str, Callable[[str], Extractor]] = {
    "rules": lambda arg: RulesBaseline(),
    "records": lambda arg: RecordsFile(Path(arg), os.getenv("BUCKET_NAME")),
    "llm": lambda arg: _llm(arg),
}


def _llm(arg: str) -> Extractor:
    from nlp.llm_extract import from_spec  # imports the Anthropic SDK

    return from_spec(arg)


def load_backend(spec: str) -> Extractor:
    kind, _, arg = spec.partition(":")
    if kind not in BACKENDS:
        raise SystemExit(f"--backend {spec!r}: one of {', '.join(sorted(BACKENDS))}")
    if kind == "records" and not arg:
        raise SystemExit("--backend records:<dir>")
    return BACKENDS[kind](arg)


# ---------------------------------------------------------------------------
# Write-back
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    action: str  # write (the model's value) | revert (to the rules') | keep
    reason: str
    cols: dict = field(default_factory=dict)


def decide(
    stored_method: str | None,
    stored_score: float | None,
    model_cols: dict | None,
    rule_cols: Callable[[], dict],
) -> Decision:
    """What to do with one harmonised value (GeoMaterial or age) of a unit.

    ``model_cols`` is the model's verified value as map_unit columns, None
    when it has none. ``rule_cols`` gives the rules' fresh answer as
    columns, which is only needed (and only computed) when the stored
    answer is an earlier model run's."""
    if stored_method in KEEP_ALWAYS:
        return Decision("keep", stored_method)
    if stored_method == "model":
        rules = rule_cols()
        method, score = next(
            (
                (v, rules[k.replace("_method", "_score")])
                for k, v in rules.items()
                if k.endswith("_method")
            ),
            (None, None),
        )
        if method is not None and above_cut(score):
            return Decision("revert", "rule above cut", rules)
        if model_cols is not None:
            return Decision("write", "model replaces model", model_cols)
        return Decision("revert", "model value not verified", rules)
    if stored_method not in NO_ANSWER and above_cut(stored_score):
        return Decision("keep", "above cut")
    if model_cols is None:
        return Decision("keep", "model value not verified")
    return Decision(
        "write", "no answer" if stored_method in NO_ANSWER else "under cut", model_cols
    )


def _evidence(version: str, quotes: Iterable[str]) -> str:
    q = "; ".join(f'"{x}"' for x in quotes)
    return f"{version}: {q}"[:1000]


def geomaterial_cols(
    s: REC.Summary, version: str, score: float | None = None
) -> dict | None:
    t: Term | None = s.term
    if t is None:
        return None
    return {
        "geomaterial_std": t.name,
        "geomaterial_std_hkey": t.hkey,
        "geomaterial_method": "model",
        "geomaterial_score": score,
        "geomaterial_evidence": _evidence(version, [s.geomaterial["quote"]]),
    }


def age_cols(s: REC.Summary, version: str, score: float | None = None) -> dict | None:
    if s.age is None:
        return None
    return {
        "age_max_ma": s.age["max_ma"],
        "age_min_ma": s.age["min_ma"],
        "age_max_name": s.age["max_name"],
        "age_min_name": s.age["min_name"],
        "age_method": "model",
        "age_score": score,
        "age_evidence": _evidence(version, [v["quote"] for v in s.age["values"]]),
    }


GEO_COLS = tuple(c for c in HARMONIZED_COLUMNS if c.startswith("geomaterial"))
AGE_COLS = tuple(c for c in HARMONIZED_COLUMNS if c.startswith("age"))


class FreshRules:
    """The rules' answer for a unit, computed at most once (no LLM)."""

    def __init__(self, unit: dict):
        self.unit, self._cols = unit, None

    def cols(self) -> dict:
        if self._cols is None:
            u = self.unit
            # The age rules read the GeoMaterial (made land is Historical):
            # give them the stored one unless that's the model's.
            self._cols = harmonize_unit(
                u, keep_geo=u.get("geomaterial_method") != "model"
            )
        return self._cols

    def geo(self) -> dict:
        return {k: self.cols()[k] for k in GEO_COLS}

    def age(self) -> dict:
        return {k: self.cols()[k] for k in AGE_COLS}


def writeback(
    unit: dict, summary: REC.Summary, version: str, geo_score: float | None = None
) -> tuple[Decision, Decision]:
    """The GeoMaterial and age decisions for one unit. ``geo_score`` is the
    model's confidence in its GeoMaterial, if it gives one."""
    rules = FreshRules(unit)
    geo = decide(
        unit.get("geomaterial_method"),
        unit.get("geomaterial_score"),
        geomaterial_cols(summary, version, geo_score),
        rules.geo,
    )
    age = decide(
        unit.get("age_method"),
        unit.get("age_score"),
        age_cols(summary, version),
        rules.age,
    )
    return geo, age


def _apply(conn: Connection, unit: dict, d: Decision, cols: tuple[str, ...]) -> bool:
    """Set the decision's columns, unless another process changed the value
    since it was read. Returns whether the row was updated."""
    if d.action == "keep":
        return False
    method, score = cols[2], cols[3]  # *_method, *_score
    sets = ", ".join(f"{c} = :{c}" for c in cols)
    res = conn.execute(
        text(
            f"UPDATE map_unit SET {sets}, updated_at = NOW() "
            f"WHERE id = :id AND {method} IS NOT DISTINCT FROM :was_method "
            f"AND {score} IS NOT DISTINCT FROM CAST(:was_score AS REAL)"
        ),
        {
            **{c: d.cols.get(c) for c in cols},
            "id": unit["id"],
            "was_method": unit.get(method),
            "was_score": unit.get(score),
        },
    )
    return res.rowcount == 1


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

UNIT_SQL = f"""
SELECT mu.id, mu.dataset_id, mu.schema_family, mu.unit_code_raw, mu.unit_code_norm, mu.name,
       mu.full_name, mu.age_text, mu.description, mu.geomaterial, mu.geomaterial_confidence,
       mu.description_source, {", ".join("mu." + c for c in HARMONIZED_COLUMNS)},
       x.label_source AS x_label_source, x.input_sha256 AS x_input_sha256,
       r.version AS x_version
  FROM map_unit mu
  JOIN dataset d ON d.id = mu.dataset_id
  LEFT JOIN map_unit_extraction x ON x.map_unit_id = mu.id
  LEFT JOIN model_run r ON r.id = x.model_run_id
 WHERE mu.unit_code_norm IS NOT NULL
   AND coalesce(octet_length(mu.description), 0) > 0
   AND {{scope}}
 ORDER BY mu.dataset_id, mu.unit_code_norm, mu.id
"""

UPSERT_SQL = """
INSERT INTO map_unit_extraction (
    map_unit_id, label_source, model_run_id, scheme_version, record, summary, input_sha256,
    thickness_min_m, thickness_max_m, environments, hazards, values_kept, values_dropped)
VALUES (:map_unit_id, 'model', :run_id, :scheme_version, CAST(:record AS jsonb),
        CAST(:summary AS jsonb), :input_sha256, :thickness_min_m, :thickness_max_m,
        CAST(:environments AS text[]), CAST(:hazards AS text[]), :values_kept, :values_dropped)
ON CONFLICT (map_unit_id) DO UPDATE SET
    model_run_id = EXCLUDED.model_run_id, scheme_version = EXCLUDED.scheme_version,
    record = EXCLUDED.record, summary = EXCLUDED.summary,
    input_sha256 = EXCLUDED.input_sha256, thickness_min_m = EXCLUDED.thickness_min_m,
    thickness_max_m = EXCLUDED.thickness_max_m, environments = EXCLUDED.environments,
    hazards = EXCLUDED.hazards, values_kept = EXCLUDED.values_kept,
    values_dropped = EXCLUDED.values_dropped, created_at = NOW()
WHERE map_unit_extraction.label_source = 'model'
"""


@dataclass
class Scope:
    dataset_ids: list[str] = field(default_factory=list)
    publisher: str | None = None
    everything: bool = False

    def sql(self) -> tuple[str, dict]:
        where, params = [], {}
        if self.dataset_ids:
            where.append("mu.dataset_id = ANY(CAST(:dids AS uuid[]))")
            params["dids"] = self.dataset_ids
        if self.publisher:
            where.append("d.publisher ILIKE :publisher")
            params["publisher"] = self.publisher
        if not where and not self.everything:
            raise SystemExit(
                "give --dataset-id or --publisher, or --all for every unit"
            )
        return " AND ".join(where) or "TRUE", params

    def as_json(self) -> dict:
        return {
            k: v
            for k, v in (
                ("dataset_ids", self.dataset_ids),
                ("publisher", self.publisher),
                ("all", self.everything or None),
            )
            if v
        }


def select_units(
    conn: Connection, scope: Scope, limit: int | None = None
) -> list[dict]:
    where, params = scope.sql()
    sql = UNIT_SQL.format(scope=where)
    if limit:
        sql += f" LIMIT {int(limit)}"
    return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def plan(
    units: list[dict], version: str, redo: bool = False
) -> tuple[dict[str, tuple[UnitInput, list[dict]]], Counter]:
    """The units to read, grouped by input (``sha256 -> (input, units)``),
    and how many were skipped and why."""
    todo: dict[str, tuple[UnitInput, list[dict]]] = {}
    skipped: Counter = Counter()
    for u in units:
        if u["x_label_source"] == "human":
            skipped["human record"] += 1
            continue
        inp = unit_input(u)
        if not redo and u["x_version"] == version and u["x_input_sha256"] == inp.sha256:
            skipped["unchanged"] += 1
            continue
        todo.setdefault(inp.sha256, (inp, []))[1].append(u)
    return todo, skipped


def _batches(items: list, n: int) -> Iterator[list]:
    for i in range(0, len(items), n):
        yield items[i : i + n]


def start_run(conn: Connection, ex: Extractor, scope: Scope) -> int:
    return conn.execute(
        text("""
        INSERT INTO model_run (model, version, corpus_version, artifact_uri, scope, git_commit)
        VALUES (:model, :version, :corpus, :uri, CAST(:scope AS jsonb), :git)
        RETURNING id"""),
        {
            "model": ex.name,
            "version": ex.version,
            "corpus": ex.corpus_version,
            "uri": ex.artifact_uri,
            "scope": json.dumps(scope.as_json()),
            "git": git_commit(),
        },
    ).scalar_one()


def run(
    engine,
    ex: Extractor,
    scope: Scope,
    *,
    redo: bool = False,
    dry_run: bool = False,
    limit: int | None = None,
    batch: int = BATCH,
) -> dict:
    with engine.connect() as conn:
        units = select_units(conn, scope, limit)
    todo, skipped = plan(units, ex.version, redo)
    stats: dict[str, Any] = {
        "model": ex.name,
        "version": ex.version,
        "scope": scope.as_json(),
        "units_in_scope": len(units),
        "skipped": dict(skipped),
        "texts": len(todo),
        "units_to_read": sum(len(us) for _, us in todo.values()),
        "records": 0,
        "no_record": 0,
        "rows_written": 0,
        "values_kept": 0,
        "values_dropped": 0,
        "dropped_by_field": Counter(),
        "geomaterial": Counter(),
        "age": Counter(),
        "conflicts": 0,
        "with_thickness": 0,
        "with_environment": 0,
        "with_hazard": 0,
    }
    log.info(
        "%d units in scope; %d texts to read for %d units (skipped %s)",
        len(units),
        len(todo),
        stats["units_to_read"],
        dict(skipped),
    )
    started = datetime.now(timezone.utc)
    conn = engine.connect()
    try:
        run_id = None
        if not dry_run and todo:
            with conn.begin():
                run_id = start_run(conn, ex, scope)
            stats["model_run_id"] = run_id
        for chunk in _batches(list(todo.values()), batch):
            records = ex.extract([inp for inp, _ in chunk])
            if len(records) != len(chunk):
                raise RuntimeError(
                    f"backend {ex.name} gave {len(records)} records "
                    f"for {len(chunk)} inputs"
                )
            tx = conn.begin()
            for (inp, us), rec in zip(chunk, records):
                if rec is None:
                    stats["no_record"] += len(us)
                    continue
                stats["records"] += 1
                summary = REC.summarise(rec, inp.text)
                stats["values_kept"] += summary.kept
                stats["values_dropped"] += len(summary.dropped)
                stats["dropped_by_field"].update(d["field"] for d in summary.dropped)
                for u in us:
                    stats["with_thickness"] += summary.thickness is not None
                    stats["with_environment"] += bool(summary.environments)
                    stats["with_hazard"] += bool(summary.hazards)
                    if run_id is not None:
                        res = conn.execute(
                            text(UPSERT_SQL), row(u, rec, summary, inp, run_id)
                        )
                        stats["rows_written"] += res.rowcount
                    geo, age = writeback(
                        u, summary, ex.version, REC.score_of(summary, rec)
                    )
                    for name, d, cols in (
                        ("geomaterial", geo, GEO_COLS),
                        ("age", age, AGE_COLS),
                    ):
                        stats[name][f"{d.action}: {d.reason}"] += 1
                        if (
                            not dry_run
                            and d.action != "keep"
                            and not _apply(conn, u, d, cols)
                        ):
                            stats["conflicts"] += 1
            if dry_run:
                tx.rollback()
            else:
                if run_id is not None:
                    conn.execute(
                        text("UPDATE model_run SET rows_written = :n WHERE id = :id"),
                        {"n": stats["rows_written"], "id": run_id},
                    )
                tx.commit()
            log.info(
                "%d / %d texts",
                min(stats["records"] + stats["no_record"], len(todo)),
                len(todo),
            )
        minutes = (datetime.now(timezone.utc) - started).total_seconds() / 60
        stats["units_per_minute"] = (
            round(stats["units_to_read"] / minutes, 1) if minutes else None
        )
        for k in ("dropped_by_field", "geomaterial", "age"):
            stats[k] = dict(sorted(stats[k].items()))
        be = getattr(ex, "backend", None)  # an LLM's calls, failures and cost
        if be is not None:
            stats["backend"] = {
                k: round(v, 4) if isinstance(v, float) else v
                for k in ("calls", "failures", "usd", "seconds")
                if (v := getattr(be, k, None)) is not None
            }
        if run_id is not None:
            with conn.begin():
                conn.execute(
                    text("""
                    UPDATE model_run SET finished_at = NOW(), rows_written = :n,
                           stats = CAST(:stats AS jsonb) WHERE id = :id"""),
                    {
                        "n": stats["rows_written"],
                        "id": run_id,
                        "stats": json.dumps(stats, default=str),
                    },
                )
            stats["results_row"] = results_row(run_id, started, stats)
    finally:
        conn.close()
    return stats


def row(u: dict, rec: dict, s: REC.Summary, inp: UnitInput, run_id: int) -> dict:
    return {
        "map_unit_id": u["id"],
        "run_id": run_id,
        "scheme_version": str(rec.get("scheme_version") or REC.SCHEME_VERSION),
        "record": json.dumps(rec, ensure_ascii=False),
        "summary": json.dumps(
            {**s.as_json(), "dropped": s.dropped}, ensure_ascii=False
        ),
        "input_sha256": inp.sha256,
        "thickness_min_m": s.thickness_min_m,
        "thickness_max_m": s.thickness_max_m,
        "environments": s.environments,
        "hazards": s.hazard_types,
        "values_kept": min(s.kept, 32767),
        "values_dropped": min(len(s.dropped), 32767),
    }


def results_row(run_id: int, started: datetime, s: dict) -> str:
    """The run as a row of docs/nlp/results.md's table of runs."""
    scope = s["scope"].get("publisher") or (
        f"{len(s['scope']['dataset_ids'])} dataset(s)"
        if s["scope"].get("dataset_ids")
        else "all"
    )
    written = lambda c: sum(v for k, v in c.items() if k.startswith("write"))  # noqa: E731
    return (
        f"| {run_id} | {started:%Y-%m-%d} | `{s['version']}` | {scope} | {s['texts']} "
        f"| {s['rows_written']} | {s['values_kept']} / {s['values_dropped']} "
        f"| {written(s['geomaterial'])} | {written(s['age'])} | {s['units_per_minute']} |"
    )


# ---------------------------------------------------------------------------
# Other commands
# ---------------------------------------------------------------------------


def write_inputs(engine, scope: Scope, out, version: str | None = None) -> int:
    """The distinct inputs in scope as JSONL, for a model that runs
    elsewhere; with ``version``, only those that version hasn't read."""
    with engine.connect() as conn:
        units = select_units(conn, scope)
    todo, _ = plan(units, version or "", redo=version is None)
    for inp, _ in todo.values():
        out.write(json.dumps(inp.as_json(), ensure_ascii=False) + "\n")
    return len(todo)


def list_runs(engine, limit: int = 20) -> list[dict]:
    with engine.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                text("""
            SELECT id, model, version, corpus_version, scope, started_at, finished_at,
                   rows_written, stats->'skipped' AS skipped, stats->'geomaterial' AS geomaterial,
                   stats->'age' AS age
              FROM model_run ORDER BY id DESC LIMIT :n"""),
                {"n": limit},
            ).mappings()
        ]


def report(engine) -> dict:
    with engine.connect() as conn:
        by_version = [
            dict(r)
            for r in conn.execute(
                text("""
            SELECT x.label_source, r.version, count(*) AS units,
                   count(*) FILTER (WHERE x.thickness_max_m IS NOT NULL
                                       OR x.thickness_min_m IS NOT NULL) AS with_thickness,
                   count(*) FILTER (WHERE cardinality(x.environments) > 0) AS with_environment,
                   count(*) FILTER (WHERE cardinality(x.hazards) > 0) AS with_hazard,
                   sum(x.values_kept) AS values_kept, sum(x.values_dropped) AS values_dropped
              FROM map_unit_extraction x LEFT JOIN model_run r ON r.id = x.model_run_id
             GROUP BY 1, 2 ORDER BY 1, 2""")
            ).mappings()
        ]
        methods = [
            dict(r)
            for r in conn.execute(
                text("""
            SELECT 'geomaterial' AS value, geomaterial_method AS method, count(*) AS units
              FROM map_unit WHERE geomaterial_method = 'model' GROUP BY 1, 2
            UNION ALL
            SELECT 'age', age_method, count(*) FROM map_unit WHERE age_method = 'model'
             GROUP BY 1, 2""")
            ).mappings()
        ]
    return {"records": by_version, "written_back": methods}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def scope_flags(p):
        p.add_argument("--dataset-id", action="append", default=[])
        p.add_argument(
            "--publisher", metavar="PATTERN", help="dataset.publisher ILIKE this"
        )
        p.add_argument("--all", action="store_true", help="every described unit")

    p = sub.add_parser("run", help="read the units in scope and write their records")
    scope_flags(p)
    p.add_argument(
        "--backend",
        required=True,
        help="records:<dir>, rules, or llm[:<claude model> | "
        "claude-code/<claude model> | ollama/<tag>]",
    )
    p.add_argument(
        "--redo", action="store_true", help="also inputs this version has read"
    )
    p.add_argument(
        "--dry-run", action="store_true", help="write nothing; count what would be"
    )
    p.add_argument("--limit", type=int, help="the first N units in scope (for trials)")
    p.add_argument("--batch", type=int, default=BATCH)

    p = sub.add_parser("inputs", help="write the inputs in scope as JSONL")
    scope_flags(p)
    p.add_argument("--version", help="only inputs this model version hasn't read")
    p.add_argument("--out", type=Path, help="default: stdout")

    p = sub.add_parser("runs", help="model runs, newest first")
    p.add_argument("--limit", type=int, default=20)
    sub.add_parser("report", help="records and write-backs by model")

    args = ap.parse_args(argv)
    engine = connect.engine()
    if args.cmd in ("run", "inputs"):
        scope = Scope(args.dataset_id, args.publisher, args.all)
        scope.sql()  # fail early without a scope
    if args.cmd == "run":
        out = run(
            engine,
            load_backend(args.backend),
            scope,
            redo=args.redo,
            dry_run=args.dry_run,
            limit=args.limit,
            batch=args.batch,
        )
    elif args.cmd == "inputs":
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                n = write_inputs(engine, scope, fh, args.version)
            out = {"inputs": n, "out": str(args.out)}
        else:
            write_inputs(engine, scope, sys.stdout, args.version)
            return 0
    elif args.cmd == "runs":
        out = list_runs(engine, args.limit)
    else:
        out = report(engine)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
