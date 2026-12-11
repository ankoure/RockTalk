"""Report jobs (#186): the shared report (rocktalk/api/bbox_report.py), one job's
run (report_job.py) and the Lambda handler (lambda_worker.py).

build_report runs DuckDB over small parquets written here, with the catalog
and unit names faked; the job and handler tests fake S3 and the report.
"""

import gzip
import json
import uuid

import geopandas as gpd
import pytest
from shapely import wkt as shapely_wkt
from sqlalchemy import create_engine, select

from ingest import feature_parquet
from api import lambda_worker, report_store
from api.features import CoveringCache, query_feature_files
from api.models import Report
from api.bbox_report import (
    ReportError,
    ReportParams,
    ReportStats,
    build_report,
    check_area,
    report_groups,
    validate_bbox,
)
from api.unit_groups import Group, Member, UnitGroups
from api.outputs import Outputs, OutputFile
from api.report_job import (
    Caps,
    JobTimeout,
    check_job_area,
    encode_result,
    file_key,
    result_key,
    run_job,
    status_key,
)


# ------------------------------------------------------------------ params


def test_params_round_trip():
    p = ReportParams.from_json(
        {
            "minx": -112,
            "miny": 33.4,
            "maxx": -111.85,
            "maxy": 33.49,
            "classification": "bedrock",
            "geometry": True,
        }
    )
    assert p.box == (-112.0, 33.4, -111.85, 33.49)
    assert ReportParams.from_json(p.to_json()) == p


def test_params_defaults():
    p = ReportParams.from_json({"minx": 0, "miny": 0, "maxx": 1, "maxy": 1})
    assert p.classification is None and p.geometry is False


@pytest.mark.parametrize(
    "params, message",
    [
        ([1, 2, 3, 4], "must be an object"),
        ({"minx": 0, "miny": 0, "maxx": 1}, "maxy must be a number"),
        ({"minx": "0", "miny": 0, "maxx": 1, "maxy": 1}, "minx must be a number"),
        ({"minx": True, "miny": 0, "maxx": 1, "maxy": 1}, "minx must be a number"),
        (
            {"minx": 0, "miny": 0, "maxx": 1, "maxy": 1, "limit": 5},
            "unknown parameters: limit",
        ),
        (
            {"minx": 0, "miny": 0, "maxx": 1, "maxy": 1, "classification": "igneous"},
            "classification must be one of",
        ),
        (
            {"minx": 0, "miny": 0, "maxx": 1, "maxy": 1, "geometry": "yes"},
            "geometry must be",
        ),
        ({"minx": 1, "miny": 0, "maxx": 0, "maxy": 1}, "invalid bbox"),
        ({"minx": 0, "miny": -91, "maxx": 1, "maxy": 1}, "invalid bbox"),
        (
            {"minx": 0, "miny": 0, "maxx": 1, "maxy": 1, "formats": ["pdf"]},
            "formats must be a list of gpkg, geojson, shp, summary",
        ),
        (
            {"minx": 0, "miny": 0, "maxx": 1, "maxy": 1, "formats": "gpkg"},
            "formats must be a list",
        ),
    ],
)
def test_params_rejected(params, message):
    with pytest.raises(ReportError, match=message):
        ReportParams.from_json(params)


def test_params_formats_are_ordered_once_and_left_out_when_none():
    """#187: formats come out in one order, each once, so identical reports
    hash alike; with none, the parameters are what they were before files
    existed (an older worker still runs them, and old reports are reused)."""
    box = {"minx": 0, "miny": 0, "maxx": 1, "maxy": 1}
    p = ReportParams.from_json({**box, "formats": ["summary", "gpkg", "summary"]})
    assert p.formats == ("gpkg", "summary") and p.polygons and not p.geometry
    assert p.to_json()["formats"] == ["gpkg", "summary"]
    assert ReportParams.from_json(p.to_json()) == p
    plain = ReportParams.from_json({**box, "formats": []})
    assert plain.formats == () and not plain.polygons
    assert "formats" not in plain.to_json()


def test_files_put_a_job_under_the_geometry_cap():
    box = {"minx": -73.5, "miny": 41.2, "maxx": -69.9, "maxy": 42.9}  # 56,000 km²
    check_job_area(ReportParams.from_json(box), Caps())
    with pytest.raises(
        ReportError, match=r"a report job with files \(formats\) accepts up to 10,000"
    ):
        check_job_area(ReportParams.from_json({**box, "formats": ["summary"]}), Caps())
    with pytest.raises(ReportError, match=r"with geometry=true accepts"):
        check_job_area(
            ReportParams.from_json({**box, "geometry": True, "formats": ["gpkg"]}),
            Caps(),
        )


def test_validate_bbox():
    validate_bbox(-180, -90, 180, 90)
    with pytest.raises(ReportError):
        validate_bbox(0, 0, 0, 1)


