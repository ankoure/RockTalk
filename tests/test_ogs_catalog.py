"""OGS OGQ catalog: parse the shared page and match NGMDB records (issue #24).

The fixture is a saved copy of https://www.ou.edu/ogs/maps/ogq (2026-11-17).
SEEDS are the 76 NGMDB records (catalog search API, fact pages fetched the
same day) that link the OGS home page or the OGQ catalog page; DIRECT are
the 5 that link one OGQ PDF. Together they are all 81 OGS records.

Row layout: (ngmdb_id, title, series, year, expected key, expected method,
linked url).
"""

from pathlib import Path

import pytest

from rocktalk.parsers.ogs import citation_year, parse_ogq_catalog, quad_name
from rocktalk.resolvers.catalog import SeedRecord
from rocktalk.resolvers.ogs import (
    OgsOgqCatalogResolver,
    OgsOgqFileResolver,
    match_seed,
    select_files,
    series_number,
)

BASE = "https://www.ou.edu/ogs/maps/ogq"
FIXTURE = Path(__file__).parent / "fixtures" / "ogs_ogq.html"

SEEDS = [
    (
        77124,
        "Geologic map of the Oklahoma City SW 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-23",
        2001,
        "OGQ-23",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77125,
        "Geologic map of the Oklahoma City SE 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-24",
        2001,
        "OGQ-24",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77126,
        "Geologic map of the Moore 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-25",
        2001,
        "OGQ-25",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77127,
        "Geologic map of the Franklin 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-26",
        2001,
        "OGQ-26",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77128,
        "Geologic map of the Blanchard 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-27",
        2002,
        "OGQ-27",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77129,
        "Geologic map of the Newcastle 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-28",
        2002,
        "OGQ-28",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77130,
        "Geologic map of the Norman 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-29",
        2002,
        "OGQ-29",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77131,
        "Geologic map of the Denver 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-30",
        2002,
        "OGQ-30",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77132,
        "Geologic map of the Luther 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-31",
        2003,
        "OGQ-31",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77133,
        "Geologic map of the Horseshoe Lake 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-32",
        2003,
        "OGQ-32",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77134,
        "Geologic map of the Harrah 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-33",
        2003,
        "OGQ-33",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77135,
        "Geologic map of the Stella 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-34",
        2003,
        "OGQ-34",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77136,
        "Geologic map of the Little Axe 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-35",
        2003,
        "OGQ-35",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77137,
        "Geologic map of the Guymon 30' X 60' quadrangle, Texas County, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-36",
        2002,
        "OGQ-36",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77138,
        "Geologic map of the Beaver 30' X 60' quadrangle, Beaver, Ellis, Harper, and Texas Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-37",
        2002,
        "OGQ-37",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77139,
        "Geologic map of the Oklahoma City 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-38",
        2003,
        "OGQ-38",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77140,
        "Geologic map of the Buffalo 30' X 60' quadrangle, Ellis, Harper, Woods, and Woodward Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-39",
        2002,
        "OGQ-39",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77141,
        "Geologic map of the Woodward 30' X 60' quadrangle, Ellis, Dewey, Roger Mills, and Woodward Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-40",
        2002,
        "OGQ-40",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77142,
        "Geologic map of the Fairview 30' X 60' quadrangle, Alfalfa, Blaine, Dewey, Garfield, Kingfisher, Major, Woods, and Woodward Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-41",
        2002,
        "OGQ-41",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77143,
        "Geologic map of the Alva 30' X 60' quadrangle, Alfalfa, Grant, Major, Woods, and Woodward Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-42",
        2003,
        "OGQ-42",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77144,
        "Geologic map of the Boise City 30' X 60' quadrangle, Cimarron and Texas Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-43",
        2003,
        "OGQ-43",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77145,
        "Geologic map of the Elk City 30' X 60' quadrangle, Beckham, Custer, Greer, Harmon, Kiowa, Roger Mills, and Washita Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-44",
        2003,
        "OGQ-44",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77146,
        "Geologic map of the Mustang 7.5' quadrangle, Oklahoma, Canadian, and Cleveland Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-45",
        2000,
        "OGQ-45",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77147,
        "Geologic map of the Midwest City 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-46",
        2004,
        "OGQ-46",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77148,
        "Geologic map of the Choctaw 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-47",
        2004,
        "OGQ-47",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77149,
        "Geologic map of the Bethany 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-48",
        2004,
        "OGQ-48",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77150,
        "Geologic map of the Britton 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-49",
        2004,
        "OGQ-49",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77151,
        "Geologic map of the Spencer 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-50",
        2004,
        "OGQ-50",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77152,
        "Geologic map of the Jones 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-51",
        2004,
        "OGQ-51",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77153,
        "Geologic map of the Piedmont 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-52",
        2004,
        "OGQ-52",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77154,
        "Geologic map of the Bethany NE 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-53",
        2004,
        "OGQ-53",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77155,
        "Geologic map of the Edmond 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-54",
        2004,
        "OGQ-54",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77156,
        "Geologic map of the Arcadia 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-55",
        2004,
        "OGQ-55",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77157,
        "Geologic map of the Sageeyah 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-56",
        2005,
        "OGQ-56",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77158,
        "Geologic map of the Claremore 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-57",
        2005,
        "OGQ-57",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77159,
        "Geologic map of the Anadarko 30' X 60' quadrangle, Caddo, Canadian, Custer, Grady, Kiowa and Washita Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-58",
        2004,
        "OGQ-58",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77160,
        "Geologic map of the Oklahoma part of the Altus 30' x 60' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-59",
        2005,
        "OGQ-59",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77161,
        "Geologic map of the Oklahoma part of the Vernon 30' X 60' quadrangle, Jackson and Tillman Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-60",
        2004,
        "OGQ-60",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        77162,
        "Geologic map of the Collinsville 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-61",
        2006,
        "OGQ-62",
        "quad_name_series_conflict",
        "https://www.ou.edu/ogs",
    ),
    (
        77163,
        "Geologic map of the Sperry 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-62",
        2006,
        "OGQ-61",
        "quad_name_series_conflict",
        "https://www.ou.edu/ogs",
    ),
    (
        77164,
        "Geologic map of the Lawton 30' X 60' quadrangle, Caddo, Comanche, Cotton, Grady, Kiowa, Stephens, and Tillman Counties",
        "Oklahoma Geologic Quadrangle OGQ-63",
        2005,
        "OGQ-63",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        81886,
        "Geologic map of the Ponca City 30' X 60' quadrangle, Garfield, Grant, Kay, Noble, Osage, and Pawnee Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-69",
        2007,
        "OGQ-69",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        81887,
        "Geologic map of the Catoosa 7.5' quadrangle, Rogers and Wagoner Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-64",
        2006,
        "OGQ-64",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        81888,
        "Geologic map of the Mingo 7.5' quadrangle, Rogers, Tulsa, and Wagoner Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-70",
        2006,
        "OGQ-70",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        81889,
        "Geologic map of the Oneta 7.5' quadrangle, Wagoner County, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-67",
        2007,
        "OGQ-67",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        81890,
        "Geologic map of the Coweta 7.5' quadrangle, Wagoner County, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-68",
        2007,
        "OGQ-68",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        81891,
        "Geologic map of the Picher 7.5' quadrangle, Ottawa County, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-66",
        2006,
        "OGQ-66",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        81892,
        "Geologic map of the Oklahoma part of the Burkburnett 30' X 60' quadrangle, Comanche, Cotton, Jefferson, Stephens, and Tillman Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-65",
        2006,
        "OGQ-65",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        84959,
        "Geologic map of the Leonard quadrangle, Tulsa and Wagoner Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-72",
        2008,
        "OGQ-72",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        84960,
        "Geologic map of the Broken Arrow quadrangle, Tulsa and Wagoner Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-71",
        2008,
        "OGQ-71",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        84961,
        "Geologic map of the Enid 30' X 60' quadrangle, Garfield, Kingfisher, Logan, Noble, Osage, Pawnee, and Payne Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-73",
        2008,
        "OGQ-73",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        87398,
        "Geologic map of the Sapulpa South 7.5' quadrangle, Creek and Tulsa Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-76",
        2009,
        "OGQ-76",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        87399,
        "Geologic map of the Bixby 7.5' quadrangle, Tulsa County, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-75",
        2009,
        "OGQ-75",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        94289,
        "Geologic map of the Sand Springs 7.5' quadrangle, Osage and Tulsa Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-79",
        2010,
        "OGQ-79",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        94290,
        "Geologic map of the Wekiwa 7.5' quadrangle, Osage, Pawnee, and Tulsa Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-80",
        2010,
        "OGQ-80",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        94291,
        "Geologic map of the Pauls Valley 30' X 60' quadrangle (Preliminary), Carter, Cleveland, Garvin, Grady, McClain, Murray, Pottawatomie, and Stephens Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-81",
        2010,
        "OGQ-81",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        96261,
        "Geologic map of the Sapulpa North 7.5' quadrangle, Creek and Tulsa Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-83",
        2011,
        "OGQ-83",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        96262,
        "Geologic map of the Lake Sahoma 7.5' quadrangle, Creek and Tulsa Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-82",
        2011,
        "OGQ-82",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        97350,
        "Geologic map of the Kellyville 7.5' quadrangle, Creek County, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-84",
        2012,
        "OGQ-84",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        97351,
        "Geologic map of the Jenks 7.5' quadrangle, Tulsa County, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-85",
        2012,
        "OGQ-85",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        97352,
        "Preliminary geologic map of the Ardmore 30' X 60' quadrangle and the Oklahoma part of the Gainesville 30' X 60' quadrangle, Carter, Jefferson, Love, Murray, and Stephens Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-86",
        2012,
        "OGQ-86",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        98552,
        "Geologic map compilation of the Oklahoma City Metro Area, central Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-74",
        2008,
        "OGQ-74",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        98553,
        "Preliminary geologic map of the Watonga 30' x 60' quadrangle, Blaine, Caddo, Canadian, Custer, Dewey, and Kingfisher Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-77A",
        2010,
        "OGQ-77A",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        98554,
        "Preliminary geologic map of the Foss Reservoir 30' x 60' quadrangle, Beckham, Custer, Dewey, Ellis, and Roger Mills Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-78A",
        2010,
        "OGQ-78A",
        "series_number",
        "https://www.ou.edu/ogs",
    ),
    (
        98822,
        "Geologic map of the Tulsa 7.5' quadrangle, Tulsa County, Oklahoma",
        "Oklahoma Geologic Quadrangle OGC-87",
        2013,
        "OGQ-87",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        100926,
        "Geologic map of the Vanoss 7.5' quadrangle, Pontotoc County, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-89",
        2014,
        "OGQ-89",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        100927,
        "Geologic map of the Tishomingo 30' X 60' quadrangle and the Oklahoma part of the Sherman 30' X 60' quadrangle, Atoka, Bryan, Choctaw, Coal, Johnston, Love, Marshall, Murray, and Pontotoc Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-88",
        2013,
        "OGQ-88",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        103751,
        "Geologic map of the Roff North 7.5' quadrangle, Pontotoc County, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-90",
        2015,
        "OGQ-90",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        103752,
        "Geologic map of the Pawhuska 30' X 60' quadrangle, Kay, Noble, Osage, and Pawnee Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-91",
        2015,
        "OGQ-91",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        104529,
        "Geologic Map of the Keystone Lake 30' X 60' Quadrangle, Creek, Noble, Osage, Pawnee, Payne, Osage, Tulsa, and Washington Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-92",
        2016,
        "OGQ-92",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        104530,
        "Geologic map of the Ada 7.5' quadrangle, Pontotoc and Seminole Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-93",
        2016,
        "OGQ-93",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        106089,
        "Geologic map of the Bristow 30' X 60' quadrangle, Creek, Lincoln, Okmulgee, Payne, and Tulsa Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-94",
        2017,
        "OGQ-94",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        107617,
        "Geologic map of the Shawnee 30' X 60' quadrangle, Hughes, Lincoln, Okfuskee, Okmulgee, Pittsburg, Pottawatomie, and Seminole Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-95",
        2018,
        "OGQ-95",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq/",
    ),
    (
        108934,
        "Geologic map of the Miami NW 7.5' quadrangle, Craig and Ottawa Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle OGQ-96",
        2019,
        "OGQ-96",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        117358,
        "Geologic map of the Muskogee 30X60-minute quadrangle, Cherokee, Creek, McIntosh, Muskogee, Okmulgee, Sequoyah, Tulsa, and Wagoner Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle 103",
        2024,
        "OGQ-103",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
    (
        117359,
        "Geologic map of the Woodward 2-degree sheet, Alfalfa, Blaine, Dewey, Ellis, Garfield, Grant, Kingfisher, Major, Roger Mills, Woods, and Woodward Counties, Oklahoma",
        "Oklahoma Geologic Quadrangle 102",
        2024,
        "OGQ-102",
        "series_number",
        "https://www.ou.edu/ogs/maps/ogq",
    ),
]
DIRECT = [
    (
        111606,
        "Oklahoma Geologic Quadrangle OGQ-99",
        "https://ou.edu/content/dam/ogs/documents/ogqs/OGQ-99_Oklahoma_City_North_100K.pdf",
    ),
    (
        111607,
        "Oklahoma Geologic Quadrangle OGQ-100",
        "http://ou.edu/content/dam/ogs/documents/ogqs/OGQ-100_Oklahoma_City_South_100K.pdf",
    ),
    (
        111608,
        "Oklahoma Geologic Quadrangle OGQ-98",
        "http://ou.edu/content/dam/ogs/documents/ogqs/OGQ-98_Dalhart_Perryton_250K.pdf",
    ),
    (
        118993,
        "Oklahoma Geologic Quadrangle 105",
        "https://ou.edu/content/dam/ogs/documents/ogqs/OGQ-105_Hollow_24K.pdf",
    ),
    (
        118994,
        "Oklahoma Geologic Quadrangle 104",
        "https://ou.edu/content/dam/ogs/documents/ogqs/OGQ-104_Welch_NW_24K.pdf",
    ),
]


@pytest.fixture(scope="module")
def entries():
    return parse_ogq_catalog(FIXTURE.read_text(encoding="utf-8"), BASE)


@pytest.fixture(scope="module")
def by_key(entries):
    return {e.key: e for e in entries}


def seed(row):
    ngmdb_id, title, series, year = row[:4]
    return SeedRecord(seed_page_id=str(ngmdb_id), title=title, series=series, year=year)


def test_all_81_ogs_records_are_covered():
    assert len(SEEDS) + len(DIRECT) == 81
    assert len({r[0] for r in SEEDS} | {r[0] for r in DIRECT}) == 81


def test_parses_every_series_number(entries, by_key):
    # OGQ-1 .. OGQ-105, with 77A/78A in place of 77/78.
    assert len(entries) == 105
    assert "OGQ-77A" in by_key and "OGQ-77" not in by_key
    assert all(e.files for e in entries)
    assert all(e.year for e in entries)


def test_entry_files_and_roles(by_key):
    miami = by_key["OGQ-96"]
    assert miami.files == [
        (
            "gis",
            "https://ou.edu/content/dam/ogs/documents/ogqs/OGQ-96_Miami_NW_24K.zip",
        ),
        (
            "color",
            "http://ou.edu/content/dam/ogs/documents/data/OGQ-96_Miami_NW_24K.pdf",
        ),
    ]
    assert miami.year == 2019
    assert [r for r, _ in by_key["OGQ-18"].files] == [
        "gis",
        "color",
        "sheet 2 bw",
        "sheet 1 bw",
    ]


def test_year_after_scale_and_previously_note_is_ignored(by_key):
    # "... Scale 1:100,000. 2003. Previously OF20-2003."
    assert by_key["OGQ-44"].year == 2003
    assert citation_year("by X. 2000. Scale 1:24,000. Previously OF2-2004.") == 2000


def test_select_files_prefers_color_over_bw_scans(by_key):
    assert [r for r, _ in select_files(by_key["OGQ-18"])] == ["gis", "color"]
    # No color PDF: fall back to both BW sheets.
    assert [r for r, _ in select_files(by_key["OGQ-14"])] == [
        "sheet 2 bw",
        "sheet 1 bw",
    ]
    # PDF-only entries.
    assert [r for r, _ in select_files(by_key["OGQ-99"])] == ["color"]


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Geologic map of the Miami NW 7.5' quadrangle, Craig County",
            ("miami nw", "7.5"),
        ),
        ("Geologic map of Hollow 7.5’ quadrangle, Craig County", ("hollow", "7.5")),
        ("Geologic map of the Bristow 30’ X 60’ quadrangle", ("bristow", "30x60")),
        (
            "Geologic map of the Oklahoma City North 30x60-minute quadrangle",
            ("oklahoma city north", "30x60"),
        ),
        (
            "Geologic map of the Oklahoma part of the Altus 30' x 60' quadrangle",
            ("altus", "30x60"),
        ),
        ("Geologic map of the Woodward 2-degree sheet, Alfalfa", ("woodward", "2deg")),
        (
            "Geologic map compilation of the Oklahoma City Metro Area",
            ("oklahoma city", "metro"),
        ),
        ("Geologic map of the Leonard quadrangle, Tulsa County", ("leonard", None)),
        ("Something else entirely", (None, None)),
    ],
)
def test_quad_name(text, expected):
    assert quad_name(text) == expected


