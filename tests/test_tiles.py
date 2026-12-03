"""The map's vector tiles (#101): the build (rocktalk/publish/build_tiles.py) and the
range requests the API answers for them (rocktalk/api/tiles.py)."""

import gzip
import json
import shutil
import subprocess

import geopandas as gpd
import pytest
from shapely import wkt as shapely_wkt

from publish import build_tiles
from ingest import feature_parquet
from publish import tile_schema
from api.tiles import (
    CACHE_CONTROL,
    MAX_RANGE_BYTES,
    FileTiles,
    RangeNotSatisfiable,
    S3Tiles,
    TilesNotFound,
    parse_range,
    response_headers,
)


# --------------------------------------------------------------- ranges


def test_parse_range():
    assert parse_range("bytes=0-16383") == (0, 16383)
    assert parse_range(" bytes=10-10 ") == (10, 10)


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "bytes=5-",
        "bytes=-5",
        "bytes=0-1,4-5",
        "items=0-1",
        "bytes=9-3",
        f"bytes=0-{MAX_RANGE_BYTES}",
    ],
)
def test_parse_range_rejects(header):
    with pytest.raises(ValueError):
        parse_range(header)


def test_file_tiles(tmp_path):
    p = tmp_path / "t.pmtiles"
    p.write_bytes(bytes(range(100)))
    c = FileTiles(p).read(10, 19)
    assert (c.data, c.start, c.end, c.size) == (bytes(range(10, 20)), 10, 19, 100)
    tail = FileTiles(p).read(90, 16383)  # the client's first read can pass the end
    assert (tail.end, len(tail.data)) == (99, 10)
    h = response_headers(c)
    assert h["Content-Range"] == "bytes 10-19/100" and h["ETag"].startswith('"')
    assert h["Cache-Control"] == CACHE_CONTROL
    with pytest.raises(RangeNotSatisfiable) as e:
        FileTiles(p).read(100, 200)
    assert e.value.size == 100
    with pytest.raises(TilesNotFound):
        FileTiles(tmp_path / "missing").read(0, 1)


class FakeS3:
    def __init__(self, data: bytes | None):
        self.data = data

    def get_object(self, Bucket, Key, Range):
        from botocore.exceptions import ClientError

        if self.data is None:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        start, end = map(int, Range.removeprefix("bytes=").split("-"))
        if start >= len(self.data):
            raise ClientError({"Error": {"Code": "InvalidRange"}}, "GetObject")
        end = min(end, len(self.data) - 1)

        class Body:
            def read(_):
                return self.data[start : end + 1]

        return {
            "Body": Body(),
            "ContentRange": f"bytes {start}-{end}/{len(self.data)}",
            "ETag": '"abc"',
        }

    def head_object(self, Bucket, Key):
        return {"ContentLength": len(self.data)}


class DeniedS3(FakeS3):
    def get_object(self, **kw):
        from botocore.exceptions import ClientError

        raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")


def test_s3_tiles():
    c = S3Tiles(FakeS3(b"0123456789"), "b", "tiles/features.pmtiles").read(2, 100)
    assert (c.data, c.start, c.end, c.size, c.etag) == (b"23456789", 2, 9, 10, '"abc"')
    with pytest.raises(RangeNotSatisfiable) as e:
        S3Tiles(FakeS3(b"0123"), "b", "k").read(10, 20)
    assert e.value.size == 4
    with pytest.raises(TilesNotFound):
        S3Tiles(FakeS3(None), "b", "k").read(0, 1)
    with pytest.raises(TilesNotFound):  # no ListBucket: a missing key is a 403
        S3Tiles(DeniedS3(b""), "b", "k").read(0, 1)


# ----------------------------------------------------------------- the CDN


