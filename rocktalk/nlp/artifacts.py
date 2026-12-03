"""Trained models in S3: their versions, files and cards (#236).

Each trained model (#239) is a folder that is never overwritten, so
retraining keeps every earlier model::

    s3://$BUCKET_NAME/nlp/models/<name>/<version>/
        card.md        the model card (below)
        metrics.json   its scores on the gold set (#235)
        adapter/       the LoRA adapter          } whichever the model has
        merged/        the merged weights        }
        model.gguf     a quantised build, for CPU inference

The version is ``<name>-<corpus version>-<git sha>``: the model, the
training corpus it was built from (#234), and the commit of the code that
trained it (7 characters). ``model_run.version`` records it for every run of
nlp/extract.py, so each value in ``map_unit_extraction`` traces back to the
files that wrote it.

The card is Markdown with a front matter block of ``key: value`` lines, as
Hugging Face model cards have. Its keys are :class:`Card`'s fields; lists
are written ``[a, b]``. The text below it says what the model is for and
where it fails.

    uv run python rocktalk/nlp/artifacts.py version encoder 2026-12-01 <sha>
    uv run python rocktalk/nlp/artifacts.py check <local model dir>
    uv run python rocktalk/nlp/artifacts.py publish <local model dir>
    uv run python rocktalk/nlp/artifacts.py list [name]
    uv run python rocktalk/nlp/artifacts.py fetch <name> <version> <dest dir>

``fetch`` reads through s3_cache, which counts a workstation's downloads
against the daily egress cap: a GGUF build is gigabytes. Fetch on the
batch runner, where reads are free.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

PREFIX = "nlp/models/"
CARD = "card.md"
METRICS = "metrics.json"
REQUIRED_FILES = (CARD, METRICS)

_NAME = re.compile(r"[a-z0-9][a-z0-9._]*(?:-[a-z0-9._]+)*")
_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SHA = re.compile(r"[0-9a-f]{7,40}")


def model_version(name: str, corpus_version: str, git_sha: str) -> str:
    """``<name>-<corpus version>-<git sha, 7 characters>``."""
    if not _NAME.fullmatch(name or ""):
        raise ValueError(
            f"model name {name!r}: lower-case letters, digits, '.', '_' and '-'"
        )
    if not _PART.fullmatch(corpus_version or ""):
        raise ValueError(
            f"corpus version {corpus_version!r}: letters, digits, '.', '_', '-'"
        )
    if not _SHA.fullmatch(git_sha or ""):
        raise ValueError(f"git sha {git_sha!r}: 7 to 40 hex digits")
    return f"{name}-{corpus_version}-{git_sha[:7]}"


def model_prefix(name: str, version: str) -> str:
    """The model's folder in the bucket: ``nlp/models/<name>/<version>/``."""
    if (
        not _NAME.fullmatch(name or "")
        or not version.startswith(name + "-")
        or "/" in version
    ):
        raise ValueError(f"version {version!r} isn't a version of model {name!r}")
    return f"{PREFIX}{name}/{version}/"


def model_uri(bucket: str, name: str, version: str) -> str:
    return f"s3://{bucket}/{model_prefix(name, version)}"


# ---------------------------------------------------------------------------
# The card
# ---------------------------------------------------------------------------


@dataclass
class Card:
    """What a model card's front matter must say."""

    name: str
    version: str
    base_model: str  # e.g. a Hugging Face repo id
    base_model_license: str
    corpus_version: str  # #234
    dataset_version: str  # the labelled dataset it was trained on (#243)
    scheme_version: str  # the record schema it writes (#241)
    terms_classes: list[str] = field(default_factory=list)  # trained on (#233)
    git_sha: str = ""

    def check(self) -> list[str]:
        problems = [
            f"{f.name} is empty"
            for f in fields(self)
            if f.name != "git_sha" and not getattr(self, f.name)
        ]
        try:
            model_prefix(self.name, self.version)
        except ValueError as e:
            problems.append(str(e))
        if self.corpus_version and f"-{self.corpus_version}-" not in self.version:
            problems.append(
                f"version {self.version!r} doesn't name corpus {self.corpus_version!r}"
            )
        return problems


CARD_SECTIONS = ("Intended use", "Training", "Scores", "Known failures")


def card_text(card: Card, sections: dict[str, str] | None = None) -> str:
    """A card's Markdown: the front matter, then a section per CARD_SECTIONS."""
    lines = ["---"]
    for k, v in asdict(card).items():
        lines.append(f"{k}: [{', '.join(v)}]" if isinstance(v, list) else f"{k}: {v}")
    lines += ["---", "", f"# {card.version}", ""]
    for s in CARD_SECTIONS:
        lines += [f"## {s}", "", (sections or {}).get(s, "TODO").strip(), ""]
    return "\n".join(lines)


