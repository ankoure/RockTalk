"""Tests for reading a CRS out of FGDC metadata, and the ingester's use of it (#33)."""

from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import box

from rocktalk.fgdc_crs import crs_from_fgdc
import ingest_features as ing

FIXTURES = Path(__file__).parent / "fixtures" / "dogami"


def test_gms112_metadata_is_utm10_nad27():
    text = (FIXTURES / "GMS-112_Metadata.txt").read_text(encoding="latin-1")
    assert crs_from_fgdc(text) == 26710


def _xml(body):
    return f"<metadata><spref><horizsys>{body}</horizsys></spref></metadata>"


OREGON_LAMBERT = """
<planar><mapproj><mapprojn>Lambert Conformal Conic</mapprojn><lambertc>
<stdparll>43.0</stdparll><stdparll>45.5</stdparll>
<longcm>-120.5</longcm><latprjo>41.75</latprjo></lambertc></mapproj>
<planci><plandu>{units}</plandu></planci></planar>
<geodetic><horizdn>{datum}</horizdn></geodetic>
"""


@pytest.mark.parametrize(
    "text, epsg",
    [
        (_xml("<gridsysn>UTM</gridsysn><utmzone>11</utmzone><horizdn>North American Datum of 1983</horizdn>"), 26911),
        (_xml("<utmzone>10</utmzone><horizdn>World Geodetic System of 1984</horizdn>"), 32610),
        (_xml(OREGON_LAMBERT.format(units="international feet", datum="North American Datum of 1983")), 2992),
        (_xml(OREGON_LAMBERT.format(units="meters", datum="North American Datum of 1983")), 2991),
        (_xml(OREGON_LAMBERT.format(units="international feet", datum="NAD83 HARN")), 2994),
        (_xml("<geograph><latres>0.0001</latres></geograph><horizdn>North American Datum of 1927</horizdn>"), 4267),
        # Recognised projection family, but not Oregon's parameters.
        (_xml(OREGON_LAMBERT.replace("45.5", "47.0").format(units="meters", datum="NAD83")), None),
        # UTM zone without a datum: refuse to guess.
        (_xml("<utmzone>10</utmzone>"), None),
        ("", None),
    ],
)
def test_crs_from_fgdc(text, epsg):
    assert crs_from_fgdc(text) == epsg


def _write_layer(path, xy, crs=None):
    x, y = xy
    gpd.GeoDataFrame({"UNIT": ["Qal"]}, geometry=[box(x, y, x + 10, y + 10)], crs=crs).to_file(path)


def test_prj_less_shapefiles_use_metadata_crs(tmp_path):
    """GMS-112 layout: Map/Shp/{map_faults,map_polygons}.shp without .prj,
    Metadata/Metadata.txt (indented-text FGDC) alongside."""
    shp = tmp_path / "Map" / "Shp"
    shp.mkdir(parents=True)
    for name in ("map_faults", "map_polygons"):
        _write_layer(shp / f"{name}.shp", (600000, 4670000))
        assert not (shp / f"{name}.prj").exists()
    (tmp_path / "Metadata").mkdir()
    (tmp_path / "Metadata" / "Metadata.txt").write_bytes(
        (FIXTURES / "GMS-112_Metadata.txt").read_bytes()
    )

    res = ing.ingest_local([tmp_path])

    assert res.selection.polygon.name == "map_polygons"
    assert res.source_crs == "EPSG:26710"
    minx, miny, _, _ = res.features.total_bounds
    assert -122 < minx < -121 and 42 < miny < 43


def test_prj_less_projected_shapefile_without_metadata_fails(tmp_path):
    _write_layer(tmp_path / "map_polygons.shp", (600000, 4670000))
    with pytest.raises(ing.MissingCRS):
        ing.ingest_local([tmp_path])