@pytest.mark.parametrize(
    "series, number",
    [
        ("Oklahoma Geologic Quadrangle OGQ-96", "96"),
        ("Oklahoma Geologic Quadrangle OGQ-77A", "77A"),
        ("Oklahoma Geologic Quadrangle 105", "105"),
        ("Oklahoma Geologic Quadrangle OGC-87", "87"),  # NGMDB typo
        ("Oklahoma Geological Survey Guidebook 12", None),
        (None, None),
    ],
)
def test_series_number(series, number):
    assert series_number(series) == number


@pytest.mark.parametrize("row", SEEDS, ids=[str(r[0]) for r in SEEDS])
def test_every_record_matches_its_entry(entries, row):
    entry, method, reason = match_seed(seed(row), entries)
    assert reason is None
    assert (entry.key, method) == (row[4], row[5])


def test_ngmdb_swaps_ogq_61_and_62(entries):
    # NGMDB: OGQ-61 Collinsville, OGQ-62 Sperry. The catalog and the
    # publisher's zips (OGQ-61.zip holds OGQ-61_Sperry_24K/) say the reverse,
    # so the title decides.
    collinsville = next(r for r in SEEDS if r[0] == 77162)
    entry, method, _ = match_seed(seed(collinsville), entries)
    assert "Collinsville" in entry.description
    assert (entry.key, method) == ("OGQ-62", "quad_name_series_conflict")