def test_area_caps():
    box = (-73.5, 41.2, -69.9, 42.9)  # Massachusetts, about 56,000 km²
    check_area(box, False, max_area_km2=1000, summary_max_area_km2=250_000)
    check_area(box, True, max_area_km2=0, summary_max_area_km2=1)  # 0: no cap
    with pytest.raises(
        ReportError, match=r"/report with geometry=true accepts up to 1,000 km²"
    ):
        check_area(box, True, max_area_km2=1000, summary_max_area_km2=250_000)
    with pytest.raises(ReportError, match=r"a report job accepts up to 10,000 km²"):
        check_area(
            box, False, max_area_km2=0, summary_max_area_km2=10_000, what="a report job"
        )


# ----------------------------------------------------------- build_report


def _square(x, y, size=1.0):
    return f"POLYGON(({x} {y},{x + size} {y},{x + size} {y + size},{x} {y + size},{x} {y}))"


ROWS = [
    ("poly", {"MapUnit": " Qal\t", "x": 1}, _square(0, 0)),
    ("poly", {"MapUnit": "Qal", "x": 2}, _square(1, 0)),
    ("poly", {"MapUnit": "Tb", "x": 3}, _square(0, 1)),
    ("poly", {"MapUnit": 12.0, "x": 4}, _square(1, 1)),
    ("poly", {"MapUnit": "", "x": 5}, _square(5, 5)),
    ("poly", {"MapUnit": "Qal/Tb", "x": 7}, _square(20, 20, 2)),
]
OTHER_ROWS = [("lines", {"SYM": "Kd"}, _square(1.5, 1.5))]

DS_A = "00000000-0000-0000-0000-00000000000a"
DS_B = "00000000-0000-0000-0000-00000000000b"
DS_C = "00000000-0000-0000-0000-00000000000c"  # no features in the test box


def _write(path, rows, sorted_layout=True):
    frame = gpd.GeoDataFrame(
        {
            "source_layer": [r[0] for r in rows],
            "attrs": [json.dumps(r[1]) for r in rows],
            "geom": [shapely_wkt.loads(r[2]) for r in rows],
        },
        geometry="geom",
        crs="EPSG:4326",
    )
    if sorted_layout:
        feature_parquet.write_feature_parquet(frame, path)
    else:
        frame.to_parquet(path, index=False)


def _row(ds, key, unit_column, title, feature_count):
    return {
        "id": ds,
        "s3_feature_key": key,
        "unit_column": unit_column,
        "title": title,
        "authors": "A. Mapper",
        "publisher": "Survey",
        "series": "OF",
        "publication_date": "2001",
        "map_scale": "1:24,000",
        "source_url": None,
        "classification": "bedrock",
        "bbox_minx": 0.0,
        "bbox_miny": 0.0,
        "bbox_maxx": 22.0,
        "bbox_maxy": 22.0,
        "feature_count": feature_count,
    }


