"""Step 4a: choose the maps to ingest and fetch their geodatabases.

From rocktalk_gems.csv and coverage_match.csv, for each publisher in
PUBLISHERS, takes the datasets Macrostrat lacks (`missing`, plus `review` rows
listed in REVIEW_AS_NEW) whose terms class is public_domain or attribution.
Writes

  ingest_plan.csv     one row per map: slug, batch (pilot / rest), the
                      maps.sources metadata, the RockTalk counts to compare
                      against, the local path of the geodatabase
  terms_excluded.csv  missing maps left out because of their terms

and, with --fetch, copies each geodatabase from RockTalk's bucket into
cache/gdb/<slug>/ through the shared S3 cache (GET only). --fetch takes the
pilot maps, and the rest only where they are already there; --fetch-all takes
everything.

    uv run python demo/macrostrat/plan_ingest.py [--fetch | --fetch-all]
"""

import csv
import io
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
REPO = HERE.parent.parent
GDB_DIR = HERE / "cache" / "gdb"
OK_TERMS = ("public_domain", "attribution")

# publisher (as RockTalk names it) -> slug prefix, and the state for names
PUBLISHERS = {
    "Arizona Geological Survey": ("azgs", "Arizona"),
    "Colorado Geological Survey": ("cgs", "Colorado"),
    "Idaho Geological Survey": ("igs", "Idaho"),
    "U.S. Geological Survey": ("usgs", "USGS"),
    "Alaska Division of Geological & Geophysical Surveys": ("dggs", "Alaska"),
    "Oregon Department of Geology and Mineral Industries": ("dogami", "Oregon"),
    "Oklahoma Geological Survey": ("ogs", "Oklahoma"),
    "Pennsylvania Geological Survey": ("pags", "Pennsylvania"),
    "Michigan Geological Survey": ("mgs", "Michigan"),
    "Wyoming State Geological Survey": ("wsgs", "Wyoming"),
    "Geological Survey of Alabama": ("gsa", "Alabama"),
    "Mississippi Department of Environmental Quality": ("mdeq", "Mississippi"),
    "Virginia Division of Geology and Mineral Resources": ("dgmr", "Virginia"),
    "Maryland Geological Survey": ("mdgs", "Maryland"),
    "University of Nebraska Conservation and Survey Division": ("csd", "Nebraska"),
    "South Carolina Geological Survey": ("scgs", "South Carolina"),
    "New Hampshire Geological Survey": ("nhgs", "New Hampshire"),
    "New York State Geological Survey": ("nysgs", "New York"),
    "Connecticut Geological and Natural History Survey": ("ctgs", "Connecticut"),
    "Delaware Geological Survey": ("dgs", "Delaware"),
    "North Dakota Geological Survey": ("ndgs", "North Dakota"),
    # the same surveys under the other name NGMDB gives them
    "Mississippi Department of Environmental Quality, Office of Geology": (
        "mdeq",
        "Mississippi",
    ),
    "Alabama Geological Survey": ("gsa", "Alabama"),
    "Virginia Division of Mineral Resources": ("dgmr", "Virginia"),
    # publishers whose missing maps are all restricted, unknown or review
    "Illinois State Geological Survey": ("isgs", "Illinois"),
    "New Mexico Bureau of Geology and Mineral Resources": ("nmbg", "New Mexico"),
    "New Mexico Bureau of Mines and Mineral Resources": ("nmbg", "New Mexico"),
    "Wisconsin Geological and Natural History Survey": ("wgnhs", "Wisconsin"),
    "Montana Bureau of Mines and Geology": ("mbmg", "Montana"),
    "Utah Geological Survey": ("ugs", "Utah"),
    "Maine Geological Survey": ("megs", "Maine"),
    "Indiana Geological and Water Survey": ("igws", "Indiana"),
    "Vermont Geological Survey": ("vgs", "Vermont"),
    "Iowa Geological Survey": ("iags", "Iowa"),
    "Iowa Geological and Water Survey": ("iags", "Iowa"),
    "University of Texas at Austin, Bureau of Economic Geology": ("beg", "Texas"),
    "Arkansas Geological Survey": ("ags", "Arkansas"),
    "Kentucky Geological Survey": ("kgs", "Kentucky"),
    "California Geological Survey": ("cags", "California"),
    "Kansas Geological Survey": ("ksgs", "Kansas"),
    "Ohio Division of Geological Survey": ("odgs", "Ohio"),
    "Washington Division of Geology and Earth Resources": ("wdger", "Washington"),
    "Journal of Maps": ("jom", "Journal of Maps"),
}
# Since 2026-12-15 the local Macrostrat also takes the missing maps whose terms
# are restricted or unknown, and the `review` rows (a possible match in
# Macrostrat, not confirmed). Their slugs start `r-`, `u-` or `v-` before the
# publisher prefix, so a package glob like 'isgs-*' never picks one up, and
# their batch is `terms` or `review`. Local use only: not for a package.
TERMS_SLUG = {"restricted": "r", "unknown": "u"}
REVIEW_SLUG = "v"

