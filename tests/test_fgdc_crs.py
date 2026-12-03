"""Tests for reading a CRS out of FGDC metadata, and the ingester's use of it (#33)."""

from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import box

from rocktalk.fgdc_crs import crs_from_fgdc
from ingest import ingest_features as ing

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
        (
            _xml(
                "<gridsysn>UTM</gridsysn><utmzone>11</utmzone><horizdn>North American Datum of 1983</horizdn>"
            ),
            26911,
        ),
        (
            _xml(
                "<utmzone>10</utmzone><horizdn>World Geodetic System of 1984</horizdn>"
            ),
            32610,
        ),
        (
            _xml(
                OREGON_LAMBERT.format(
                    units="international feet", datum="North American Datum of 1983"
                )
            ),
            2992,
        ),
        (
            _xml(
                OREGON_LAMBERT.format(
                    units="meters", datum="North American Datum of 1983"
                )
            ),
            2991,
        ),
        (
            _xml(OREGON_LAMBERT.format(units="international feet", datum="NAD83 HARN")),
            2994,
        ),
        (
            _xml(
                "<geograph><latres>0.0001</latres></geograph><horizdn>North American Datum of 1927</horizdn>"
            ),
            4267,
        ),
        # Recognised projection family, but not Oregon's parameters.
        (
            _xml(
                OREGON_LAMBERT.replace("45.5", "47.0").format(
                    units="meters", datum="NAD83"
                )
            ),
            None,
        ),
        # UTM zone without a datum: refuse to guess.
        (_xml("<utmzone>10</utmzone>"), None),
        ("", None),
    ],
)
def test_crs_from_fgdc(text, epsg):
    assert crs_from_fgdc(text) == epsg


def _write_layer(path, xy, crs=None):
    x, y = xy
    gpd.GeoDataFrame(
        {"UNIT": ["Qal"]}, geometry=[box(x, y, x + 10, y + 10)], crs=crs
    ).to_file(path)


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


# ---------------------------------------------------------------------------
# Custom projections from FGDC parameters (#14)
# ---------------------------------------------------------------------------

from pyproj import CRS, Transformer

from rocktalk.fgdc_crs import crs_from_fgdc_params, fgdc_crs, find_metadata_crs

# I-1420 (Quaternary Geologic Atlas) sheets: indented text with old Mac
# CR-only line endings (chicago.txt, NK-16).
I1420_ALBERS = "\r".join(
    [
        "Spatial_Reference_Information:",
        "  Horizontal_Coordinate_System_Definition:",
        "    Planar:",
        "      Map_Projection:",
        "        Map_Projection_Name: Albers Conical Equal Area",
        "        Albers_Conical_Equal_Area:",
        "          Standard_Parallel: 29.5",
        "          Standard_Parallel: 45.5",
        "          Longitude_of_Central_Meridian: -96",
        "          Latitude_of_Projection_Origin: 23",
        "          False_Easting: 0.00000",
        "          False_Northing: 0.00000",
        "      Planar_Coordinate_Information:",
        "        Planar_Distance_Units: Meters",
        "    Geodetic_Model:",
        "      Horizontal_Datum_Name: North American Datum of 1983",
        "      Ellipsoid_Name: GRS1980",
    ]
)

# SIM 2843 (sim2843.met): Transverse Mercator, not a UTM zone.
SIM2843_TM = """
  Horizontal_Coordinate_System_Definition:
    Planar:
      Map_Projection:
        Map_Projection_Name: Transverse Mercator
        Transverse_Mercator:
          Scale_Factor_at_Central_Meridian: 0.99960000
          Longitude_of_Central_Meridian: -108.0
          Latitude_of_Projection_Origin: 0.0
          False_Easting:  0.00000
          False_Northing:  0.00000
      Planar_Coordinate_Information:
        Planar_Distance_Units: Meters
    Geodetic_Model:
      Horizontal_Datum_Name: North American Datum of 1927
"""

# Kitsap County (kitsap_metadata.txt): Washington North in survey feet;
# the false easting is in feet too.
KITSAP_LCC = """
  Horizontal_Coordinate_System_Definition:
    Planar:
      Map_Projection:
        Map_Projection_Name: Lambert Conformal Conic
        Lambert_Conformal_Conic:
          Standard_Parallel: 47.500000
          Standard_Parallel: 48.733333
          Longitude_of_Central_Meridian: -120.833333
          Latitude_of_Projection_Origin: 47.000000
          False_Easting: 1640416.666667
          False_Northing: 0.000000
      Planar_Coordinate_Information:
        Planar_Distance_Units: survey feet
    Geodetic_Model:
      Horizontal_Datum_Name: North American Datum of 1983
"""