def test_name_shared_by_two_entries_is_ambiguous_without_size(entries):
    # Woodward is both OGQ-40 (30x60) and OGQ-102 (2-degree sheet).
    s = SeedRecord("x", "Geologic map of the Woodward quadrangle", "", 2002)
    entry, _, reason = match_seed(s, entries)
    assert entry is None
    assert reason == "ambiguous: OGQ-102, OGQ-40"


def test_size_disambiguates_a_shared_name(entries):
    s = SeedRecord("x", "Geologic map of the Woodward 30' X 60' quadrangle", "", 2002)
    entry, method, _ = match_seed(s, entries)
    assert (entry.key, method) == ("OGQ-40", "quad_name")


def test_unknown_record_is_unmatched_with_reason(entries):
    s = SeedRecord(
        "x",
        "Geologic map of the Atlantis 7.5' quadrangle",
        "Oklahoma Geologic Quadrangle OGQ-999",
        2030,
    )
    entry, _, reason = match_seed(s, entries)
    assert entry is None
    assert "OGQ-999 is not in the catalog" in reason


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://www.ou.edu/ogs", True),
        ("https://www.ou.edu/ogs/", True),
        ("https://www.ou.edu/ogs/maps/ogq", True),
        ("https://www.ou.edu/ogs/maps/ogq/", True),
        ("https://ou.edu/ogs/maps/ogq.html", True),
        ("https://www.ou.edu/ogs/maps/statemaps", False),
        (
            "https://ou.edu/content/dam/ogs/documents/ogqs/OGQ-99_Oklahoma_City_North_100K.pdf",
            False,
        ),
        ("https://www.mgs.md.gov/ogs", False),
    ],
)
def test_catalog_resolver_matches(url, ok):
    assert OgsOgqCatalogResolver().matches(url) is ok


