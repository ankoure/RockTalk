"""Where the API answers (#191): every endpoint under /api, the old paths
still served while clients move over, and /tiles at the root.

main.py can't be imported here (`rocktalk` resolves to the Scrapy package on the
test path), so this runs a short script from the repo root, the way
test_openapi.py does. The app is built without its lifespan, so it needs no
database or bucket: every request here is answered before either is used
(health checks, docs, 401s for a missing key, and tile requests without a
Range header).
"""

import gzip
import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent

SCRIPT = """
import json, sys
from fastapi.testclient import TestClient
from rocktalk.api.main import app
client = TestClient(app)  # not as a context manager: no lifespan, no DB
out = {}
for path in json.loads(sys.argv[1]):
    r = client.get(path, follow_redirects=False)
    out[path] = [r.status_code, r.headers.get("location")]
print(json.dumps(out))
"""

BOX = "minx=-72.6&miny=44.2&maxx=-72.5&maxy=44.3"


def _get(*paths: str) -> dict[str, list]:
    r = subprocess.run(
        [sys.executable, "-c", SCRIPT, json.dumps(paths)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_paths():
    got = _get(
        "/api/healthz",
        "/healthz",
        f"/api/report?{BOX}",
        f"/report?{BOX}",
        "/api/units?q=till",
        "/units?q=till",
        "/api/features/at?lon=-72.5&lat=44.2",
        "/features/at?lon=-72.5&lat=44.2",
        "/tiles/features.pmtiles",
        "/api/tiles/features.pmtiles",
        "/tiles/20261122-153000/features.pmtiles",
        "/tiles/latest/features.pmtiles",
        "/api/docs",
        "/api/redoc",
        "/api/openapi.json",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/map",
    )
    status = {p: s for p, (s, _) in got.items()}
    # Public: health check, docs and spec.
    for p in (
        "/api/healthz",
        "/healthz",
        "/api/docs",
        "/api/redoc",
        "/api/openapi.json",
    ):
        assert status[p] == 200, p
    # The map page is the web app's now (web/, #191), served by CloudFront.
    assert status["/map"] == 404
    # Data endpoints need a key under /api and at their old paths.
    for p in (
        f"/api/report?{BOX}",
        f"/report?{BOX}",
        "/api/units?q=till",
        "/units?q=till",
        "/api/features/at?lon=-72.5&lat=44.2",
        "/features/at?lon=-72.5&lat=44.2",
    ):
        assert status[p] == 401, p
    # Tiles stay at the root, where CloudFront serves them (#183), and need no
    # credentials. Without a Range header they answer 416 before reading
    # anything; a path that isn't a release id is 404.
    assert status["/tiles/features.pmtiles"] == 416
    assert status["/tiles/20261122-153000/features.pmtiles"] == 416
    assert status["/tiles/latest/features.pmtiles"] == 404
    assert status["/api/tiles/features.pmtiles"] == 404
    # The old docs pages and spec redirect, keeping the method (308).
    for p in ("/docs", "/redoc", "/openapi.json"):
        assert got[p] == [308, "/api" + p], p


RELEASE_SCRIPT = """
import json, sys
from fastapi.testclient import TestClient
from rocktalk.api import main
from rocktalk.api.releases import LIVE, Release
from rocktalk.api.tiles import Tilesets
main.tilesets = Tilesets(None, None, sys.argv[1])   # what lifespan sets, on a local file
client = TestClient(main.app)
out = {}
rel = Release("20261122-153000", "release_20261122_153000", "tiles/20261122-153000/features.pmtiles")
for r in (rel, LIVE):
    main.app.dependency_overrides[main.current_release] = lambda r=r: r
    got = client.get("/api/release")   # no credentials: the map reads it signed out
    out[str(r.id)] = got.json()["tiles_url"] if got.status_code == 200 else got.status_code
    out["cap"] = got.json().get("report_max_area_km2")
main.app.dependency_overrides.clear()
r = client.get("/tiles/20261122-153000/features.pmtiles", headers={"Range": "bytes=0-3"})
out["range"] = [r.status_code, r.content.decode(), r.headers.get("x-data-release"),
                r.headers.get("cache-control")]
print(json.dumps(out))
"""


def test_release_points_the_map_at_its_tiles(tmp_path):
    """#183/#192: GET /api/release gives the current release's tiles path, the
    pipeline's own archive while none is current, and the tiles route answers
    that path. Neither needs credentials, so the map works signed out."""
    archive = tmp_path / "features.pmtiles"
    archive.write_bytes(b"PMTi" + b"\0" * 60)
    r = subprocess.run(
        [sys.executable, "-c", RELEASE_SCRIPT, str(archive)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "PYTHONPATH": str(ROOT), "TILES_KEY": ""},
    )
    assert r.returncode == 0, r.stdout + r.stderr
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert got["20261122-153000"] == "/tiles/20261122-153000/features.pmtiles"
    assert got["None"] == "/tiles/features.pmtiles"
    # The box /report takes without polygons: the map says so before asking.
    assert got["cap"] == 250000.0
    status, body, release, cache = got["range"]
    assert (status, body, release) == (206, "PMTi", "20261122-153000")
    assert cache.startswith("public")


STATIC_SCRIPT = """
import json, sys
from fastapi.testclient import TestClient
from rocktalk.api import main
from rocktalk.api.tiles import Tilesets
main.tilesets = Tilesets(None, None, sys.argv[1])   # what lifespan sets, on a local file
client = TestClient(main.app)
out = {}
for path in json.loads(sys.argv[2]):
    r = client.get(path)
    out[path] = [r.status_code, r.headers.get("content-type"), r.headers.get("cache-control"),
                 r.json() if r.status_code == 200 else None]
print(json.dumps(out))
"""

DS = "22b4a773-7bf6-4a2d-b5ef-5cbb28cff2e2"
DS2 = "92a9918f-b6ae-4267-b709-052a7f483465"


def test_static_files_beside_the_tiles(tmp_path):
    """docs/tile_schema.md: datasets.json, vocab.json and units/<id>.json sit
    beside the archive; CloudFront serves them in production, and the API
    answers the same paths, with no credentials, for development."""
    archive = tmp_path / "features.pmtiles"
    archive.write_bytes(b"PMTi")
    files = tmp_path / "features.files"
    (files / "units").mkdir(parents=True)
    (files / "datasets.json").write_text('{"datasets": {}}')
    (files / "vocab.json").write_text('{"schema_version": 2}')
    (files / "units" / f"{DS}.json").write_text(
        '{"units": {"Qal": {"name": "Alluvium"}}}'
    )
    # As the bucket holds them: gzipped, which the client undoes.
    (files / "units" / f"{DS2}.json").write_bytes(gzip.compress(b'{"units": {}}'))
    paths = [
        "/tiles/20261122-153000/datasets.json",
        "/tiles/vocab.json",
        f"/tiles/20261122-153000/units/{DS}.json",
        f"/tiles/units/{DS}.json",
        "/tiles/20261122-153000/secrets.json",
        "/tiles/latest/datasets.json",
        "/tiles/20261122-153000/units/not-a-uuid.json",
        "/tiles/20261122-153000/units/00000000-0000-0000-0000-000000000000.json",
        f"/tiles/units/{DS2}.json",
    ]
    r = subprocess.run(
        [sys.executable, "-c", STATIC_SCRIPT, str(archive), json.dumps(paths)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    assert r.returncode == 0, r.stdout + r.stderr
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert got[paths[0]] == [
        200,
        "application/json",
        "public, max-age=300, s-maxage=86400",
        {"datasets": {}},
    ]
    assert got[paths[1]][3] == {"schema_version": 2}
    assert (
        got[paths[2]][3] == got[paths[3]][3] == {"units": {"Qal": {"name": "Alluvium"}}}
    )
    for p in paths[4:-1]:
        assert got[p][0] == 404, p
    assert got[paths[-1]][3] == {"units": {}}