@pytest.fixture
def world(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
    except Exception as e:  # offline
        pytest.skip(f"duckdb spatial unavailable: {e}")
    _write(tmp_path / "a.parquet", ROWS)
    _write(tmp_path / "b.parquet", OTHER_ROWS, sorted_layout=False)  # pre-#101 layout
    _write(tmp_path / "c.parquet", [("poly", {"MapUnit": "Qal"}, _square(50, 50))])
    catalog_rows = [
        _row(DS_A, "a.parquet", "MapUnit", "Alpha quad", 6),
        _row(DS_B, "b.parquet", "SYM", "Beta quad", 1),
        _row(DS_C, "c.parquet", "MapUnit", "Gamma quad", 1),
    ]
    calls = {"catalog": [], "units": []}

    def catalog(box, classification):
        calls["catalog"].append((box, classification))
        return catalog_rows

    def units(ids):
        calls["units"].append(sorted(ids))
        info = {
            (DS_A, "Qal"): {"id": "u-qal", "name": "Alluvium"},
            (DS_A, "Tb"): {"id": "u-tb", "name": "Basalt"},
        }
        return {}, {DS_A: {"Qal", "Tb"}, DS_B: set()}, info

    cache = CoveringCache()

    def query_files(files, build):
        return query_feature_files(
            files, build, lambda s, p: con.execute(s, p).fetchall(), cache
        )

    def run(box, geometry=False, classification=None, stats=None, groups=None):
        return build_report(
            box,
            classification=classification,
            geometry=geometry,
            catalog=catalog,
            query_files=query_files,
            feature_url=lambda k: str(tmp_path / k),
            units=units,
            groups=groups,
            stats=stats,
        )

    run.calls = calls
    return run


def _group(gid, keys, label=None, kind="same_text"):
    members = tuple(
        Member(ds, norm, {"id": ds, "title": f"map {ds[-1]}"}) for ds, norm in keys
    )
    lab = dict(zip(("label_unit_id", "label_code_norm", "label_name"), label or ()))
    return Group(gid, kind, members, **lab)


def test_report_lists_a_group_once(world):
    """Qal on A and Kd on B are one unit (as Qel is on CGS OF-22's four
    sheets): unit_groups has it once, its features summed (#222)."""
    asked = []

    def groups(keys):
        asked.append(keys)
        g = _group(7, [(DS_A, "Qal"), (DS_B, "Kd"), (DS_C, "Qal")])
        return UnitGroups({(DS_A, "Qal"): 7, (DS_B, "Kd"): 7}, {7: g})

    out = world((0, 0, 2, 2), groups=groups)
    assert asked == [{(DS_A, "Qal"), (DS_A, "Tb")}]  # B's Kd has no unit row here
    a, b = out["datasets"]
    assert [u["group_id"] for u in a["units"]] == [7, None, None]
    (g,) = out["unit_groups"]
    assert g == {
        "group_id": 7,
        "kind": "same_text",
        "unit_id": "u-qal",
        "unit_code_norm": "Qal",
        "name": "Alluvium",
        "member_count": 3,
        "feature_count": 2,
        "maps": [
            {
                "dataset_id": DS_A,
                "title": "Alpha quad",
                "unit_id": "u-qal",
                "unit_code_norm": "Qal",
                "unit_codes": ["Qal"],
                "feature_count": 2,
            }
        ],
    }
    Report.model_validate(out)


def test_report_groups_sum_over_maps():
    """report_groups on its own: a unit on two maps, named by its label."""
    ds = [
        {
            "id": "a",
            "title": "A",
            "units": [
                {
                    "unit_code": "Qel",
                    "feature_count": 3,
                    "unit_id": "ua",
                    "unit_code_norm": "Qel",
                    "name": "Loess",
                    "group_id": 1,
                },
                {
                    "unit_code": "Qel?",
                    "feature_count": 1,
                    "unit_id": "ua",
                    "unit_code_norm": "Qel",
                    "name": "Loess",
                    "group_id": 1,
                },
                {
                    "unit_code": "Qa",
                    "feature_count": 9,
                    "unit_id": "uq",
                    "unit_code_norm": "Qa",
                    "name": "Alluvium",
                    "group_id": None,
                },
            ],
        },
        {
            "id": "b",
            "title": "B",
            "units": [
                {
                    "unit_code": "Qel",
                    "feature_count": 5,
                    "unit_id": "ub",
                    "unit_code_norm": "Qel",
                    "name": "Eolian loess",
                    "group_id": 1,
                }
            ],
        },
    ]
    unit_groups = UnitGroups(
        {}, {1: _group(1, [("a", "Qel"), ("b", "Qel"), ("c", "Qel"), ("d", "Qel")])}
    )
    (g,) = report_groups(ds, unit_groups)
    assert (g["feature_count"], g["member_count"], g["unit_id"], g["name"]) == (
        9,
        4,
        "ub",
        "Eolian loess",
    )  # no label: the map with the most features
    assert [
        (m["dataset_id"], m["unit_codes"], m["feature_count"]) for m in g["maps"]
    ] == [("b", ["Qel"], 5), ("a", ["Qel", "Qel?"], 4)]
    unit_groups.groups[1] = _group(
        1, [("a", "Qel"), ("b", "Qel")], ("ua", "Qel", "Loess")
    )
    (g,) = report_groups(ds, unit_groups)
    assert (g["unit_id"], g["name"], g["member_count"]) == ("ua", "Loess", 2)


def test_report_counts_and_names_units(world):
    stats = ReportStats()
    out = world((0, 0, 2, 2), stats=stats)
    assert out["bbox"] == [0, 0, 2, 2] and out["geometry"] is False
    a, b = out["datasets"]  # C has nothing in the box and is left out
    assert (
        a["id"],
        a["feature_count_in_bbox"],
        b["id"],
        b["feature_count_in_bbox"],
    ) == (DS_A, 4, DS_B, 1)
    assert a["units"] == [
        {
            "unit_code": "Qal",
            "feature_count": 2,
            "unit_id": "u-qal",
            "unit_code_norm": "Qal",
            "name": "Alluvium",
            "group_id": None,
        },
        {
            "unit_code": "12",
            "feature_count": 1,
            "unit_id": None,
            "unit_code_norm": None,
            "name": None,
            "group_id": None,
        },
        {
            "unit_code": "Tb",
            "feature_count": 1,
            "unit_id": "u-tb",
            "unit_code_norm": "Tb",
            "name": "Basalt",
            "group_id": None,
        },
    ]
    assert out["unit_groups"] == []
    assert a["extent"] == [0.0, 0.0, 22.0, 22.0] and a["feature_count"] == 6
    assert "features" not in a
    assert (stats.files, stats.datasets, stats.features) == (3, 2, 5)
    assert set(stats.seconds) == {"catalog", "duckdb", "units", "total"}
    assert world.calls["units"] == [sorted([DS_A, DS_B])]
    Report.model_validate(out)


def test_report_with_geometry(world):
    out = world((4.5, 4.5, 6, 6), geometry=True)
    (a,) = out["datasets"]
    assert a["units"] == []  # the one feature has an empty code
    (f,) = a["features"]
    assert f["unit_label"] == "" and f["source_layer"] == "poly"
    assert f["attrs"] == {"MapUnit": "", "x": 5}
    assert f["geometry"]["type"] == "Polygon"


def test_empty_box_skips_duckdb_and_units(world):
    out = world((100, 10, 101, 11))
    assert out == {
        "bbox": [100, 10, 101, 11],
        "geometry": False,
        "datasets": [],
        "unit_groups": [],
        "release": None,
    }
    assert world.calls["units"] == []


def test_release_reaches_the_document():
    """/report passes the data release it read (#192); it's in the document."""
    out = build_report(
        (0, 0, 1, 1),
        classification=None,
        geometry=False,
        catalog=lambda box, cls: [],
        query_files=None,
        feature_url=str,
        units=None,
        release="20261122-153000",
    )
    assert out["release"] == "20261122-153000"


def test_classification_reaches_the_catalog(world):
    world((0, 0, 1, 1), classification="surficial")
    assert world.calls["catalog"][-1] == ((0, 0, 1, 1), "surficial")


# --------------------------------------------------------------- run_job


class FakeS3:
    def __init__(self, fail_puts=0):
        self.objects: dict[str, dict] = {}
        self.history: list[tuple[str, dict]] = []
        self.fail_puts = fail_puts

    def put_object(self, Bucket, Key, Body, **kw):
        if self.fail_puts:
            self.fail_puts -= 1
            raise ConnectionError("S3 unreachable")
        self.objects[Key] = {"Body": Body, **kw}
        if Key.endswith("status.json"):
            self.history.append((Key, json.loads(Body)))

    def upload_file(self, Filename, Bucket, Key, ExtraArgs=None):
        with open(Filename, "rb") as f:
            self.objects[Key] = {"Body": f.read(), **(ExtraArgs or {})}

    def status(self, job_id):
        return json.loads(self.objects[status_key(job_id)]["Body"])

    def states(self, job_id):
        return [st["status"] for k, st in self.history if k == status_key(job_id)]


def _job(params=None, **extra):
    return {
        "id": str(uuid.uuid4()),
        "kind": "report",
        "params": params
        or {"minx": -111.95, "miny": 33.40, "maxx": -111.85, "maxy": 33.49},
        **extra,
    }


REPORT = {
    "bbox": [-111.95, 33.4, -111.85, 33.49],
    "geometry": False,
    "release": None,
    "datasets": [
        {
            "id": DS_A,
            "title": "Alpha quad",
            "authors": None,
            "publisher": "Survey",
            "series": None,
            "publication_date": None,
            "map_scale": None,
            "classification": "bedrock",
            "source_url": None,
            "unit_column": "MapUnit",
            "extent": [0, 0, 1, 1],
            "feature_count": 3,
            "feature_count_in_bbox": 2,
            "units": [
                {
                    "unit_code": "Qal",
                    "feature_count": 2,
                    "unit_id": None,
                    "unit_code_norm": None,
                    "name": None,
                }
            ],
        }
    ],
}


def _build(doc=REPORT, error=None, seen=None):
    def build(params, stats, release):
        if seen is not None:
            seen.append(release)
        stats.files, stats.datasets, stats.features = 7, 1, 2
        if error:
            raise error
        return doc

    return build


def test_job_done():
    s3, job = FakeS3(), _job()
    st = run_job(job, build=_build(), s3=s3, bucket="b", worker={"runtime": "test"})
    assert st["status"] == "done" and st["error"] is None
    assert s3.states(job["id"]) == ["running", "done"]
    assert (
        st["result_key"]
        == result_key(job["id"])
        == f"reports/{job['id']}/result.json.gz"
    )
    obj = s3.objects[st["result_key"]]
    assert obj["ContentEncoding"] == "gzip" and obj["ContentType"] == "application/json"
    assert json.loads(gzip.decompress(obj["Body"])) == REPORT
    assert st["result_bytes"] == len(obj["Body"])
    assert st["metrics"]["files"] == 7 and st["metrics"]["peak_rss_mb"] > 0
    assert st["worker"] == {"runtime": "test"}
    assert st["params"]["classification"] is None  # normalised
    assert s3.status(job["id"]) == st


@pytest.mark.parametrize(
    "job, message",
    [
        (_job({"minx": 1, "miny": 0, "maxx": 0, "maxy": 1}), "invalid bbox"),
        (_job(kind="export"), "unknown job kind"),
        (
            _job({"minx": -125, "miny": 25, "maxx": -66, "maxy": 49, "geometry": True}),
            "a report job with geometry=true accepts up to 10,000 km²",
        ),
    ],
)
def test_job_rejected_is_final(job, message):
    s3 = FakeS3()
    st = run_job(job, build=_build(), s3=s3, bucket="b")
    assert st["status"] == "failed" and message in st["error"]
    assert s3.states(job["id"]) == ["failed"]
    assert result_key(job["id"]) not in s3.objects


def test_job_reads_its_release():
    """#192: the job reads the release its message names; none, the pipeline's tables."""
    s3, seen = FakeS3(), []
    st = run_job(
        _job(release="20261122-153000"), build=_build(seen=seen), s3=s3, bucket="b"
    )
    run_job(_job(), build=_build(seen=seen), s3=s3, bucket="b")
    assert seen == ["20261122-153000", None]
    assert st["release"] == "20261122-153000"


def test_job_with_a_bad_release_is_final():
    s3 = FakeS3()
    st = run_job(_job(release="latest"), build=_build(), s3=s3, bucket="b")
    assert st["status"] == "failed" and "not a release id" in st["error"]


def test_job_without_cap_runs_big_summaries():
    s3 = FakeS3()
    job = _job({"minx": -125, "miny": 25, "maxx": -66, "maxy": 49})
    assert (
        run_job(job, build=_build(), s3=s3, bucket="b", caps=Caps())["status"] == "done"
    )


def test_job_without_an_id_writes_nothing():
    s3 = FakeS3()
    for body in ({"params": {}}, {"id": "nope"}, ["not", "a", "job"]):
        with pytest.raises(ValueError, match="no valid id"):
            run_job(body, build=_build(), s3=s3, bucket="b")
    assert s3.objects == {}


def test_job_error_is_retried_then_failed():
    job = _job()
    s3 = FakeS3()
    with pytest.raises(ConnectionError):
        run_job(
            job,
            build=_build(error=ConnectionError("db down")),
            s3=s3,
            bucket="b",
            attempt=1,
            max_attempts=2,
        )
    st = s3.status(job["id"])
    assert (
        st["status"] == "queued"
        and st["error"] == "attempt 1 of 2: ConnectionError: db down"
    )
    with pytest.raises(ConnectionError):
        run_job(
            job,
            build=_build(error=ConnectionError("db down")),
            s3=s3,
            bucket="b",
            attempt=2,
            max_attempts=2,
        )
    st = s3.status(job["id"])
    assert st["status"] == "failed" and st["attempt"] == 2
    assert st["metrics"]["files"] == 7
    assert s3.states(job["id"]) == ["running", "queued", "running", "failed"]


def test_job_timeout_is_final():
    s3, job = FakeS3(), _job()
    st = run_job(
        job,
        build=_build(error=JobTimeout("ran out of time")),
        s3=s3,
        bucket="b",
        attempt=1,
        max_attempts=2,
    )
    assert st["status"] == "failed" and st["error"] == "ran out of time"


def test_result_upload_failure_is_retried():
    s3, job = FakeS3(), _job()
    real_put = s3.put_object

    def put(Bucket, Key, Body, **kw):
        if Key.endswith("result.json.gz"):
            raise ConnectionError("S3 unreachable")
        real_put(Bucket, Key, Body, **kw)

    s3.put_object = put
    with pytest.raises(ConnectionError):
        run_job(job, build=_build(), s3=s3, bucket="b", attempt=1, max_attempts=2)
    assert s3.status(job["id"])["status"] == "queued"


def test_result_is_what_report_endpoint_sends():
    """The job's document is byte-for-byte what FastAPI sends for /report's
    response_model=Report, response_model_exclude_unset=True."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    doc = json.loads(json.dumps(REPORT))
    doc["datasets"][0]["publication_date"] = "2001-05"
    doc["datasets"][0]["map_scale"] = "1:24,000"

    @app.get("/report", response_model=Report, response_model_exclude_unset=True)
    def report():
        return doc

    sent = TestClient(app).get("/report").content
    assert gzip.decompress(encode_result(doc)) == sent


# ------------------------------------------------------ files (#187)

FILE_NAMES = {
    "gpkg": [("geology.gpkg", "application/geopackage+sqlite3")],
    "geojson": [("geology.geojson", "application/geo+json")],
    "shp": [("geology_shp.zip", "application/zip")],
    "summary": [
        ("summary.html", "text/html; charset=utf-8"),
        ("summary.json", "application/json"),
    ],
}


def _outputs(seen=None, error=None, withheld=("d9",)):
    """A MakeOutputs that writes each file the params ask for, as
    outputs.build_outputs names them, and hands it to on_file."""

    def outputs(params, release, out_dir, on_file):
        if seen is not None:
            seen.append((params.formats, release, out_dir))
        if error:
            raise error
        files = []
        for fmt in params.formats:
            for name, ctype in FILE_NAMES[fmt]:
                path = out_dir / name
                path.write_bytes(f"{fmt}:{name}".encode())
                f = OutputFile(fmt, name, ctype, path.stat().st_size)
                files.append(f)
                on_file(f, path)
                # The job deletes each file once it's uploaded.
                assert not path.exists()
        return Outputs(files, datasets_read=3, features=11, withheld=list(withheld))

    return outputs


FILES_PARAMS = {
    "minx": -111.95,
    "miny": 33.40,
    "maxx": -111.85,
    "maxy": 33.49,
    "formats": ["summary", "gpkg"],
}


def test_job_with_files_uploads_each_beside_the_result():
    s3, seen = FakeS3(), []
    job = _job(FILES_PARAMS, release="20261122-153000")
    st = run_job(job, build=_build(), outputs=_outputs(seen), s3=s3, bucket="b")
    assert st["status"] == "done", st["error"]
    ((formats, release, out_dir),) = seen
    assert formats == ("gpkg", "summary") and release == "20261122-153000"
    assert not out_dir.exists()  # the temporary directory is gone
    assert st["params"]["formats"] == ["gpkg", "summary"]
    out = st["outputs"]
    assert [f["name"] for f in out["files"]] == [
        "geology.gpkg",
        "summary.html",
        "summary.json",
    ]
    gpkg = out["files"][0]
    assert gpkg == {
        "format": "gpkg",
        "name": "geology.gpkg",
        "key": file_key(job["id"], "geology.gpkg"),
        "content_type": "application/geopackage+sqlite3",
        "bytes": len(b"gpkg:geology.gpkg"),
    }
    assert gpkg["key"] == f"reports/{job['id']}/geology.gpkg"
    for f in out["files"]:
        obj = s3.objects[f["key"]]
        assert (
            obj["ContentType"] == f["content_type"] and len(obj["Body"]) == f["bytes"]
        )
    assert out["withheld"] == ["d9"] and out["features"] == 11
    assert out["seconds"] >= 0
    assert result_key(job["id"]) in s3.objects  # the JSON result as before


def test_job_without_files_makes_none():
    s3, seen = FakeS3(), []
    st = run_job(_job(), build=_build(), outputs=_outputs(seen), s3=s3, bucket="b")
    assert st["status"] == "done" and st["outputs"] is None and seen == []


def test_job_with_files_needs_a_worker_that_makes_them():
    s3 = FakeS3()
    st = run_job(_job(FILES_PARAMS), build=_build(), s3=s3, bucket="b")
    assert st["status"] == "failed" and "can't make files" in st["error"]


def test_files_over_the_geometry_cap_are_refused():
    s3 = FakeS3()
    job = _job({"minx": -125, "miny": 25, "maxx": -66, "maxy": 49, "formats": ["gpkg"]})
    st = run_job(job, build=_build(), outputs=_outputs(), s3=s3, bucket="b")
    assert st["status"] == "failed" and "with files (formats)" in st["error"]


def test_files_out_of_time_is_final():
    s3 = FakeS3()
    st = run_job(
        _job(FILES_PARAMS),
        build=_build(),
        outputs=_outputs(error=JobTimeout("ran out of time")),
        s3=s3,
        bucket="b",
        attempt=1,
        max_attempts=2,
    )
    assert st["status"] == "failed" and st["error"] == "ran out of time"


def test_files_error_is_retried():
    s3, job = FakeS3(), _job(FILES_PARAMS)
    with pytest.raises(OSError):
        run_job(
            job,
            build=_build(),
            outputs=_outputs(error=OSError("No space left on device")),
            s3=s3,
            bucket="b",
            attempt=1,
            max_attempts=2,
        )
    st = s3.status(job["id"])
    assert st["status"] == "queued" and "No space left" in st["error"]


# --------------------------------------------------------- Lambda handler


class FakeContext:
    function_version = "$LATEST"
    aws_request_id = "req-1"
    memory_limit_in_mb = "4096"

    def get_remaining_time_in_millis(self):
        return 900_000


class FakeDuck:
    def interrupt(self):
        raise AssertionError("the timer shouldn't fire")


@pytest.fixture
def store(tmp_path):
    """The report table on SQLite, with two submitted jobs' rows."""
    engine = create_engine(f"sqlite:///{tmp_path / 'reports.db'}")
    report_store.metadata.create_all(engine)
    yield report_store.ReportStore(engine)
    engine.dispose()


@pytest.fixture
def worker(monkeypatch, store):
    s3 = FakeS3()
    state = lambda_worker.State(
        engine=None,
        duck=FakeDuck(),
        s3=s3,
        bucket="b",
        features_base_url=None,
        s3_provider="credential_chain",
        setup_seconds=1.5,
        covering=CoveringCache(),
        store=store,
        setup_steps={"imports": 0.5, "spatial": 1.0},
    )
    state.build = _build()
    state.outputs = _outputs()
    monkeypatch.setattr(lambda_worker, "_state", None)
    monkeypatch.setattr(lambda_worker, "connect", lambda: state)
    return s3


def _submitted(store, params=None) -> dict:
    """A job as POST /reports queues it: a row, and its message."""
    owner = report_store.Owner(
        "5d6f2a40-1b0e-4a8e-9a43-0c2d3a1b0a0a",
        api_key_id="5d6f2a40-1b0e-4a8e-9a43-0c2d3a1b0a0a",
    )
    row, created = store.submit(
        owner,
        "report",
        params
        or {
            "minx": -111.95,
            "miny": 33.40,
            "maxx": -111.85,
            "maxy": 33.49,
            "classification": None,
            "geometry": False,
        },
        "20261122-153000",
    )
    assert created
    return {
        "id": row["id"],
        "kind": "report",
        "params": row["params"],
        "release": row["data_release"],
    }


def _report_row(store, job) -> dict:
    with store.engine.connect() as conn:
        return dict(
            conn.execute(
                select(report_store.report_table).where(
                    report_store.report_table.c.id == job["id"]
                )
            )
            .mappings()
            .one()
        )


def _sqs(*bodies, receive_count="1"):
    return {
        "Records": [
            {
                "messageId": f"m{i}",
                "body": b if isinstance(b, str) else json.dumps(b),
                "attributes": {"ApproximateReceiveCount": receive_count},
            }
            for i, b in enumerate(bodies)
        ]
    }


def test_handler_runs_sqs_jobs(worker):
    first, second = _job(), _job()
    assert lambda_worker.handler(_sqs(first), FakeContext()) == {
        "batchItemFailures": []
    }
    lambda_worker.handler(_sqs(second), FakeContext())
    st1, st2 = worker.status(first["id"]), worker.status(second["id"])
    assert st1["status"] == "done" and st2["status"] == "done"
    assert st1["worker"]["cold_start"] is True and st1["worker"]["setup_seconds"] == 1.5
    assert (
        st2["worker"]["cold_start"] is False and st2["worker"]["setup_seconds"] == 0.0
    )
    assert st1["worker"]["setup_steps"] == {"imports": 0.5, "spatial": 1.0}
    assert st2["worker"]["setup_steps"] == {}
    assert st1["worker"]["memory_mb"] == 4096
    assert st1["worker"]["s3_credentials"] == "credential_chain"


def test_handler_reports_failures_to_sqs(worker, monkeypatch):
    lambda_worker._get_state()[0].build = _build(error=ConnectionError("db down"))
    good_shape = _job()
    out = lambda_worker.handler(
        _sqs(good_shape, "not json", {"no": "id"}, receive_count="2"), FakeContext()
    )
    assert out == {
        "batchItemFailures": [
            {"itemIdentifier": "m0"},
            {"itemIdentifier": "m1"},
            {"itemIdentifier": "m2"},
        ]
    }
    assert worker.status(good_shape["id"])["status"] == "failed"  # attempt 2 of 2


def test_handler_keeps_the_report_row(worker, store):
    """#185: a job POST /reports queued has its row marked running, then done."""
    job = _submitted(store)
    seen = []
    lambda_worker._get_state()[0].build = _build(seen=seen)
    assert lambda_worker.handler(_sqs(job), FakeContext()) == {"batchItemFailures": []}
    row = _report_row(store, job)
    assert seen == ["20261122-153000"]
    assert row["status"] == "done" and row["attempts"] == 1
    assert row["result_key"] == result_key(job["id"]) and row["result_bytes"] > 0
    assert (
        row["files_read"] == 7
        and row["features_in_bbox"] == 2
        and row["peak_rss_bytes"] > 0
    )
    assert row["started_at"] is not None and row["finished_at"] is not None


def test_handler_records_the_files_on_the_row(worker, store):
    """#187: the row lists the files, for GET /reports/{id} to sign links to."""
    params = {**FILES_PARAMS, "classification": None, "geometry": False}
    job = _submitted(store, params)
    assert lambda_worker.handler(_sqs(job), FakeContext()) == {"batchItemFailures": []}
    row = _report_row(store, job)
    assert row["status"] == "done"
    assert [f["key"] for f in row["outputs"]["files"]] == [
        f"reports/{job['id']}/geology.gpkg",
        f"reports/{job['id']}/summary.html",
        f"reports/{job['id']}/summary.json",
    ]
    assert row["outputs"]["withheld"] == ["d9"]
    assert _report_row(store, _submitted(store))["outputs"] is None  # none asked for


def test_worker_files_out_of_time(tmp_path):
    """The timer's interrupt stops the files' queries too: the job fails as
    out of time, instead of being retried."""
    import duckdb

    class Interrupted:
        def execute(self, *a):
            raise duckdb.InterruptException("INTERRUPT Error: Interrupted!")

    state = lambda_worker.State(
        engine=None,
        duck=Interrupted(),
        s3=None,
        bucket="b",
        features_base_url=None,
        s3_provider=None,
        setup_seconds=0,
        covering=CoveringCache(),
        store=None,
    )
    params = ReportParams.from_json(FILES_PARAMS)
    with pytest.raises(JobTimeout, match="ran out of time"):
        state.outputs(params, None, tmp_path, lambda f, p: None)


def test_handler_marks_a_retry_then_a_failure(worker, store):
    job = _submitted(store)
    lambda_worker._get_state()[0].build = _build(error=ConnectionError("db down"))
    lambda_worker.handler(_sqs(job, receive_count="1"), FakeContext())
    row = _report_row(store, job)
    assert row["status"] == "queued" and row["attempts"] == 1
    assert row["error"] == "attempt 1 of 2: ConnectionError: db down"
    lambda_worker.handler(_sqs(job, receive_count="2"), FakeContext())
    row = _report_row(store, job)
    assert row["status"] == "failed" and row["attempts"] == 2
    assert row["error"] == "ConnectionError: db down"


def _failed_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "WARNING"
        and r.getMessage().startswith(lambda_worker.FAILED_LOG)
    ]