# Short titles for slugs and maps.sources.name, by NGMDB id. A slug over 41
# characters breaks their staging index name. Without an entry, the short title
# is read from the map's title.
SHORT = {
    "119794": "Arrastra Mountain NE",
    "119796": "Ives Peak",
    "119795": "Thorn Peak",
    "119313": "Imperial Reservoir",
    "118810": "Calderwood Butte",
    "119031": "Tucson Nogales Aggregate",
    "119797": "Stockton Hill",
    "118349": "Horseshoe Dam",
    "46593": "Gunnison County",
    "117231": "Walden 30x60 Surficial",
    "114200": "Park County",
    "114202": "Saguache County",
    "114201": "Lake County",
    "117233": "Delta 30x60",
    "118469": "Montrose 30x60",
    "117228": "Craig",
    "117229": "Meeker",
    "117230": "Steamboat Springs",
    "117232": "Grand Junction",
    "117674": "Eighteen Quadrangles",
    "115255": "Ottawa County",
    "115256": "Allegan County",
    "116276": "St Joseph County",
    "116379": "Kalamazoo County",
    "118093": "Cass County",
    "118898": "Muskegon County",
    "119888": "Blanca Peak Walsenburg",
    "111483": "Northern San Luis Valley",
    "118303": "Madison Valley",
    "111668": "Lower Crooked River Basin N",
    "111608": "Dalhart Oklahoma",
    "112979": "Earth MRI Placer 1-2",
    "112980": "Earth MRI Placer 3-4",
}
# Three 1:24,000 quadrangles, a 1:150,000 county map from 1999 and a
# 1:100,000 surficial compilation, for Colorado.
PILOT = [
    "119794",
    "119796",
    "119795",
    "119313",
    "118810",
    "106265",
    "109145",
    "106267",
    "46593",
    "117231",
]

# `review` rows that are a new release of a map Macrostrat holds an older one
# of. Treated as new maps, after the pilot.
REVIEW_AS_NEW = {"119797"}

# What the publisher's own records say, read by hand on 2026-12-11. RockTalk's
# terms class comes from the FGDC metadata inside each package; these are the
# AZGS library record (data.azgs.arizona.edu/api/v1/metadata/<id> -> license)
# and the UA Campus Repository item (dc.rights). They disagree; see README.
PUBLISHER_LICENSE = {
    "119794": ("CC BY-SA 4.0", "CC BY-NC-SA 4.0"),
    "119796": ("CC BY-SA 4.0", ""),
    "119795": ("CC BY-SA 4.0", ""),
    "119313": ("CC BY-SA 4.0", ""),
    "118810": ("CC BY-SA 4.0", "All rights reserved"),
    "119797": ("CC BY-SA 4.0", ""),
    "119031": ("CC BY-SA 4.0", "All rights reserved"),
    "118349": ("CC BY-SA 4.0", "All rights reserved"),
}
# Held back although RockTalk's class allows it: the repository copy this
# archive was downloaded from says "All rights reserved".
HOLD = {
    "119031": "UA repository item says 'All rights reserved'; "
    "AZGS library says CC BY-SA 4.0. Ask AZGS.",
    # Not a terms question: the archive doesn't hold one map for this record.
    "112980": "same archive (OFR_2022_01.zip, one geodatabase) as NGMDB 112979, "
    "which is ingested; RockTalk holds it as two datasets",
    "113756": "the archive RockTalk holds for this record (CGNHSof76-1.zip) is the "
    "Guilford quadrangle, Open File 76-1, not this map",
    "113757": "the archive RockTalk holds for this record (CGNHSof76-1.zip) is the "
    "Guilford quadrangle, Open File 76-1, not this map",
    "111564": "three quadrangle geodatabases in one release, merged into one "
    "RockTalk dataset; needs three sources",
    "118245": "three quadrangle geodatabases in one release, merged into one "
    "RockTalk dataset; needs three sources",
    "115448": "nine quadrangle geodatabases in one release, merged into one "
    "RockTalk dataset; needs nine sources",
    "119452": "a 3D framework model of the San Joaquin Basin: isochores, structure "
    "contours and wells, no map-unit polygons",
}