def test_cache_control_is_short_in_browsers_long_at_the_edge():
    # Shared caches (CloudFront) may keep the archive; browsers revalidate soon,
    # so a rebuild reaches an open map within minutes.
    parts = dict(p.strip().partition("=")[::2] for p in CACHE_CONTROL.split(","))
    assert "public" in parts and "private" not in parts
    assert int(parts["max-age"]) <= 600 and int(parts["s-maxage"]) >= 3600


class FakeCloudFront:
    def __init__(self, error=None):
        self.calls, self.error = [], error

    def create_invalidation(self, DistributionId, InvalidationBatch):
        if self.error:
            raise self.error
        self.calls.append((DistributionId, InvalidationBatch))
        return {"Invalidation": {"Id": f"I{len(self.calls)}", "Status": "InProgress"}}


class FakeSession:
    def __init__(self, cloudfront):
        self.cloudfront = cloudfront

    def client(self, name):
        assert name == "cloudfront"
        return self.cloudfront


def test_invalidate_cdn_drops_the_one_uploaded_path():
    cf = FakeCloudFront()
    assert build_tiles.invalidate_cdn(cf, "E123", "tiles/features.pmtiles") == "I1"
    assert build_tiles.invalidate_cdn(cf, "E123", "tiles/features.pmtiles") == "I2"
    (dist, batch), (_, batch2) = cf.calls
    assert dist == "E123"
    assert batch["Paths"] == {"Quantity": 1, "Items": ["/tiles/features.pmtiles"]}
    # Each call is a new invalidation, not a replay of the last one.
    assert batch["CallerReference"] != batch2["CallerReference"]


def test_refresh_cdn(monkeypatch, caplog):
    from botocore.exceptions import ClientError

    monkeypatch.delenv("TILES_DISTRIBUTION_ID", raising=False)
    cf = FakeCloudFront()
    assert build_tiles.refresh_cdn(
        FakeSession(cf), "tiles/features.pmtiles"
    )  # nothing to do
    assert not cf.calls and "TILES_DISTRIBUTION_ID isn't set" in caplog.text

    monkeypatch.setenv("TILES_DISTRIBUTION_ID", "E123")
    assert build_tiles.refresh_cdn(FakeSession(cf), "tiles/features.pmtiles")
    assert len(cf.calls) == 1

    denied = FakeCloudFront(
        ClientError({"Error": {"Code": "AccessDenied"}}, "CreateInvalidation")
    )
    assert not build_tiles.refresh_cdn(FakeSession(denied), "tiles/features.pmtiles")
    assert (
        "create-invalidation --distribution-id E123 --paths /tiles/features.pmtiles"
        in caplog.text
    )


# ------------------------------------------------------- scales and zooms


@pytest.mark.parametrize(
    "scale, title, want",
    [
        ("1:24,000", None, 24000),
        ("24000", None, 24000),
        ("1 : 100,000", None, 100000),
        (None, "Surface geology, 1:100,000--GIS data", 100000),
        ("", "Geologic map of somewhere", None),
        ("1:50", None, None),  # not a map scale
    ],
)
def test_scale_denominator(scale, title, want):
    assert build_tiles.scale_denominator(scale, title) == want


def test_minzoom_for_scale():
    z = build_tiles.minzoom_for_scale
    assert z(24000) == 10 and z(100000) == 8 and z(1_000_000) == 5
    assert z(5_000_000) == 2 and z(None) == z(build_tiles.DEFAULT_SCALE)
    assert z(1000) == build_tiles.MAX_ZOOM  # capped
    assert z(24000, max_zoom=9) == 9


def test_zoom_filter():
    f = build_tiles.zoom_filter(2)
    assert f["geology"] == [
        "any",
        ["all", ["==", "minzoom", 0], [">=", "$zoom", 0]],
        ["all", ["==", "minzoom", 1], [">=", "$zoom", 1]],
        ["all", ["==", "minzoom", 2], [">=", "$zoom", 2]],
    ]
    assert f["datasets"][1] == ["all", ["==", "minzoom", 0], ["<", "$zoom", 0]]


# ------------------------------------------------------------ unit styles


