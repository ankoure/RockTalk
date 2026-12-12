"""A web map of the maps in the local Macrostrat.

Serves one page (viewer.html) and passes its tile requests to Macrostrat's own
per-map vector-tile function, `tile_layers.map(x, y, z, {"source_id": ...})`,
so the units, lines and points are drawn from what their pipeline produced.
Legend rows come from `maps.legend`.

Reads the local Macrostrat only, in read-only sessions, and listens on
127.0.0.1. The page loads MapLibre from unpkg and a basemap from OpenStreetMap.

    uv run python demo/macrostrat/viewer.py [--port 8765] [--database NAME]
"""

import argparse
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).parent))
from ingest_maps import dsn, local_config  # noqa: E402

HERE = Path(__file__).parent
TILE = re.compile(r"^/tiles/(\d+)/(\d+)/(\d+)/(\d+)$")
LOCAL = threading.local()
DSN = ""

SOURCES = """
SELECT s.source_id, s.slug, s.name, s.ref_title, s.authors, s.ref_year, s.ref_source,
       s.url, s.scale_denominator, s.license,
       ARRAY[st_xmin(s.rgeom), st_ymin(s.rgeom), st_xmax(s.rgeom), st_ymax(s.rgeom)] AS bbox,
       (SELECT count(*) FROM maps.polygons p WHERE p.source_id = s.source_id) AS polygons,
       (SELECT count(*) FROM maps.lines p WHERE p.source_id = s.source_id) AS lines,
       (SELECT count(*) FROM maps.points p WHERE p.source_id = s.source_id) AS points
  FROM maps.sources s
 WHERE s.rgeom IS NOT NULL
   AND EXISTS (SELECT 1 FROM maps.polygons p WHERE p.source_id = s.source_id)
 ORDER BY s.slug"""

LEGEND = """
SELECT legend_id, name, strat_name, age, lith, descrip, comments, color,
       best_age_bottom::float AS best_age_bottom, best_age_top::float AS best_age_top,
       area::float AS area
  FROM maps.legend
 WHERE source_id = %s
 ORDER BY best_age_top NULLS LAST, best_age_bottom NULLS LAST, name"""


def connection() -> psycopg.Connection:
    """One read-only connection per server thread."""
    conn = getattr(LOCAL, "conn", None)
    if conn is None or conn.closed:
        conn = psycopg.connect(
            DSN, autocommit=True, options="-c default_transaction_read_only=on"
        )
        LOCAL.conn = conn
    return conn


def query(sql: str, params: tuple = (), rows: bool = True):
    try:
        cur = connection().cursor(row_factory=dict_row if rows else None)
        cur.execute(sql, params)
    except psycopg.OperationalError:  # the database restarted; reconnect once
        LOCAL.conn = None
        cur = connection().cursor(row_factory=dict_row if rows else None)
        cur.execute(sql, params)
    return cur.fetchall()


class Handler(BaseHTTPRequestHandler):
    def send(
        self, body: bytes, content_type: str, status: int = 200, cache: str = "no-cache"
    ):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, value, status: int = 200):
        self.send(json.dumps(value, default=str).encode(), "application/json", status)

    def do_GET(self):
        url = urlparse(self.path)
        try:
            if url.path == "/":
                self.send(
                    (HERE / "viewer.html").read_bytes(), "text/html; charset=utf-8"
                )
            elif url.path == "/sources":
                self.send_json(query(SOURCES))
            elif url.path == "/legend":
                source_id = int(parse_qs(url.query)["source_id"][0])
                self.send_json(query(LEGEND, (source_id,)))
            elif m := TILE.match(url.path):
                source_id, z, x, y = map(int, m.groups())
                ((tile,),) = query(
                    "SELECT tile_layers.map(%s, %s, %s, %s::json)",
                    (x, y, z, json.dumps({"source_id": source_id})),
                    rows=False,
                )
                self.send(
                    bytes(tile or b""),
                    "application/vnd.mapbox-vector-tile",
                    cache="max-age=60",
                )
            else:
                self.send_json({"error": "not found"}, 404)
        except (KeyError, ValueError):
            self.send_json({"error": "bad request"}, 400)
        except psycopg.Error as e:
            self.send_json({"error": str(e).splitlines()[0]}, 500)

    def log_message(self, fmt, *args):
        if not self.path.startswith("/tiles/"):
            super().log_message(fmt, *args)


def main():
    global DSN
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--database", help="default: the [local] database (macrostrat)")
    args = ap.parse_args()

    DSN = dsn(local_config(), args.database)
    maps = query(SOURCES)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as e:
        raise SystemExit(
            f"Port {args.port} is in use ({e.strerror}). The viewer may already be "
            f"running at http://127.0.0.1:{args.port}/; otherwise pass --port."
        )
    print(
        f"{len(maps)} maps  ->  http://127.0.0.1:{args.port}/   (Ctrl-C to stop)",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