def _to_lonlat(crs, x, y):
    """Geographic coordinates on the CRS's own datum (no datum shift)."""
    return Transformer.from_crs(crs, crs.geodetic_crs, always_xy=True).transform(x, y)


def test_albers_with_cr_line_endings_is_conus_albers():
    crs = crs_from_fgdc_params(I1420_ALBERS)
    assert crs is not None
    # Same as NAD83 / Conus Albers.
    assert crs.equals(CRS.from_epsg(5070), ignore_axis_order=True) or _to_lonlat(
        crs, 0, 0
    ) == pytest.approx(_to_lonlat(CRS.from_epsg(5070), 0, 0))
    assert crs_from_fgdc(I1420_ALBERS) is None  # no EPSG code names it directly
    assert fgdc_crs(I1420_ALBERS) is not None


def test_transverse_mercator_off_the_utm_grid():
    crs = crs_from_fgdc_params(SIM2843_TM)
    lon, lat = _to_lonlat(crs, 0, 5_300_000)
    assert lon == pytest.approx(-108.0)
    assert 47 < lat < 48


def test_state_plane_feet_false_easting_is_converted():
    crs = crs_from_fgdc_params(KITSAP_LCC)
    # The same point in EPSG:2285 (NAD83 / Washington North (ftUS)).
    x, y = 1_200_000, 230_000
    assert _to_lonlat(crs, x, y) == pytest.approx(
        _to_lonlat(CRS.from_epsg(2285), x, y), abs=1e-6
    )


@pytest.mark.parametrize(
    "text",
    [
        SIM2843_TM.replace(
            "Horizontal_Datum_Name: North American Datum of 1927", ""
        ),  # no datum
        SIM2843_TM.replace(
            "Scale_Factor_at_Central_Meridian: 0.99960000", ""
        ),  # missing k_0
        I1420_ALBERS.replace(
            "Standard_Parallel: 45.5", "Standard_Parallel: 45.5\r Standard_Parallel: 40"
        ),
        I1420_ALBERS.replace("Meters", "decimal degrees"),  # unknown units
        "Map_Projection_Name: Space Oblique Mercator\nHorizontal_Datum_Name: NAD83",
    ],
)
def test_params_refuse_to_guess(text):
    assert crs_from_fgdc_params(text) is None


def test_datum_from_ellipsoid():
    text = SIM2843_TM.replace(
        "Horizontal_Datum_Name: North American Datum of 1927",
        "Ellipsoid_Name: Clarke 1866",
    )
    assert "North American Datum 1927" in crs_from_fgdc_params(text).to_wkt()


def test_find_metadata_crs_needs_agreement(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "geo.met").write_text(SIM2843_TM)
    (tmp_path / "extra").mkdir()
    (tmp_path / "extra" / "same.txt").write_text(SIM2843_TM)
    crs, where = find_metadata_crs(tmp_path / "a", (tmp_path / "extra",))
    assert crs is not None and where == "geo.met"
    # Two files in the archive that disagree, neither named after the layer.
    (tmp_path / "a" / "other.txt").write_text(KITSAP_LCC)
    assert find_metadata_crs(
        tmp_path / "a", (tmp_path / "extra",), layer_name="polys"
    ) == (None, None)


def test_prj_less_shapefile_uses_standalone_metadata_file(tmp_path):
    """I-1420 NM-14 / OFR 00-224 layout: the archive has no metadata; the
    publication lists the FGDC file next to it (passed as --local path)."""
    shp_dir = tmp_path / "shapefiles"
    shp_dir.mkdir()
    # Chicago sheet corner in Conus Albers metres.
    x, y = Transformer.from_crs(4326, 5070, always_xy=True).transform(-88.0, 42.0)
    _write_layer(shp_dir / "geopoly.shp", (x, y))
    meta = tmp_path / "chicago.txt"
    meta.write_text(I1420_ALBERS)

    res = ing.ingest_local([shp_dir, meta])

    assert res.source_crs.startswith("+proj=aea") or res.source_crs == "EPSG:5070"
    minx, miny, _, _ = res.features.total_bounds
    assert minx == pytest.approx(-88.0, abs=1e-3) and miny == pytest.approx(
        42.0, abs=1e-3
    )


