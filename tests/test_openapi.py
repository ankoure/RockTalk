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

from api.models import (
    DataRelease,
    DescriptionSource,
    FeaturesAt,
    Report,
    UnitExtent,
    UnitFeatureCollection,
)
from api.search import DESCRIPTION_SOURCES


ROOT = Path(__file__).resolve().parent.parent
SPEC = json.loads((ROOT / "docs" / "openapi.json").read_text())
PUBLIC = {"/api/healthz", "/api/readyz", "/api/release"}


def _operations():
    for path, ops in SPEC["paths"].items():
        for method, op in ops.items():
            yield path, method, op


# --------------------------------------------------------------- the spec


def test_committed_spec_is_current():
    r = subprocess.run(
        [sys.executable, "-m", "rocktalk.api.openapi", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r.returncode == 0, r.stdout + r.stderr


def test_every_path_is_under_api():
    """The web app takes / (#191). The old paths are served, outside the spec."""
    assert SPEC["paths"]
    for path in SPEC["paths"]:
        assert path.startswith("/api/"), path


def test_every_response_is_typed():
    """A route without a response_model shows an empty 200 schema."""
    for path, method, op in _operations():
        schema = op["responses"]["200"]["content"]["application/json"]["schema"]
        assert "$ref" in schema, f"{method.upper()} {path} has no response model"


def test_data_endpoints_document_both_credentials():
    """A login token or an API key: OpenAPI lists them as alternatives."""
    for path, method, op in _operations():
        if path in PUBLIC:
            assert "security" not in op
            continue
        assert op.get("security") == [{"HTTPBearer": []}, {"APIKeyHeader": []}], path
        assert "401" in op["responses"], path
        assert "503" in op["responses"], (
            path
        )  # the identity provider's keys unreachable
    schemes = SPEC["components"]["securitySchemes"]
    assert schemes["APIKeyHeader"]["name"] == "X-API-Key"
    assert schemes["HTTPBearer"] == {
        **schemes["HTTPBearer"],
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
    }


def test_operation_ids_are_function_names():
    ids = {op["operationId"] for _, _, op in _operations()}
    assert {
        "report",
        "features_at",
        "search_units",
        "unit_features",
        "unit_extent",
        "me",
        "data_release",
        "healthz",
        "readyz",
    } <= ids


def test_data_responses_name_their_release():
    """#192: every data endpoint says which data release answered it."""
    schemas = SPEC["components"]["schemas"]
    for path, method, op in _operations():
        # /session/tiles hands out tile cookies (#184) and /me says who you are
        # (#188): not data.
        # GET /reports lists jobs, each naming the release it reads (#185).
        if path in PUBLIC or path in {
            "/api/release",
            "/api/session/tiles",
            "/api/me",
            "/api/reports",
        }:
            continue
        ref = op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
        model = schemas[ref.rsplit("/", 1)[1]]
        assert "release" in model["properties"], path
        assert "release" in model["required"], path


def test_release_endpoint():
    """Public: the map finds its tiles here before anyone signs in."""
    op = SPEC["paths"]["/api/release"]["get"]
    assert "security" not in op
    props = SPEC["components"]["schemas"]["DataRelease"]["properties"]
    assert {
        "id",
        "snapshot_at",
        "current_since",
        "datasets",
        "map_units",
        "features",
        "tiles_url",
    } <= set(props)


def test_tiles_left_out():
    """Binary range responses: documented in the description, not as an operation."""
    assert not [p for p in SPEC["paths"] if p.startswith("/tiles")]
    assert "/tiles/<release>/features.pmtiles" in SPEC["info"]["description"]


def test_coverage_left_out():
    assert "/coverage" not in SPEC["paths"]  # off unless ENABLE_COVERAGE_ENDPOINT


# ------------------------------------------------------------- the models


def test_description_sources_agree():
    assert get_args(DescriptionSource) == DESCRIPTION_SOURCES


def _roundtrip(model, payload: dict, exclude_unset: bool = False) -> dict:
    """What FastAPI sends for `payload` under `model`: validate, dump JSON."""
    ta = TypeAdapter(model)
    return json.loads(
        ta.dump_json(ta.validate_python(payload), exclude_unset=exclude_unset)
    )


DATASET = {
    "id": "e6a06cc1-9c53-4ae9-be94-f698f0003883",
    "title": "Big Hole Battlefield",
    "authors": None,
    "publisher": "MBMG",
    "series": None,
    "publication_date": "2004",
    "map_scale": "1:24,000",
    "classification": "bedrock",
    "source_url": None,
}
POLYGON = {
    "type": "Polygon",
    "coordinates": [[[-113.6, 45.6], [-113.5, 45.6], [-113.5, 45.7], [-113.6, 45.6]]],
}


REPORT_DATASET = {
    **DATASET,
    "unit_column": "MapUnit",
    "extent": [-113.8, 45.4, -113.3, 45.9],
    "feature_count": 120,
    "feature_count_in_bbox": 3,
    "units": [
        {
            "unit_code": "Qal",
            "feature_count": 2,
            "unit_id": DATASET["id"],
            "unit_code_norm": "Qal",
            "name": "Alluvium",
        },
        {
            "unit_code": "12",
            "feature_count": 1,
            "unit_id": None,
            "unit_code_norm": None,
            "name": None,
        },
    ],
}


def test_report_summary_has_no_features_key():
    """/report is served with response_model_exclude_unset: without
    geometry=true a dataset has no `features` key at all."""
    payload = {
        "bbox": [-113.7, 45.5, -113.4, 45.8],
        "geometry": False,
        "datasets": [REPORT_DATASET],
        "release": "20261122-153000",
    }
    assert _roundtrip(Report, payload, exclude_unset=True) == payload


def test_report_passes_through_unchanged():
    payload = {
        "bbox": [-113.7, 45.5, -113.4, 45.8],
        "geometry": True,
        "datasets": [
            {
                **REPORT_DATASET,
                "features": [
                    {
                        "unit_label": "Qal",
                        "source_layer": "MapUnitPolys",
                        "attrs": {"MapUnit": "Qal", "Shape_Area": 1.5, "Notes": None},
                        "geometry": POLYGON,
                    },
                    # numeric unit codes stay numbers; unparseable attrs come back as _raw
                    {
                        "unit_label": 12,
                        "source_layer": None,
                        "attrs": {"_raw": "{bad"},
                        "geometry": None,
                    },
                    {
                        "unit_label": None,
                        "source_layer": "x",
                        "attrs": {"nested": {"a": [1, 2]}},
                        "geometry": {
                            "type": "GeometryCollection",
                            "geometries": [POLYGON],
                        },
                    },
                ],
            }
        ],
        "release": None,
    }
    out = _roundtrip(Report, payload, exclude_unset=True)
    assert out == payload
    assert list(out["datasets"][0]) == list(payload["datasets"][0])  # key order kept


def test_unit_features_pass_through_unchanged():
    payload = {
        "type": "FeatureCollection",
        "unit_id": DATASET["id"],
        "dataset_id": DATASET["id"],
        "unit_code": "Qal",
        "truncated": False,
        "features": [
            {
                "type": "Feature",
                "geometry": POLYGON,
                "properties": {
                    "unit_id": DATASET["id"],
                    "dataset_id": DATASET["id"],
                    "unit_code": "Qal",
                    "source_layer": "MapUnitPolys",
                    "attrs": {"MapUnit": "Qal"},
                },
            }
        ],
        "release": "20261122-153000",
    }
    assert _roundtrip(UnitFeatureCollection, payload) == payload


def test_features_at_pass_through_unchanged():
    payload = {
        "lon": -113.55,
        "lat": 45.65,
        "tolerance": 0.0001,
        "features": [
            {
                "dataset": {**DATASET, "unit_column": "MapUnit"},
                "source_layer": "MapUnitPolys",
                "unit_code": "Qal?",
                "unit": {
                    "id": DATASET["id"],
                    "unit_code_norm": "Qal",
                    "name": "Alluvium",
                    "full_name": None,
                    "age": "Holocene",
                    "geomaterial": "sand",
                    "geomaterial_std": "Alluvial sediment",
                    "description": "Sand and gravel.",
                    "description_source": "gems_dmu",
                    "description_from": None,
                    "group": None,
                },
                "distance": 0.0,
                "attrs": {"MapUnit": "Qal?"},
            },
            {
                "dataset": {**DATASET, "unit_column": None},
                "source_layer": None,
                "unit_code": None,
                "unit": None,
                "distance": 0.00004,
                "attrs": {},
            },
            {
                # No row for Qel on this map: everything is borrowed from a neighbor (#224).
                "dataset": {**DATASET, "unit_column": "MapUnit"},
                "source_layer": "MapUnitPolys",
                "unit_code": "Qel",
                "unit": {
                    "id": None,
                    "unit_code_norm": "Qel",
                    "name": "Loess",
                    "full_name": None,
                    "age": "Holocene",
                    "geomaterial": None,
                    "geomaterial_std": None,
                    "description": "Wind-blown silt.",
                    "description_source": "gems_dmu",
                    "description_from": {
                        "unit_id": DATASET["id"],
                        "unit_code_norm": "Qel",
                        "via": "seam",
                        "dataset": DATASET,
                        "label": "Description from Open-File Report 22-15D, a neighboring map",
                    },
                    "group": None,
                },
                "distance": 0.0,
                "attrs": {"MapUnit": "Qel"},
            },
        ],
        "release": "20261122-153000",
    }
    assert _roundtrip(FeaturesAt, payload) == payload


def test_unit_extent_pass_through_unchanged():
    for bbox in ([-113.6, 45.6, -113.5, 45.7], None):
        payload = {
            "unit_id": DATASET["id"],
            "dataset_id": DATASET["id"],
            "unit_code": "Qal",
            "feature_count": 0 if bbox is None else 4,
            "bbox": bbox,
            "release": "20261122-153000",
        }
        assert _roundtrip(UnitExtent, payload) == payload


def test_data_release_pass_through_unchanged():
    payload = {
        "id": "20261122-153000",
        "snapshot_at": "2026-11-22T15:30:00Z",
        "current_since": "2026-11-22T16:10:04.512000Z",
        "datasets": 1518,
        "map_units": 70210,
        "features": 3080000,
        "tiles_url": "/tiles/20261122-153000/features.pmtiles",
        "report_max_area_km2": 250000.0,
    }
    assert _roundtrip(DataRelease, payload) == payload
    # Before any release is published: the pipeline's own tiles.
    live = {k: None for k in payload} | {"tiles_url": "/tiles/features.pmtiles"}
    assert _roundtrip(DataRelease, live) == live
