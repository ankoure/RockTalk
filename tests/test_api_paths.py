"""Where the API answers (#191): every endpoint under /api, the old paths
still served while clients move over, and /tiles at the root.

main.py can't be imported here (`rocktalk` resolves to the Scrapy package on the
test path), so this runs a short script from the repo root, the way
test_openapi.py does. The app is built without its lifespan, so it needs no
database or bucket: every request here is answered before either is used
(health checks, docs, and 401s for a missing key).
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
        "/api/docs", "/api/redoc", "/api/openapi.json",
        "/docs", "/redoc", "/openapi.json",
        "/map",
    )
    status = {p: s for p, (s, _) in got.items()}
    # Public: health check, docs, spec and the map page.
    for p in ("/api/healthz", "/healthz", "/api/docs", "/api/redoc", "/api/openapi.json", "/map"):
        assert status[p] == 200, p
    # Data endpoints need a key under /api and at their old paths.
    for p in (f"/api/report?{BOX}", f"/report?{BOX}", "/api/units?q=till", "/units?q=till",
              "/api/features/at?lon=-72.5&lat=44.2", "/features/at?lon=-72.5&lat=44.2"):
        assert status[p] == 401, p
    # Tiles stay at the root, where CloudFront serves them (#183).
    assert status["/tiles/features.pmtiles"] == 401
    assert status["/api/tiles/features.pmtiles"] == 404
    # The old docs pages and spec redirect, keeping the method (308).
    for p in ("/docs", "/redoc", "/openapi.json"):
        assert got[p] == [308, "/api" + p], p