def test_prj_less_shapefile_uses_sibling_e00_crs(tmp_path, monkeypatch):
    """SIM 2836: elgeoltp.shp has no .prj, elgeolt.e00 (same coverage) has
    a PRJ section. The .e00 reader is stubbed here."""
    import pyogrio

    utm16 = CRS.from_epsg(26716)
    _write_layer(tmp_path / "elgeoltp.shp", (250000, 3900000))
    (tmp_path / "elgeolt.e00").write_text("EXP  0 stub\n")
    real_list, real_info = pyogrio.list_layers, pyogrio.read_info

    def list_layers(path, *a, **k):
        if str(path).endswith(".e00"):
            import numpy as np

            return np.array([["ARC", "LineString"]], dtype=object)
        return real_list(path, *a, **k)

    def read_info(path, *a, **k):
        if str(path).endswith(".e00"):
            return {"crs": utm16.to_wkt()}
        return real_info(path, *a, **k)

    monkeypatch.setattr(pyogrio, "list_layers", list_layers)
    monkeypatch.setattr(pyogrio, "read_info", read_info)
    layer = ing.Layer(
        path=tmp_path / "elgeoltp.shp",
        layer=None,
        name="elgeoltp",
        geom_type="Polygon",
        fields=("UNIT",),
        feature_count=1,
    )
    crs, where = ing.recover_crs(layer, tmp_path)
    assert crs.to_epsg() == 26716 and where == "elgeolt.e00"


def test_projected_metadata_on_degree_coordinates_is_refused(tmp_path):
    """A prj-less shapefile in lon/lat with Albers metadata next to it: the
    metadata describes some other layer, so don't project degrees."""
    shp_dir = tmp_path / "shapefiles"
    shp_dir.mkdir()
    _write_layer(shp_dir / "geopoly.shp", (-88.0, 42.0))
    meta = tmp_path / "chicago.txt"
    meta.write_text(I1420_ALBERS)
    with pytest.raises(ing.MissingCRS, match="look like degrees"):
        ing.ingest_local([shp_dir, meta])


def test_archive_metadata_wins_and_layer_named_file_breaks_ties(tmp_path):
    archive, extra = tmp_path / "archive", tmp_path / "extra"
    archive.mkdir()
    extra.mkdir()
    # Stand-alone files disagree (a geographic base map vs the geology)...
    (extra / "statesp020meta.txt").write_text(KITSAP_LCC)
    (extra / "lakemead_interpmeta.txt").write_text(SIM2843_TM)
    crs, where = find_metadata_crs(archive, (extra,), layer_name="lakemead_interp")
    assert where == "lakemead_interpmeta.txt" and "tmerc" in crs.to_proj4()
    assert find_metadata_crs(archive, (extra,), layer_name="geology") == (None, None)
    # ...but metadata inside the archive decides when there is some.
    (archive / "geo.met").write_text(I1420_ALBERS)
    crs, where = find_metadata_crs(archive, (extra,), layer_name="lakemead_interp")
    assert where == "geo.met"


def test_prj_less_shapefile_uses_sibling_prj(tmp_path):
    """I-1420 NK-13 chesAV.zip: geo_lin_arc.prj, but no .prj for geo_net_poly."""
    x, y = Transformer.from_crs(4326, 5070, always_xy=True).transform(-76.0, 38.0)
    _write_layer(tmp_path / "geo_net_poly.shp", (x, y))
    _write_layer(tmp_path / "geo_lin_arc.shp", (x, y), crs="EPSG:5070")
    layer = ing.Layer(
        path=tmp_path / "geo_net_poly.shp",
        layer=None,
        name="geo_net_poly",
        geom_type="Polygon",
        fields=("UNIT",),
        feature_count=1,
    )
    crs, where = ing.recover_crs(layer, tmp_path)
    assert crs.to_epsg() == 5070 and where == "geo_lin_arc.prj"


def test_prj_less_shapefile_uses_sibling_archive_metadata(tmp_path):
    """The publication's other archive holds the metadata (chesGIS.zip's
    ches.met next to chesAV.zip's shapefiles)."""
    av, gis = tmp_path / "ref_0", tmp_path / "ref_1"
    av.mkdir()
    gis.mkdir()
    x, y = Transformer.from_crs(4326, 5070, always_xy=True).transform(-76.0, 38.0)
    _write_layer(av / "geo_net_poly.shp", (x, y))
    (gis / "ches.met").write_text(I1420_ALBERS)
    layer = ing.Layer(
        path=av / "geo_net_poly.shp",
        layer=None,
        name="geo_net_poly",
        geom_type="Polygon",
        fields=("UNIT",),
        feature_count=1,
    )
    assert ing.recover_crs(layer, av) == (None, None)
    crs, where = ing.recover_crs(layer, av, sibling_roots=(gis,))
    assert where == "FGDC metadata ches.met" and "aea" in crs.to_proj4()