def test_match_entries_emits_each_entry_once_with_keys(entries):
    seeds = [seed(r) for r in SEEDS]
    result = OgsOgqCatalogResolver().match_entries(entries, seeds)
    assert len(result.matches) == len(SEEDS)
    assert all(m.status == "matched" for m in result.matches)
    keys = {m.catalog_key for m in result.matches}
    assert len(keys) == len(SEEDS), "no two records should share an entry"
    assert {c.catalog_key for c in result.candidates} == keys
    assert len({c.url for c in result.candidates}) == len(result.candidates)
    # Every matched entry but Leonard (OGQ-72, color PDF only) ships GIS data.
    no_zip = keys - {c.catalog_key for c in result.candidates if c.file_type == "zip"}
    assert no_zip == {"OGQ-72"}
    assert all(c.resolver == "ogs_ogq" for c in result.candidates)


def test_duplicate_matches_share_one_set_of_files(entries):
    row = SEEDS[0]
    a, b = seed(row), seed(row)
    b.seed_page_id = "other"
    result = OgsOgqCatalogResolver().match_entries(entries, [a, b])
    assert [m.catalog_key for m in result.matches] == [row[4], row[4]]
    assert len(result.candidates) == 2


@pytest.mark.parametrize("row", DIRECT, ids=[str(r[0]) for r in DIRECT])
def test_direct_pdf_links_go_to_the_file_resolver(entries, row):
    _, _, url = row
    resolver = OgsOgqFileResolver(fetch_entries=lambda: entries)
    assert resolver.matches(url)
    assert not OgsOgqCatalogResolver().matches(url)
    urls = [c.url for c in resolver.resolve(url)]
    assert urls[0] == url
    # The catalog's copy of the linked PDF (http vs https) is not repeated.
    assert sum(u.endswith(".pdf") for u in urls) == 1