def test_code_styles_follow_unit_search_rules():
    S = build_tiles.UnitStyle
    styles = {
        "Qal": S("01.01.01.03", 0, 0.01),
        "Tb": S("03.01", 20, 30),
        "TB": S("05", 400, 500),
    }
    got = build_tiles.code_styles(["Qal?", "QAL", "Qal/Tb", "tb", "TB", "Zz"], styles)
    assert got == {
        "Qal?": styles["Qal"],
        "QAL": styles["Qal"],
        "Qal/Tb": styles["Qal"],
        "TB": styles["TB"],
    }  # 'tb' folds to two units; 'Zz' to none


def test_a_grouped_unit_takes_its_texts_canonical_values():
    """#221's view resolves a grouped unit's lithology and age for its text;
    a value it doesn't have keeps the unit's own."""
    st = build_tiles.UnitStyle("01.01", 1.0, 2.0, group=3)
    build_tiles.apply_canonical(
        st,
        {"geomaterial_std_hkey": "01.01.01.06", "age_min_ma": None, "age_max_ma": None},
    )
    assert (st.geomaterial_key, st.age_min_ma, st.age_max_ma) == (
        "01.01.01.06",
        1.0,
        2.0,
    )
    build_tiles.apply_canonical(
        st, {"geomaterial_std_hkey": None, "age_min_ma": 0.0, "age_max_ma": 0.13}
    )
    assert (st.geomaterial_key, st.age_min_ma, st.age_max_ma) == (
        "01.01.01.06",
        0.0,
        0.13,
    )


# -------------------------------------------------------- one dataset


def _square(x, y, size=1.0):
    return shapely_wkt.loads(
        f"POLYGON(({x} {y},{x + size} {y},{x + size} {y + size},{x} {y + size},{x} {y}))"
    )


@pytest.fixture
def dataset_parquet(tmp_path):
    pytest.importorskip("duckdb")
    rows = [
        ({"MAPUNIT": " Qal "}, _square(0, 0)),
        ({"MapUnit": "Tb"}, _square(1, 0)),  # another layer spells it differently
        ({"MAPUNIT": 12.0}, _square(0, 1)),
        ({"MAPUNIT": None}, _square(1, 1)),
        (
            {"MAPUNIT": "Qal"},
            shapely_wkt.loads("LINESTRING(0 0, 1 1)"),
        ),  # not a polygon
    ]
    gdf = gpd.GeoDataFrame(
        {
            "source_layer": "x",
            "attrs": [json.dumps(a) for a, _ in rows],
            "geom": [g for _, g in rows],
        },
        geometry="geom",
        crs="EPSG:4326",
    )
    path = tmp_path / "part.parquet"
    feature_parquet.write_feature_parquet(gdf, path)
    return path


def _dataset(minzoom=10):
    return build_tiles.Dataset(
        id="d1",
        s3_key="k",
        unit_column="MapUnit",
        title="T",
        map_scale="1:24,000",
        classification="bedrock",
        bbox=(0, 0, 2, 2),
        feature_count=5,
        minzoom=minzoom,
    )


def test_build_dataset(dataset_parquet, tmp_path):
    S = build_tiles.UnitStyle
    styles = {"Qal": S("01.01.01.03", 0.0, 0.0117, group=7), "12": S(None, 66.0, 145.0)}
    out = tmp_path / "d1.geojsonl"
    res = build_tiles.build_dataset(_dataset(), dataset_parquet, styles, out, "1GB")
    assert res.error is None and res.features == 4
    assert (res.codes, res.styled_codes) == (3, 2)
    props = sorted(
        (json.loads(line)["properties"] for line in out.read_text().splitlines()),
        key=lambda p: (p["unit_code"] is None, p["unit_code"] or ""),
    )
    assert props[0] == {
        "dataset_id": "d1",
        "unit_code": "12",
        "classification": "bedrock",
        "geomaterial_key": None,
        "age_min_ma": 66.0,
        "age_max_ma": 145.0,
        "unit_group": None,
        "minzoom": 10,
        "unit_kind": "bedrock",
    }  # no GeoMaterial: the map's classification
    assert [p["unit_code"] for p in props] == ["12", "Qal", "Tb", None]
    assert props[1]["geomaterial_key"] == "01.01.01.03"
    assert props[1]["unit_group"] == 7  # Qal's unit group (#222)
    o = res.outline
    assert o["properties"]["minzoom"] == 10 and "tippecanoe" not in o
    assert o["geometry"]["type"] == "Polygon"


