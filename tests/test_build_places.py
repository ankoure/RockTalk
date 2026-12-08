"""places.json: the names "Go to a place" matches (build_places.py)."""

import json

from publish import build_places as P
from publish import build_tiles

PLACES = (
    "USPS\tGEOID\tANSICODE\tNAME\tLSAD\tFUNCSTAT\tALAND\tAWATER\tALAND_SQMI\t"
    "AWATER_SQMI\tINTPTLAT\tINTPTLONG                    \n"
    "VT\t5046000\t0\tMontpelier city\t25\tA\t26000000\t0\t10\t0\t44.266012\t-72.571943   \n"
    "VT\t5000001\t0\tAshland CDP\t57\tS\t1000000\t0\t1\t0\t44.1\t-72.1\n"
    "VT\t5000002\t0\tAshland town\t43\tA\t90000000\t0\t1\t0\t44.2\t-72.2\n"
    "ZZ\t0\t0\tNowhere city\t25\tA\t1\t0\t0\t0\t1\t1\n"
)
COUNTIES = (
    "USPS\tGEOID\tANSICODE\tNAME\tALAND\tAWATER\tALAND_SQMI\tAWATER_SQMI\tINTPTLAT\tINTPTLONG\n"
    "VT\t50001\t0\tAddison County\t1985000000\t0\t0\t0\t44.031\t-73.141\n"
)
CELLS = [
    ("Montpelier", "Vermont", (-72.625, 44.25, -72.5, 44.375)),
    ("Barre West", "Vermont", (-72.625, 44.125, -72.5, 44.25)),
    ("Attu", "Alaska", (172.5, 52.75, 173.0, 53.0)),  # past 180°
    (None, "Vermont", (-73.0, 44.0, -72.875, 44.125)),
    ("Elsewhere", "Republic of Palau", (134.0, 7.0, 134.125, 7.125)),
]


def test_place_name():
    assert P.place_name("Abbeville city") == "Abbeville"
    assert P.place_name("Abanda CDP") == "Abanda"
    assert (
        P.place_name("Nashville-Davidson metropolitan government (balance)")
        == "Nashville-Davidson"
    )
    assert P.place_name("Butte-Silver Bow (balance)") == "Butte-Silver Bow"
    assert (
        P.place_name("San Buenaventura (Ventura) city") == "San Buenaventura (Ventura)"
    )
    assert P.place_name("Salt Lake City city") == "Salt Lake City"
    assert P.place_name("town") == "town"


def test_zoom_for():
    assert P.zoom_for(2e6, 9, 13) == 13  # a village
    assert P.zoom_for(26e6, 9, 13) == 11
    assert P.zoom_for(778e6, 9, 13) == 9  # a large city
    assert P.zoom_for(0, 6, 11) == 11


def test_build():
    d = P.build(PLACES, COUNTIES, CELLS, "t")
    vt, ak = d["state_codes"].index("VT"), d["state_codes"].index("AK")
    # One town per name in a state, the larger; an unknown state's is left out.
    assert d["towns"] == [
        ["Ashland", vt, 44.2, -72.2, 10],
        ["Montpelier", vt, 44.266, -72.572, 11],
    ]
    assert d["counties"] == [["Addison County", vt, 44.031, -73.141, 8]]
    assert d["quads"] == [
        ["Attu", ak, 52.875, 172.75],
        ["Barre West", vt, 44.188, -72.562],
        ["Montpelier", vt, 44.312, -72.562],
    ]
    # A state's extent is its cells'; cells past 180° don't stretch it round the world.
    assert d["states"] == [["Vermont", vt, -72.625, 44.125, -72.5, 44.375]]
    assert d["schema_version"] == 1 and d["sources"]
    json.dumps(d)


def test_places_is_a_static_file():
    from api.releases import STATIC_FILES

    assert "places.json" in STATIC_FILES
    assert build_tiles  # --places copies it beside the tiles