def read_card(text: str) -> Card:
    """The front matter of a card's Markdown. ValueError if it has none, or
    lacks a field."""
    m = re.match(r"---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.S)
    if not m:
        raise ValueError("card.md has no front matter")
    meta: dict[str, object] = {}
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        k, sep, v = line.partition(":")
        if not sep:
            raise ValueError(f"card.md front matter: not 'key: value': {line!r}")
        v = v.strip()
        if v.startswith("[") and v.endswith("]"):
            meta[k.strip()] = [
                x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip()
            ]
        else:
            meta[k.strip()] = v.strip("'\"")
    known = {f.name for f in fields(Card)}
    missing = sorted(
        k for k in known - meta.keys() if k not in ("terms_classes", "git_sha")
    )
    if missing:
        raise ValueError(f"card.md front matter lacks {', '.join(missing)}")
    return Card(**{k: v for k, v in meta.items() if k in known})


def check_dir(path: Path) -> tuple[Card, list[str]]:
    """A local model folder's card, and what's wrong with the folder."""
    problems = [f"no {f}" for f in REQUIRED_FILES if not (path / f).is_file()]
    if (path / CARD).is_file():
        card = read_card((path / CARD).read_text(encoding="utf-8"))
        problems += card.check()
        if "TODO" in (path / CARD).read_text(encoding="utf-8"):
            problems.append("card.md still has a TODO section")
    else:
        raise ValueError(f"{path}: no {CARD}")
    if (path / METRICS).is_file():
        try:
            json.loads((path / METRICS).read_text(encoding="utf-8"))
        except ValueError as e:
            problems.append(f"{METRICS} isn't JSON: {e}")
    return card, problems


# ---------------------------------------------------------------------------
# S3
# ---------------------------------------------------------------------------


def _keys(s3, bucket: str, prefix: str) -> list[tuple[str, int]]:
    out = []
    for page in s3.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=prefix
    ):
        out += [(o["Key"], o["Size"]) for o in page.get("Contents", [])]
    return out


def publish(s3, bucket: str, path: Path) -> str:
    """Upload a checked model folder to its prefix. A version is never
    overwritten: a prefix that already has files is refused."""
    card, problems = check_dir(path)
    if problems:
        raise ValueError(f"{path}: " + "; ".join(problems))
    prefix = model_prefix(card.name, card.version)
    if _keys(s3, bucket, prefix):
        raise ValueError(
            f"s3://{bucket}/{prefix} already has files: a version is never "
            "replaced. Train a new one (a new commit or corpus gives a new version)."
        )
    files = sorted(p for p in path.rglob("*") if p.is_file())
    # card.md last: a folder with a card is a complete upload.
    files.sort(key=lambda p: p.name == CARD)
    for p in files:
        s3.upload_file(str(p), bucket, prefix + p.relative_to(path).as_posix())
    return f"s3://{bucket}/{prefix}"


def fetch(s3, bucket: str, name: str, version: str, dest: Path) -> Path:
    """Download a model's files into ``dest`` through s3_cache."""
    import s3_cache

    prefix = model_prefix(name, version)
    keys = _keys(s3, bucket, prefix)
    if not any(k == prefix + CARD for k, _ in keys):
        raise FileNotFoundError(
            f"s3://{bucket}/{prefix} has no {CARD}: no such model, "
            "or an upload that didn't finish"
        )
    for key, _ in keys:
        out = dest / key[len(prefix) :]
        out.parent.mkdir(parents=True, exist_ok=True)
        s3_cache.download_file(s3, bucket, key, out)
    return dest


def list_models(s3, bucket: str, name: str | None = None) -> list[dict]:
    """Every published version (those with a card), oldest first by name."""
    prefix = PREFIX + (f"{name}/" if name else "")
    out = []
    for key, _ in _keys(s3, bucket, prefix):
        parts = key[len(PREFIX) :].split("/")
        if len(parts) == 3 and parts[2] == CARD:
            out.append(
                {
                    "name": parts[0],
                    "version": parts[1],
                    "uri": f"s3://{bucket}/{PREFIX}{parts[0]}/{parts[1]}/",
                }
            )
    return sorted(out, key=lambda r: (r["name"], r["version"]))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("version", help="print a model version")
    p.add_argument("name")
    p.add_argument("corpus_version")
    p.add_argument("git_sha")
    p = sub.add_parser("check", help="check a local model folder")
    p.add_argument("path", type=Path)
    p = sub.add_parser("publish", help="upload a local model folder")
    p.add_argument("path", type=Path)
    p = sub.add_parser("list", help="list published models")
    p.add_argument("name", nargs="?")
    p = sub.add_parser("fetch", help="download a published model")
    p.add_argument("name")
    p.add_argument("version")
    p.add_argument("dest", type=Path)
    args = ap.parse_args(argv)

    if args.cmd == "version":
        print(model_version(args.name, args.corpus_version, args.git_sha))
        return 0
    if args.cmd == "check":
        card, problems = check_dir(args.path)
        print(json.dumps({"card": asdict(card), "problems": problems}, indent=2))
        return 1 if problems else 0

    import boto3
    from dotenv import load_dotenv

    load_dotenv()
    bucket = os.getenv("BUCKET_NAME")
    if not bucket:
        raise SystemExit("BUCKET_NAME is required")
    s3 = boto3.client("s3")
    if args.cmd == "publish":
        print(publish(s3, bucket, args.path))
    elif args.cmd == "list":
        print(json.dumps(list_models(s3, bucket, args.name), indent=2))
    else:
        print(fetch(s3, bucket, args.name, args.version, args.dest))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    sys.exit(main())