def test_handler_logs_each_failed_job_once(worker, store, caplog):
    """#194: a metric filter in terraform/monitoring.tf counts these lines,
    and an alarm emails when there are any. Not for a job that's done, nor
    for an attempt SQS will retry."""
    caplog.set_level("INFO", logger=lambda_worker.log.name)
    lambda_worker.handler(_sqs(_job()), FakeContext())
    rejected = _job(
        {"minx": -125, "miny": 25, "maxx": -66, "maxy": 49, "geometry": True}
    )
    lambda_worker.handler(_sqs(rejected), FakeContext())
    (line,) = _failed_lines(caplog)
    assert line.startswith(f"report job failed: {rejected['id']}: ")
    assert "10,000 km²" in line

    caplog.clear()
    retried = _submitted(store)
    lambda_worker._get_state()[0].build = _build(error=ConnectionError("db down"))
    lambda_worker.handler(_sqs(retried, receive_count="1"), FakeContext())
    assert _failed_lines(caplog) == []
    lambda_worker.handler(_sqs(retried, receive_count="2"), FakeContext())
    assert _failed_lines(caplog) == [
        f"report job failed: {retried['id']}, on attempt 2 of 2: "
        "ConnectionError: db down"
    ]


def test_handler_marks_a_rejected_job_failed(worker, store):
    job = _submitted(
        store,
        {
            "minx": -125,
            "miny": 25,
            "maxx": -66,
            "maxy": 49,
            "classification": None,
            "geometry": True,
        },
    )
    lambda_worker.handler(_sqs(job), FakeContext())
    row = _report_row(store, job)
    assert row["status"] == "failed" and "10,000 km²" in row["error"]