# Where the archive RockTalk's inventory names is not the map. AZGS's Calderwood
# Butte release ships Baldy Mountain's geodatabase (LowerAguaFriaRiverBaldyMtn.gdb,
# 217 polygons, the quadrangle to the north, which Macrostrat already holds);
# Calderwood Butte itself is only in the release's GeoPackage.
SOURCE_OVERRIDE = {
    "118810": (
        "ngmdb/69504b28-1026-4596-8801-8fdd0b545ce1/"
        "e9583389d6241e9ba9a27a08055e9011b532f8eca1da175cbcc01c2bc3f395c7/"
        "LowerAguaFriaCalderwoodButte.gpkg",
        "e9583389d6241e9ba9a27a08055e9011b532f8eca1da175cbcc01c2bc3f395c7",
        "6811648",
    ),
    # WSGS Goat Mountain: the geodatabase's feature classes are stored in
    # Compressed Data Format, which GDAL's OpenFileGDB driver can't read (only
    # the annotation classes and tables are listed). The release's GeMS
    # shapefile export holds the same map, and is what RockTalk ingested.
    "111469": (
        "rocktalk/de0401b1-e531-49c4-9463-5d308fbc93b7/"
        "05e7b772e3c27d3f9b0c8d447597921e31dbfb4b138b4bdb2d224b2d01eecb8b/"
        "gis-2021-ofr-4.zip",
        "05e7b772e3c27d3f9b0c8d447597921e31dbfb4b138b4bdb2d224b2d01eecb8b",
        "1876415",
    ),
}
# Archives in SOURCE_OVERRIDE that are a GeMS shapefile export, not a geodatabase.
SHAPEFILE_EXPORTS = {"111469", "111879"}


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def short_title(title: str) -> str:
    """'OF-17-03 Geologic Map of the Berthoud Quadrangle, Larimer ...' -> 'Berthoud'."""
    t = re.sub(r"^[A-Z]{2}-\d\d-\d\d[A-Z]?\s+", "", title)
    t = re.sub(r"[\u2018\u2019\u2032\u00b4]", "'", t)
    m = re.search(
        r"\bof (?:the |part of the |parts of the |portions of the )?(.+?)"
        r"(?:,? [\d.]+['-]? ?(?:x|by|X) ?[\d.]+.*?| 7[.½]\S*.*?| 15.*?)?,? "
        r"(?:[Qq]uadrangles?|30x60|[Aa]rea|[Mm]ap [Aa]rea|[Rr]egion)\b",
        t,
    )
    t = (
        m.group(1)
        if m
        else re.split(
            r",| \(|:",
            re.sub(r"^.*?\b[Mm]aps? (?:and .*? )?(?:of|for) (?:the )?", "", t),
        )[0]
    )
    return re.sub(r"\s*\(.*?\)", "", t).strip()


def fit_slug(prefix: str, nid: str, short: str) -> str:
    """prefix-id-short-title, cut at a word to the 41 characters their staging
    index names allow (SETUP_NOTES.md, snag 6)."""
    words = slugify(short).split("-")
    while words and len("-".join([prefix, nid, *words])) > 41:
        words.pop()
    return "-".join([prefix, nid, *words])


def license_text(r: dict) -> str:
    """maps.sources.license: terms class, its evidence, the library licence. <= 100 chars."""
    ev = " ".join((r["terms_evidence"] or "").split())
    if ev.lower() in ("none", "none."):
        ev = "FGDC Use_Constraints: None"
    text = f"{r['terms_class']} ({ev[:48]})" if ev else r["terms_class"]
    lib = PUBLISHER_LICENSE.get(r["ngmdb_id"], ("", ""))[0]
    if lib:
        text += f"; AZGS library: {lib}"
    return text[:100]


