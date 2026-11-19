"""The committed OpenAPI spec (docs/openapi.json) and the response models.

main.py can't be imported here (`rocktalk` resolves to the Scrapy package on the
test path), so the freshness check runs `python -m rocktalk.api.openapi --check`
from the repo root, the way you would. Building the spec needs no database
or credentials.
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import get_args

from pydantic import TypeAdapter

from api.models import DescriptionSource, Report, UnitFeatureCollection
from api.search import DESCRIPTION_SOURCES


ROOT = Path(__file__).resolve().parent.parent
SPEC = json.loads((ROOT / "docs" / "openapi.json").read_text())
PUBLIC = {"/healthz"}


def _operations():
    for path, ops in SPEC["paths"].items():
        for method, op in ops.items():
            yield path, method, op


# --------------------------------------------------------------- the spec

def test_committed_spec_is_current():
    r = subprocess.run([sys.executable, "-m", "rocktalk.api.openapi", "--check"],
                       cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr


def test_every_response_is_typed():
    """A route without a response_model shows an empty 200 schema."""
    for path, method, op in _operations():
        schema = op["responses"]["200"]["content"]["application/json"]["schema"]
        assert "$ref" in schema, f"{method.upper()} {path} has no response model"


def test_data_endpoints_document_the_api_key():
    for path, method, op in _operations():
        if path in PUBLIC:
            assert "security" not in op
            continue
        assert op.get("security") == [{"APIKeyHeader": []}], path
        assert "401" in op["responses"], path
    assert SPEC["components"]["securitySchemes"]["APIKeyHeader"]["name"] == "X-API-Key"


def test_operation_ids_are_function_names():
    ids = {op["operationId"] for _, _, op in _operations()}
    assert {"report", "search_units", "unit_features", "healthz"} <= ids


def test_map_page_and_coverage_left_out():
    assert "/map" not in SPEC["paths"]
    assert "/coverage" not in SPEC["paths"]   # off unless ENABLE_COVERAGE_ENDPOINT


# ------------------------------------------------------------- the models

def test_description_sources_agree():
    assert get_args(DescriptionSource) == DESCRIPTION_SOURCES


def _roundtrip(model, payload: dict) -> dict:
    """What FastAPI sends for `payload` under `model`: validate, dump JSON."""
    ta = TypeAdapter(model)
    return json.loads(ta.dump_json(ta.validate_python(payload)))


DATASET = {
    "id": "e6a06cc1-9c53-4ae9-be94-f698f0003883", "title": "Big Hole Battlefield",
    "authors": None, "publisher": "MBMG", "series": None, "publication_date": "2004",
    "map_scale": "1:24,000", "classification": "bedrock", "source_url": None,
}
POLYGON = {"type": "Polygon",
           "coordinates": [[[-113.6, 45.6], [-113.5, 45.6], [-113.5, 45.7], [-113.6, 45.6]]]}


def test_report_passes_through_unchanged():
    payload = {"bbox": [-113.7, 45.5, -113.4, 45.8], "datasets": [{
        **DATASET, "unit_column": "MapUnit", "feature_count_in_bbox": 3,
        "features": [
            {"unit_label": "Qal", "source_layer": "MapUnitPolys",
             "attrs": {"MapUnit": "Qal", "Shape_Area": 1.5, "Notes": None}, "geometry": POLYGON},
            # numeric unit codes stay numbers; unparseable attrs come back as _raw
            {"unit_label": 12, "source_layer": None, "attrs": {"_raw": "{bad"}, "geometry": None},
            {"unit_label": None, "source_layer": "x",
             "attrs": {"nested": {"a": [1, 2]}},
             "geometry": {"type": "GeometryCollection", "geometries": [POLYGON]}},
        ],
    }]}
    out = _roundtrip(Report, payload)
    assert out == payload
    assert list(out["datasets"][0]) == list(payload["datasets"][0])   # key order kept


def test_unit_features_pass_through_unchanged():
    payload = {"type": "FeatureCollection", "unit_id": DATASET["id"],
               "dataset_id": DATASET["id"], "unit_code": "Qal", "truncated": False,
               "features": [{"type": "Feature", "geometry": POLYGON, "properties": {
                   "unit_id": DATASET["id"], "dataset_id": DATASET["id"], "unit_code": "Qal",
                   "source_layer": "MapUnitPolys", "attrs": {"MapUnit": "Qal"}}}]}
    assert _roundtrip(UnitFeatureCollection, payload) == payload