def test_handler_runs_jobs_without_a_row(worker, store):
    """rocktalk/ops/report_jobs.py queues jobs with no row: nothing to update."""
    job = _job()
    assert lambda_worker.handler(_sqs(job), FakeContext()) == {"batchItemFailures": []}
    assert worker.status(job["id"])["status"] == "done"


class FakeConn:
    def __init__(self, found):
        self.found, self.sql = found, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.sql.append((str(sql), params))
        return self

    def first(self):
        return ("search_path",) if self.found else None


class FakeEngine:
    def __init__(self, found=True):
        self.conns, self.found = [], found

    def connect(self):
        self.conns.append(FakeConn(self.found))
        return self.conns[-1]


def test_worker_reads_the_release_schema():
    """Each connection the report opens puts the release's schema first, as
    the API's _db does; none for the pipeline's tables."""
    engine = FakeEngine()
    state = lambda_worker.State(
        engine=engine,
        duck=None,
        s3=None,
        bucket="b",
        features_base_url=None,
        s3_provider=None,
        setup_seconds=0,
        covering=CoveringCache(),
        store=None,
    )
    with state.db("20261122-153000"):
        pass
    with state.db(None):
        pass
    ((sql, params),) = engine.conns[0].sql
    assert "set_config('search_path'" in sql
    assert params == {"schema": "release_20261122_153000", "is_local": True}
    assert engine.conns[1].sql == []
    # The files (#187) open theirs the same way.
    with lambda_worker._ReleaseDb(state, "20261122-153000").connect():
        pass
    assert engine.conns[2].sql[0][1]["schema"] == "release_20261122_153000"
    with pytest.raises(ReportError, match="no longer exists"):
        with lambda_worker.State(
            engine=FakeEngine(found=False),
            duck=None,
            s3=None,
            bucket="b",
            features_base_url=None,
            s3_provider=None,
            setup_seconds=0,
            covering=CoveringCache(),
            store=None,
        ).db("20261122-153000"):
            pass