def plan_rows():
    inv = {
        r["dataset_id"]: r for r in csv.DictReader((HERE / "rocktalk_gems.csv").open())
    }
    plan, excluded = [], []
    for m in csv.DictReader((HERE / "coverage_match.csv").open()):
        if m["publisher"] not in PUBLISHERS:
            continue
        prefix, state = PUBLISHERS[m["publisher"]]
        if m["status"] not in ("missing", "review"):
            continue
        r = inv[m["dataset_id"]]
        nid = r["ngmdb_id"]
        batch = "pilot" if nid in PILOT else "rest"
        if m["status"] == "review" and nid not in REVIEW_AS_NEW:
            batch, prefix = "review", f"{REVIEW_SLUG}-{prefix}"
        elif r["terms_class"] not in OK_TERMS:
            batch = "terms"
            prefix = f"{TERMS_SLUG.get(r['terms_class'], 'u')}-{prefix}"
        if nid in HOLD or not r["gdb_s3_key"]:
            lib, repo = PUBLISHER_LICENSE.get(nid, ("", ""))
            excluded.append(
                {
                    "ngmdb_id": nid,
                    "title": r["title"],
                    "year": r["year"],
                    "feature_count": r["feature_count"],
                    "terms_class": r["terms_class"],
                    "terms_basis": r["terms_basis"],
                    "azgs_library_license": lib,
                    "ua_repository_rights": repo,
                    "reason": HOLD.get(nid)
                    or ("no geodatabase archive" if not r["gdb_s3_key"] else ""),
                }
            )
            continue
        short = SHORT.get(nid) or short_title(r["title"])
        slug = fit_slug(prefix, nid, short)
        urls = [u for u in (r["publisher_urls"] or "").split(" | ") if u]
        scale_n = re.search(r"1:([\d,]+)", r["map_scale"] or "")
        scale_n = int(scale_n.group(1).replace(",", "")) if scale_n else None
        plan.append(
            {
                "slug": slug,
                "prefix": prefix,
                "batch": batch,
                "terms_class": r["terms_class"],
                "ngmdb_id": nid,
                "dataset_id": r["dataset_id"],
                # maps.sources
                "name": f"{short}, {state}",
                "ref_title": r["title"],
                "authors": r["authors"],
                "ref_year": r["year"],
                "ref_source": ", ".join(x for x in (r["publisher"], r["series"]) if x),
                "url": urls[0] if urls else r["source_url"],
                "isbn_doi": (
                    ""
                    if not r["doi"]
                    else r["doi"].replace("hdl:", "https://hdl.handle.net/")
                    if r["doi"].startswith("hdl:")
                    else "doi:" + r["doi"]
                ),
                "scale": "large" if (scale_n or 0) <= 250_000 else "medium",
                "scale_denominator": scale_n or "",
                "license": license_text(r),
                # RockTalk's numbers, to compare with
                "rocktalk_polygons": r["feature_count"],
                "rocktalk_units": r["unit_count"],
                "rocktalk_units_described": r["units_described"],
                "match_status": m["status"],
                "gdb_s3_key": SOURCE_OVERRIDE.get(nid, (r["gdb_s3_key"],))[0],
                "gdb_sha256": SOURCE_OVERRIDE.get(nid, (0, r["gdb_sha256"]))[1],
                "gdb_bytes": SOURCE_OVERRIDE.get(nid, (0, 0, r["gdb_bytes"]))[2],
                "gdb_path": "",
            }
        )
    plan.sort(
        key=lambda p: (
            p["batch"] in ("terms", "review"),
            p["prefix"],
            p["batch"] != "pilot",
            PILOT.index(p["ngmdb_id"]) if p["ngmdb_id"] in PILOT else 0,
            p["slug"],
        )
    )
    return plan, excluded


# Releases with two GeMS geodatabases (surficial and bedrock). RockTalk's
# dataset is the surficial one (polygon counts match); the bedrock one is not
# in RockTalk as a dataset, so it is not ingested here.
PREFER_GDB = {
    # Bedrock and surficial maps of one area; RockTalk's 519 polygons are the surficial.
    "109476": "surficial",
    "117232": "Surficial",
    "117233": "Surficial",
    "118469": "Surficial",
    "118943": "surficial",
}


def _gdbs(folder: Path) -> list[Path]:
    """The geodatabases (or the one GeoPackage) under a folder, without macOS
    resource-fork copies."""
    found = sorted(g for g in folder.rglob("*.gdb") if "__MACOSX" not in g.parts)
    if len(found) > 1:  # base-map and external-data geodatabases ride along
        found = [g for g in found if _is_gems(g)] or found
    want = next((w for i, w in PREFER_GDB.items() if f"-{i}-" in folder.name), None)
    if len(found) > 1 and want:
        found = [g for g in found if want in g.name] or found
    return found or sorted(folder.glob("*.gpkg"))


