"""Where the API answers (#191): every endpoint under /api, the old paths
still served while clients move over, and /tiles at the root.

main.py can't be imported here (`rocktalk` resolves to the Scrapy package on the
test path), so this runs a short script from the repo root, the way
test_openapi.py does. The app is built without its lifespan, so it needs no
database or bucket: every request here is answered before either is used
(health checks, docs, 401s for a missing key, and tile requests without a
Range header).
"""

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
    r = subprocess.run([sys.executable, "-c", SCRIPT, json.dumps(paths)], cwd=ROOT,
                       capture_output=True, text=True, timeout=120,
                       env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_paths():
    got = _get(
        "/api/healthz", "/healthz",
        f"/api/report?{BOX}", f"/report?{BOX}",
        "/api/units?q=till", "/units?q=till",
        "/api/features/at?lon=-72.5&lat=44.2", "/features/at?lon=-72.5&lat=44.2",
        "/tiles/features.pmtiles", "/api/tiles/features.pmtiles",
        "/tiles/20261122-153000/features.pmtiles", "/tiles/latest/features.pmtiles",
        "/api/docs", "/api/redoc", "/api/openapi.json",
        "/docs", "/redoc", "/openapi.json",
        "/map",
    )
    status = {p: s for p, (s, _) in got.items()}
    # Public: health check, docs and spec.
    for p in ("/api/healthz", "/healthz", "/api/docs", "/api/redoc", "/api/openapi.json"):
        assert status[p] == 200, p
    # The map page is the web app's now (web/, #191), served by CloudFront.
    assert status["/map"] == 404
    # Data endpoints need a key under /api and at their old paths.
    for p in (f"/api/report?{BOX}", f"/report?{BOX}", "/api/units?q=till", "/units?q=till",
              "/api/features/at?lon=-72.5&lat=44.2", "/features/at?lon=-72.5&lat=44.2"):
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
from rocktalk.api.auth import Principal, require_principal
from rocktalk.api.releases import LIVE, Release
from rocktalk.api.tiles import Tilesets
main.tilesets = Tilesets(None, None, sys.argv[1])   # what lifespan sets, on a local file
main.app.dependency_overrides[require_principal] = lambda: Principal(api_key_id="k")
client = TestClient(main.app)
out = {}
rel = Release("20261122-153000", "release_20261122_153000", "tiles/20261122-153000/features.pmtiles")
for r in (rel, LIVE):
    main.app.dependency_overrides[main.current_release] = lambda r=r: r
    out[str(r.id)] = client.get("/api/release").json()["tiles_url"]
main.app.dependency_overrides.clear()
r = client.get("/tiles/20261122-153000/features.pmtiles", headers={"Range": "bytes=0-3"})
out["range"] = [r.status_code, r.content.decode(), r.headers.get("x-data-release"),
                r.headers.get("cache-control")]
print(json.dumps(out))
"""


def test_release_points_the_map_at_its_tiles(tmp_path):
    """#183/#192: GET /api/release gives the current release's tiles path, the
    pipeline's own archive while none is current, and the tiles route answers
    that path with no credentials."""
    archive = tmp_path / "features.pmtiles"
    archive.write_bytes(b"PMTi" + b"\0" * 60)
    r = subprocess.run([sys.executable, "-c", RELEASE_SCRIPT, str(archive)], cwd=ROOT,
                       capture_output=True, text=True, timeout=120,
                       env={**os.environ, "PYTHONPATH": str(ROOT), "TILES_KEY": ""})
    assert r.returncode == 0, r.stdout + r.stderr
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert got["20261122-153000"] == "/tiles/20261122-153000/features.pmtiles"
    assert got["None"] == "/tiles/features.pmtiles"
    status, body, release, cache = got["range"]
    assert (status, body, release) == (206, "PMTi", "20261122-153000")
    assert cache.startswith("public")