def test_handler_rejected_job_is_not_retried(worker):
    job = _job({"minx": 1, "miny": 0, "maxx": 0, "maxy": 1})
    assert lambda_worker.handler(_sqs(job), FakeContext()) == {"batchItemFailures": []}
    assert worker.status(job["id"])["status"] == "failed"


def test_handler_direct_invoke_returns_status(worker):
    job = _job()
    st = lambda_worker.handler(job, FakeContext())
    assert st["status"] == "done" and st["id"] == job["id"]


def test_duckdb_config(monkeypatch):
    for k in ("DUCKDB_EXTENSION_DIRECTORY", "DUCKDB_MEMORY_LIMIT", "DUCKDB_THREADS"):
        monkeypatch.delenv(k, raising=False)
    assert lambda_worker.duckdb_config() == {
        "home_directory": "/tmp",
        "temp_directory": "/tmp/duckdb",
        "autoinstall_known_extensions": False,
    }
    monkeypatch.setenv("DUCKDB_EXTENSION_DIRECTORY", "/opt/duckdb/extensions")
    monkeypatch.setenv("DUCKDB_MEMORY_LIMIT", "2900MB")
    monkeypatch.setenv("DUCKDB_THREADS", "8")
    cfg = lambda_worker.duckdb_config()
    assert (cfg["extension_directory"], cfg["memory_limit"], cfg["threads"]) == (
        "/opt/duckdb/extensions",
        "2900MB",
        8,
    )


def test_caps_from_env(monkeypatch):
    monkeypatch.delenv("REPORT_JOB_MAX_AREA_KM2", raising=False)
    monkeypatch.setenv("REPORT_JOB_SUMMARY_MAX_AREA_KM2", "500000")
    assert lambda_worker.caps_from_env() == Caps(
        max_area_km2=10_000, summary_max_area_km2=500_000
    )


def test_summary_shows_a_cold_starts_setup_steps():
    from ops.report_jobs import _summary

    st = {
        "status": "done",
        "seconds": 1.9,
        "worker": {
            "cold_start": True,
            "setup_seconds": 29.3,
            "setup_steps": {"imports": 5.6, "spatial": 20.1},
        },
    }
    assert _summary(st) == "done; 1.9 s; cold (setup 29.3 s: imports 5.6, spatial 20.1)"
    st["worker"].pop("setup_steps")  # a status from before the steps were timed
    assert _summary(st) == "done; 1.9 s; cold (setup 29.3 s)"