def _is_gems(gdb: Path) -> bool:
    """True if the geodatabase has both MapUnitPolys and DescriptionOfMapUnits."""
    import subprocess

    out = subprocess.run(
        ["ogrinfo", "-so", "-q", str(gdb)], capture_output=True, text=True
    ).stdout
    names = {
        line.split(": ", 1)[1].split(" (")[0].strip()
        for line in out.splitlines()
        if ": " in line
    }
    return {"MapUnitPolys", "DescriptionOfMapUnits"} <= names


def fetch(plan, everything: bool):
    """Copy each archive from S3 through RockTalk's shared cache; unpack the .gdb."""
    # Low on purpose. The cap counts every worktree's reads today (UTC).
    os.environ.setdefault("ROCKTALK_S3_DAILY_GB", "3")
    sys.path.insert(0, str(REPO / "rocktalk"))
    import connect
    import s3_cache

    s3, bucket = connect.s3_client(), connect.bucket()
    for p in plan:
        dest = GDB_DIR / p["slug"]
        gdbs = _gdbs(dest) if dest.exists() else []
        if not gdbs and not (everything or p["batch"] == "pilot"):
            continue
        if not gdbs:
            dest.mkdir(parents=True, exist_ok=True)
            archive = dest / p["gdb_s3_key"].rsplit("/", 1)[-1]
            try:
                s3_cache.download_file(s3, bucket, p["gdb_s3_key"], archive)
            except s3_cache.EgressCapExceeded:
                # One archive over the day's cap must not stop the rest.
                dest.rmdir()
                print(
                    f"  {p['slug']}: SKIPPED, {int(p['gdb_bytes'] or 0) / 1e9:.2f} GB "
                    "is past today's S3 egress cap"
                )
                p["gdb_path"] = ""
                continue
            if archive.suffix == ".gpkg":  # used as it is; a copy the CLI may open
                data = archive.read_bytes()
                archive.unlink()  # the hard link into the read-only cache
                archive.write_bytes(data)
            elif p["ngmdb_id"] in SHAPEFILE_EXPORTS:
                for stale in _gdbs(dest):  # the unreadable geodatabase
                    shutil.rmtree(stale)
                shapefile_export_to_gpkg(archive, dest)
                archive.unlink()
            else:
                try:
                    unpack_gdbs(archive, dest)
                except zipfile.BadZipFile:
                    try:
                        unpack_map_package(archive, dest)
                    except Exception as e:
                        print(f"  {p['slug']}: {archive.name} not unpacked: {e}")
                archive.unlink()
            gdbs = _gdbs(dest)
        if len(gdbs) != 1:
            print(
                f"  {p['slug']}: SKIPPED, expected one GeMS .gdb, found "
                f"{[g.name for g in gdbs]}"
            )
            p["gdb_path"] = ""
            continue
        p["gdb_path"] = str(gdbs[0].relative_to(HERE))
        print(f"  {p['slug']}: {p['gdb_path']}")


def unpack_map_package(archive: Path, dest: Path) -> None:
    """Extract the geodatabase of an ArcGIS map package (.mpk, a 7-zip archive).

    A package holds one copy of the geodatabase per ArcGIS version it was
    saved for (`v10/x.gdb`, `v108/x.gdb`); the newest is taken.
    """
    import tempfile

    import py7zr

    with py7zr.SevenZipFile(archive) as z:
        names = z.getnames()
        if any(n.startswith("/") or ".." in Path(n).parts for n in names):
            raise SystemExit(f"unsafe path in {archive}")
        tops = {Path(n).parts[0] for n in names if ".gdb/" in n.lower()}
        if not tops:
            return
        top = max(tops, key=lambda v: int(re.sub(r"\D", "", v) or 0))
        members = [n for n in names if Path(n).parts[0] == top and ".gdb" in n.lower()]
        with tempfile.TemporaryDirectory(dir=dest) as tmp:
            z.extract(path=tmp, targets=members)
            for gdb in Path(tmp, top).glob("*.gdb"):
                shutil.move(str(gdb), dest / gdb.name)