# The unit schema (docs/tile_schema.md): fields on each polygon, the units file.
QAL_TEXT = {
    "id": "u1",
    "unit_code_norm": "Qal",
    "described": True,
    "name": "Alluvium",
    "full_name": None,
    "age_text": "Holocene",
    "geomaterial": None,
    "geomaterial_std": None,
    "description": "Loose sand and gravel: 2-10 ft thick",
    "description_source": "gems_dmu",
}
# Tb has no description on this map; a neighbouring map lends one (#224).
TB_UNDESCRIBED = {
    "id": "u2",
    "unit_code_norm": "Tb",
    "described": False,
    "name": None,
    "full_name": None,
    "age_text": None,
    "geomaterial": None,
    "geomaterial_std": None,
    "description": None,
    "description_source": "attribute",
}
TB_LENDER = {
    "dataset_id": "d1",
    "unit_code_norm": "Tb",
    "unit_code_raw": "Tb",
    "evidence": "group",
    "unit_id": "u9",
    "lender_unit_code_norm": "Tb",
    "name": "Basalt flows",
    "full_name": None,
    "age_text": "Tertiary",
    "age_min_ma": None,
    "age_max_ma": None,
    "geomaterial": None,
    "geomaterial_std": None,
    "geomaterial_std_hkey": None,
    "description": "Dense black basalt flows",
    "description_source": "gems_dmu",
    "lender_dataset_id": "d2",
    "title": "Next sheet",
    "authors": None,
    "publisher": None,
    "series": None,
    "publication_date": None,
    "map_scale": None,
    "classification": "bedrock",
    "source_url": None,
}


def _texts(redistributable):
    return build_tiles.UnitTexts(
        units={"Qal": QAL_TEXT, "Tb": TB_UNDESCRIBED},
        borrowed={"Tb": TB_LENDER},
        redistributable=redistributable,
    )


def _styles():
    S = build_tiles.UnitStyle
    return {
        "Qal": S(
            "01.01.01.03",
            0.0,
            0.0117,
            group=7,
            age_max_name="Holocene",
            age_min_name="Holocene",
        ),
        "Tb": S("03.01.02", 20.0, 30.0),
    }


def _props(out):
    return {
        p["unit_code"]: p
        for p in (
            json.loads(line)["properties"] for line in out.read_text().splitlines()
        )
    }


def test_build_dataset_writes_the_unit_schema(dataset_parquet, tmp_path):
    out = tmp_path / "d1.geojsonl"
    res = build_tiles.build_dataset(
        _dataset(),
        dataset_parquet,
        _styles(),
        out,
        "1GB",
        _texts(True),
        groups={7: ["d1", "d9"]},
    )
    assert res.error is None and res.features == 4
    p = _props(out)
    assert {k: v for k, v in p["Qal"].items() if k in tile_schema.POLYGON_FIELDS} == {
        "age": "Holocene",
        "unit_kind": "surficial",
        "genesis": "Alluvium",
        "material": "Sand",
        "density": "Loose",
        "thickness_min_ft": 2.0,
        "thickness_max_ft": 10.0,
        "fields_source": "rules-v2",
    }
    assert p["Qal"]["unit_group"] == 7 and p["Qal"]["geomaterial_key"] == "01.01.01.03"
    # Tb is described by its neighbour, as /features/at does.
    assert (
        p["Tb"]["unit_kind"] == "bedrock" and "density" not in p["Tb"]
    )  # basalt: no sand
    # The popup's text is in the units file, not on the polygons.
    assert not any(
        k in q
        for q in p.values()
        for k in ("unit_name", "unit_description", "citation", "description")
    )
    assert "fields_source" not in p[None]  # no unit at all
    u = res.units
    assert set(u) == {"Qal", "Tb"}
    assert u["Qal"]["description"] == "Loose sand and gravel - 2-10 ft thick"
    assert u["Qal"]["group"] == {"id": 7, "datasets": ["d1", "d9"]}
    assert u["Tb"]["name"] == "Basalt flows" and u["Tb"]["mentions"]["lithology"] == [
        "Basalt"
    ]
    assert u["Tb"]["description_from"]["dataset_id"] == "d2"


