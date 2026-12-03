"""Write the API's OpenAPI spec to docs/openapi.json, or check it's current.

    uv run python -m rocktalk.api.openapi           # rewrite docs/openapi.json
    uv run python -m rocktalk.api.openapi --check   # exit 1 if it's stale

Run from the repo root. It builds the spec from the app without starting it,
so it needs no database, bucket or credentials. The spec describes a default
deployment, so it leaves out /coverage (ENABLE_COVERAGE_ENDPOINT); a server
that turns /coverage on lists it in its own /openapi.json.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SPEC_PATH = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"


def render() -> str:
    # Set before main reads the environment. load_dotenv doesn't override a
    # variable that is already set, so a local .env can't change the spec.
    os.environ["ENABLE_COVERAGE_ENDPOINT"] = ""
    from rocktalk.api.main import app

    return json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if the committed spec differs from the app's",
    )
    args = ap.parse_args(argv)

    spec = render()
    rel = (
        SPEC_PATH.relative_to(Path.cwd())
        if SPEC_PATH.is_relative_to(Path.cwd())
        else SPEC_PATH
    )
    if args.check:
        if not SPEC_PATH.exists() or SPEC_PATH.read_text() != spec:
            print(
                f"{rel} is out of date: run `uv run python -m rocktalk.api.openapi`",
                file=sys.stderr,
            )
            return 1
        print(f"{rel} is up to date")
        return 0
    SPEC_PATH.write_text(spec)
    print(f"wrote {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