# Field names a GeMS shapefile export shortens to fit the 10-character limit.
SHAPEFILE_FIELDS = {
    "IdeConf": "IdentityConfidence",
    "ExiConf": "ExistenceConfidence",
    "LocConfM": "LocationConfidenceMeters",
    "IsCon": "IsConcealed",
    "DatSrcID": "DataSourceID",
    "Inc": "Inclination",
    "OriConDeg": "OrientationConfidenceDegrees",
    "PlotAtSca": "PlotAtScale",
    "LocSrcID": "LocationSourceID",
    "OriSrcID": "OrientationSourceID",
}


def shapefile_export_to_gpkg(archive: Path, dest: Path) -> None:
    """Write a GeMS shapefile export (`XX_MapUnitPolys.shp`, ...,
    `DescriptionOfMapUnits.csv`) as one GeoPackage with the GeMS layer and
    field names, which `maps ingest --pipeline gems` takes."""
    import tempfile
    import warnings

    import geopandas
    import pandas

    out = dest / f"{archive.stem}.gpkg"
    out.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as tmp, zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            parts = Path(info.filename).parts
            if ".." in parts or info.filename.startswith("/"):
                raise SystemExit(f"unsafe path in {archive}: {info.filename}")
        zf.extractall(tmp)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            for shp in sorted(Path(tmp).rglob("*.shp")):
                if shp.parent.name.endswith("-simple"):
                    continue  # the same layers again, as the GeMS tool flattens them
                layer = shp.stem.split("_", 1)[-1]  # GM_MapUnitPolys
                df = geopandas.read_file(shp).rename(columns=SHAPEFILE_FIELDS)
                df.to_file(out, layer=layer, driver="GPKG")
            for table in sorted(Path(tmp).rglob("*.csv")):
                df = pandas.read_csv(table, dtype=str, keep_default_na=False)
                geopandas.GeoDataFrame(df).to_file(out, layer=table.stem, driver="GPKG")


def unpack_gdbs(archive, dest: Path) -> None:
    """Extract only the file geodatabases in a zip, flattened to dest/<name>.gdb/.

    Publisher zips also hold PDFs, shapefile copies and macOS resource forks.
    """
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        if not any(".gdb/" in n.lower() for n in names):
            # Alaska DGGS and some USGS releases wrap the geodatabase in a
            # second zip inside the first.
            for n in names:
                if n.lower().endswith(".zip") and "__MACOSX" not in n:
                    unpack_gdbs(io.BytesIO(zf.read(n)), dest)
            return
        for info in zf.infolist():
            parts = Path(info.filename).parts
            at = next(
                (i for i, part in enumerate(parts) if part.lower().endswith(".gdb")),
                None,
            )
            if at is None or "__MACOSX" in parts or info.is_dir():
                continue
            inside = parts[at:]
            if any(part in ("..", "") or part.startswith("/") for part in inside):
                raise SystemExit(f"unsafe path in {archive}: {info.filename}")
            target = dest.joinpath(*inside)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)


def write(path, rows):
    if not rows:
        path.write_text("")
        return
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main():
    plan, excluded = plan_rows()
    for p in plan:
        g = _gdbs(GDB_DIR / p["slug"]) if (GDB_DIR / p["slug"]).exists() else []
        p["gdb_path"] = str(g[0].relative_to(HERE)) if len(g) == 1 else ""
    if "--fetch" in sys.argv or "--fetch-all" in sys.argv:
        from dotenv import load_dotenv

        load_dotenv(REPO / ".env")
        fetch(plan, everything="--fetch-all" in sys.argv)
    write(HERE / "ingest_plan.csv", plan)
    write(HERE / "terms_excluded.csv", excluded)
    for prefix in sorted({p["prefix"] for p in plan}):
        mine = [p for p in plan if p["prefix"] == prefix]
        pilot = [p for p in mine if p["batch"] == "pilot"]
        print(
            f"{prefix}: {len(mine)} maps to ingest ({len(pilot)} pilot); archives "
            f"{sum(int(p['gdb_bytes']) for p in pilot) / 1e6:.0f} MB pilot, "
            f"{sum(int(p['gdb_bytes']) for p in mine) / 1e6:.0f} MB in all"
        )
        for p in mine:
            print(
                f"  {p['batch']:5} {p['slug']:42} {p['rocktalk_polygons']:>5} polygons"
                f"  {'fetched' if p['gdb_path'] else '-':7}  {p['license']}"
            )
    print(f"{len(excluded)} left out:")
    for e in excluded:
        print(f"  {e['ngmdb_id']} {e['title'][:60]}: {e['reason']}")


if __name__ == "__main__":
    main()