def test_direct_pdf_gains_the_gis_zip(entries):
    resolver = OgsOgqFileResolver(fetch_entries=lambda: entries)
    url = "https://ou.edu/content/dam/ogs/documents/ogqs/OGQ-104_Welch_NW_24K.pdf"
    out = [
        (c.url, c.file_type, c.resolver, c.catalog_key) for c in resolver.resolve(url)
    ]
    assert out == [
        (url, "pdf", "ogs_ogq_file", None),
        (
            "http://ou.edu/content/dam/ogs/documents/ogqs/OGQ-104_Welch_NW_24K.zip",
            "zip",
            "ogs_ogq_file",
            None,
        ),
    ]


def test_direct_link_survives_catalog_failure():
    def boom():
        raise ConnectionError("down")

    url = "http://ogs.ou.edu/docs/OGQ/OGQ-93-GIS.zip"
    resolver = OgsOgqFileResolver(fetch_entries=boom)
    assert resolver.matches(url)
    assert [c.url for c in resolver.resolve(url)] == [url]


@pytest.mark.parametrize(
    "url, number",
    [
        ("http://ogs.ou.edu/docs/OGQ/OGQ-93-GIS.zip", "93"),
        ("http://ogs.ou.edu/docs/OGQ/OGQ-78A.zip", "78A"),
        ("http://ogs.ou.edu/docs/OGQ/OGQ-18S1-bw.pdf", "18"),
        ("http://ou.edu/content/dam/ogs/documents/ogqs/OGQ_Index_Map.pdf", None),
        ("https://example.com/OGQ-93-GIS.zip", None),
    ],
)
def test_file_resolver_reads_series_from_filename(url, number):
    assert OgsOgqFileResolver._number(url) == number