def test_text_stays_out_for_maps_we_may_not_redistribute(dataset_parquet, tmp_path):
    """The tiles and their files are public: only datasets exports may
    include (#182) carry description text. Values read from it go everywhere."""
    out = tmp_path / "d1.geojsonl"
    res = build_tiles.build_dataset(
        _dataset(), dataset_parquet, _styles(), out, "1GB", _texts(False)
    )
    assert _props(out)["Qal"]["genesis"] == "Alluvium"
    assert (
        "description" not in res.units["Qal"] and "description" not in res.units["Tb"]
    )
    assert res.units["Qal"]["thickness"] == [{"min_ft": 2.0, "max_ft": 10.0}]


def test_code_fields_prefer_a_described_unit():
    """A composite label whose first unit has no description is labelled by
    the described one, as /features/at does."""
    texts = build_tiles.UnitTexts(
        units={
            "Qal": {**TB_UNDESCRIBED, "unit_code_norm": "Qal", "name": "Undescribed"},
            "Tb": {**QAL_TEXT, "unit_code_norm": "Tb", "name": "Described"},
        }
    )
    _, entries = build_tiles.code_fields(["Qal/Tb"], texts)
    assert entries["Qal/Tb"]["name"] == "Described"
    assert build_tiles.code_fields(["Qal/Tb"], None) == ({}, {})


def test_the_static_files(tmp_path):
    d = _dataset()
    d.authors, d.publication_date, d.publisher, d.series = (
        "Doe, J.",
        "2001",
        "USGS",
        "MF-1",
    )
    d.title, d.scale = "Geologic map of the Kearney quadrangle, Nebraska", 24000
    files = build_tiles.files_dir(tmp_path / "features.pmtiles")
    assert files == tmp_path / "features.files"
    build_tiles.write_units(files, "d1", {"Qal": {"name": "Alluvium"}})
    build_tiles.write_datasets(files, [d], {"d1": _texts(True)}, "2026-11-30T00:00:00Z")
    units = json.loads((files / "units" / "d1.json").read_text())
    assert units == {"dataset_id": "d1", "units": {"Qal": {"name": "Alluvium"}}}
    ds = json.loads((files / "datasets.json").read_text())
    assert ds["built_at"] == "2026-11-30T00:00:00Z" and ds["schema_version"] == 2
    assert ds["datasets"]["d1"]["quadname"] == "Kearney, Nebraska"
    assert ds["datasets"]["d1"]["text_public"] is True
    assert json.loads((files / "vocab.json").read_text())["schema_version"] == 2
    build_tiles.write_datasets(files, [d], {}, "t")  # no units at all
    assert (
        json.loads((files / "datasets.json").read_text())["datasets"]["d1"][
            "text_public"
        ]
        is False
    )

    class S3:
        def __init__(self):
            self.put = {}

        def put_object(
            self, Bucket, Key, Body, ContentType, ContentEncoding, CacheControl
        ):
            self.put[Key] = (gzip.decompress(Body), ContentType, ContentEncoding)

    s3 = S3()
    keys = build_tiles.upload_files(
        s3, "b", files, "tiles/20261130-000000/features.pmtiles", 2
    )
    assert (
        sorted(keys)
        == sorted(s3.put)
        == [
            "tiles/20261130-000000/datasets.json",
            "tiles/20261130-000000/units/d1.json",
            "tiles/20261130-000000/vocab.json",
        ]
    )
    body, ctype, enc = s3.put["tiles/20261130-000000/units/d1.json"]
    assert json.loads(body) == units and (ctype, enc) == ("application/json", "gzip")


def test_group_members():
    S = build_tiles.UnitStyle
    styles = {
        "a": {"Qal": S(None, None, None, group=7)},
        "b": {"Qa": S(None, None, None, group=7), "Tb": S(None, None, None)},
    }
    assert build_tiles.group_members(styles) == {7: ["a", "b"]}


def test_no_outline_for_maps_drawn_from_zoom_0(dataset_parquet, tmp_path):
    res = build_tiles.build_dataset(
        _dataset(minzoom=0), dataset_parquet, {}, tmp_path / "d.geojsonl", "1GB"
    )
    assert res.features == 4 and res.outline is None


def test_build_dataset_writes_2d_coordinates(tmp_path):
    """Some sources carry Z (all zeros), which tippecanoe drops with a warning."""
    pytest.importorskip("duckdb")
    z = shapely_wkt.loads("POLYGON Z((0 0 0, 1 0 0, 1 1 0, 0 0 0))")
    gdf = gpd.GeoDataFrame(
        {"source_layer": "x", "attrs": [json.dumps({"MapUnit": "Qal"})], "geom": [z]},
        geometry="geom",
        crs="EPSG:4326",
    )
    path = tmp_path / "part.parquet"
    feature_parquet.write_feature_parquet(gdf, path)
    out = tmp_path / "d.geojsonl"
    res = build_tiles.build_dataset(_dataset(), path, {}, out, "1GB")
    assert res.error is None and res.features == 1
    ring = json.loads(out.read_text())["geometry"]["coordinates"][0]
    assert all(len(pt) == 2 for pt in ring)


@pytest.mark.skipif(not shutil.which("tippecanoe"), reason="tippecanoe not installed")
def test_tiles_keep_every_polygon(tmp_path):
    """tippecanoe 2.49 keeps one polygon per tile when features carry a
    `tippecanoe` member; the zoom filter must keep them all, from minzoom."""
    geology, outlines = tmp_path / "g.geojsonl", tmp_path / "d.geojsonl"
    with open(geology, "w") as f:
        for i in range(5):
            x = -73.1 + i * 0.001
            f.write(
                json.dumps(
                    {
                        "type": "Feature",
                        "properties": {"i": i, "minzoom": 10},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [x, 42.05],
                                    [x + 0.0008, 42.05],
                                    [x + 0.0008, 42.051],
                                    [x, 42.051],
                                    [x, 42.05],
                                ]
                            ],
                        },
                    }
                )
                + "\n"
            )
    outlines.write_text(
        json.dumps(
            {
                "type": "Feature",
                "properties": {"minzoom": 10},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [-73.2, 42],
                            [-73, 42],
                            [-73, 42.1],
                            [-73.2, 42.1],
                            [-73.2, 42],
                        ]
                    ],
                },
            }
        )
        + "\n"
    )
    out = tmp_path / "t.pmtiles"
    subprocess.run(
        build_tiles.tippecanoe_command(geology, outlines, out, tmp_path, 12, "{}"),
        check=True,
    )

    def layers(z, x, y):
        r = subprocess.run(
            ["tippecanoe-decode", str(out), str(z), str(x), str(y)],
            capture_output=True,
            text=True,
            check=True,
        )
        return {
            fc["properties"]["layer"]: len(fc["features"])
            for fc in json.loads(r.stdout)["features"]
        }

    assert layers(12, 1216, 1519) == {"geology": 5}
    assert layers(10, 304, 379) == {"geology": 5}
    assert layers(9, 152, 189) == {"datasets": 1}
