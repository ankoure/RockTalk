"""Downloader worker.

Polls `filereference` for rows with status='pending', streams each URL
to a temp file, computes SHA-256, uploads to S3, and flips the row to
status='downloaded' (or 'failed'). Dedupes by checksum: if two URLs
produce identical bytes, both rows point at the same S3 object.

ArcGIS layer rows (file_type='arcgis_service', `.../FeatureServer/<id>`)
are exported to GeoJSON. A service-level row (no layer id, left by older
resolver runs) is expanded into one pending row per layer and table,
linked to the same pages, and marked skipped with an `expanded:` reason.

Files over MAX_DOWNLOAD_BYTES (env, default 4 GiB) are not fetched: the row
goes to status='deferred_large' with the size in last_error/file_size, so a
later pass with a bigger cap or a different machine can pick them up (e.g.
USGS DR-1210's 10.7 GB full database). The size comes from Content-Length
when the server sends it; otherwise the stream is cut off at the cap.

For a deferred zip, the member list is still read from its central
directory with HTTP Range requests (remote_zip.py, 1-3 requests) and
stored in archive_member with source='remote', so sidecar unit
descriptions inside it can be found without the download (#5). Set
REMOTE_MANIFEST=0 to turn that off. `remote_zip.py URL --sidecars --out DIR`
fetches just those members.

`--partial-large` goes back to the deferred zips in scope (one of the scope
flags below is required) and stores each one without its bulk: the member
list is read as above, the geodatabases and folders over PARTIAL_GROUP_BYTES
(env, default 1 GiB uncompressed; rasters, in practice) are left out, and the
rest is fetched member by member with Range requests and stored as
`<name>.partial.zip`. The row becomes 'downloaded', with what was left out
in last_error ("partial: ..."). A zip whose remainder is still over the cap
stays deferred. UMN's C-51 atlas DVD (8.4 GB, 15 GB of sand-model grids)
comes to about 1 GB this way.

`--publisher NAME` only claims files linked from that publisher's records
(dataset.publisher), so one source can be downloaded while other sources'
queues are left to their own runs. `--url-regex REGEX` only claims rows
whose URL matches (PostgreSQL `~*`). `--ngmdb-id ID [ID ...]` only claims
files linked from those NGMDB records (one source issue's records). They
can be combined.

Run:
    uv run python rocktalk/ingest/download_worker.py [--publisher "U.S. Geological Survey"]
        [--url-regex REGEX] [--ngmdb-id ID ...]
"""

import argparse
import hashlib
import logging
import os
import re
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from dotenv import load_dotenv
from sqlalchemy import text

if __package__ in (
    None,
    "",
):  # run as rocktalk/ingest/download_worker.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect
import remote_zip
import s3_cache
from rocktalk.arcgis_export import (
    NotALayerUrl,
    export_layer_geojson,
    is_layer_url,
    service_layer_urls,
)
from rocktalk.parsers.ngmdb import NGMDB_FACTPAGE_URL
from rocktalk.resolvers import va_energy_store
from rocktalk.resolvers.http import session
from rocktalk.triage import EXPANDED_PREFIX, classify_exception


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("download_worker")


CHUNK = 1024 * 1024
REQUEST_TIMEOUT = (15, 120)  # (connect, read) seconds
MAX_ATTEMPTS = 3
MAX_DOWNLOAD_BYTES = int(os.getenv("MAX_DOWNLOAD_BYTES", str(4 * 1024**3)))
REMOTE_MANIFEST = os.getenv("REMOTE_MANIFEST", "1") not in ("0", "false", "no")
# --partial-large leaves out geodatabases and folders bigger than this.
PARTIAL_GROUP_BYTES = int(os.getenv("PARTIAL_GROUP_BYTES", str(1024**3)))
PARTIAL_PREFIX = "partial:"


class TooLarge(Exception):
    def __init__(self, size, cap, exact):
        self.size = size
        self.cap = cap
        self.exact = exact
        what = (
            f"{size} bytes" if exact else f"more than {size} bytes (no Content-Length)"
        )
        super().__init__(f"{what} exceeds MAX_DOWNLOAD_BYTES={cap}")


def _content_length(headers):
    try:
        n = int(headers.get("Content-Length", ""))
    except ValueError:
        return None
    # Compressed transfer: the header is the encoded size, not the file size.
    if headers.get("Content-Encoding", "identity").lower() not in ("", "identity"):
        return None
    return n if n >= 0 else None


_EXT_RE = re.compile(r"^[a-z0-9]+(?:\.[a-z0-9]+)?$")
# Lenient on purpose: irma.nps.gov sends `atttachment; filename="x.zip"`.
_DISPOSITION_RE = re.compile(
    r"""filename\*?=(?:UTF-8'[^']*')?"?([^";]+)"?""", re.IGNORECASE
)


def _disposition_filename(header):
    """File name from a Content-Disposition header, or None."""
    if not header:
        return None
    m = _DISPOSITION_RE.search(header)
    if not m:
        return None
    name = os.path.basename(unquote(m.group(1)).strip().replace("\\", "/"))
    return name or None


# URL basenames that name a server script rather than the file it serves.
_SCRIPT_EXTENSIONS = (".php", ".asp", ".aspx", ".jsp", ".cgi", ".pl")


def _pick_basename(url: str, file_type=None, disposition=None) -> str:
    """Object name for the S3 key.

    Uses the URL basename unless it has no extension or names a server
    script, in which case the server's Content-Disposition name (DataStore's
    `/DownloadFile/<id>`, Box's `index.php?rm=box_download_shared_file`) or,
    failing that, the resolver's file_type is used (ArcGIS
    `/items/<id>/data` -> `data.zip`). The ingester relies on the suffix
    to unzip.
    """
    name = os.path.basename(urlparse(url).path)
    if "." not in name or name.lower().endswith(_SCRIPT_EXTENSIONS):
        name = _disposition_filename(disposition) or name
    if name and "." not in name and file_type and _EXT_RE.match(file_type):
        name = f"{name}.{file_type}"
    return (name or "download.bin")[:255]


def _open(url: str):
    """Streamed response for a filereference URL.

    Usually a plain GET. Virginia Energy store files (`...#free-download`,
    #36) only come back after a form postback in the same session.
    """
    if va_energy_store.is_free_download_url(url):
        return va_energy_store.open_free_download(url, timeout=REQUEST_TIMEOUT)
    return session().get(
        url, stream=True, timeout=REQUEST_TIMEOUT, allow_redirects=True
    )


def _stream_to_temp(url: str, max_bytes: int = MAX_DOWNLOAD_BYTES):
    """Download to a temp file. Returns (path, sha256, size, content_disposition).

    Raises TooLarge if the file exceeds `max_bytes`."""
    h = hashlib.sha256()
    size = 0
    disposition = None
    tmp = tempfile.NamedTemporaryFile(delete=False)
    try:
        with _open(url) as r:
            r.raise_for_status()
            disposition = r.headers.get("Content-Disposition")
            declared = _content_length(r.headers)
            if declared is not None and declared > max_bytes:
                raise TooLarge(declared, max_bytes, exact=True)
            for chunk in r.iter_content(chunk_size=CHUNK):
                if not chunk:
                    continue
                size += len(chunk)
                if size > max_bytes:
                    raise TooLarge(max_bytes, max_bytes, exact=False)
                tmp.write(chunk)
                h.update(chunk)
        tmp.close()
        return tmp.name, h.hexdigest(), size, disposition
    except Exception:
        tmp.close()
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        raise


def _upload(s3, bucket, key, path):
    s3.upload_file(path, bucket, key)


def seed_urls(ngmdb_ids) -> list[str]:
    return [NGMDB_FACTPAGE_URL.format(ngmdb_id=i) for i in ngmdb_ids]


# Files linked from the given NGMDB records (seed page -> link -> destination
# page -> page_filereference), the way record_triage counts them.
RECORD_SCOPE_SQL = """
                    AND f.id IN (SELECT pf.filereference_id
                                   FROM page s
                                   JOIN link l ON l.source_page_id = s.id
                                   JOIN page_filereference pf ON pf.page_id = l.destination_page_id
                                  WHERE s.is_seed AND s.url = ANY(:seed_urls))"""


def _claim_next(conn, publisher=None, url_regex=None, ngmdb_ids=None):
    scope, params = "", {"publisher": publisher, "url_regex": url_regex}
    if ngmdb_ids:
        scope, params["seed_urls"] = RECORD_SCOPE_SQL, seed_urls(ngmdb_ids)
    row = conn.execute(
        text(f"""
            UPDATE filereference
               SET status = 'downloading',
                   attempts = attempts + 1
             WHERE id = (
                 SELECT f.id FROM filereference f
                  WHERE f.status = 'pending'
                    AND (CAST(:publisher AS TEXT) IS NULL OR EXISTS (
                        SELECT 1 FROM page_filereference pf
                          JOIN link l ON l.destination_page_id = pf.page_id
                          JOIN dataset d ON d.source_page_id = l.source_page_id
                         WHERE pf.filereference_id = f.id
                           AND d.publisher = CAST(:publisher AS TEXT)))
                    AND (CAST(:url_regex AS TEXT) IS NULL OR f.url ~* CAST(:url_regex AS TEXT)){scope}
                  ORDER BY f.created_at
                  FOR UPDATE SKIP LOCKED
                  LIMIT 1
             )
         RETURNING id, url, source_page_id, attempts, file_type
        """),
        params,
    ).fetchone()
    return row


def _mark_downloaded(conn, row_id, *, storage_key, checksum, size):
    conn.execute(
        text("""
            UPDATE filereference
               SET status = 'downloaded',
                   storage_key = :storage_key,
                   checksum = :checksum,
                   file_size = :size,
                   downloaded_at = :ts,
                   last_error = NULL
             WHERE id = :id
        """),
        {
            "id": row_id,
            "storage_key": storage_key,
            "checksum": checksum,
            "size": size,
            "ts": datetime.now(timezone.utc),
        },
    )


def _mark_failed(conn, row_id, err, attempts, url=""):
    final = attempts >= MAX_ATTEMPTS
    # Classified reason (dead_link, blocked, ...) for triage_status.py.
    failure_status = classify_exception(err, url).status
    conn.execute(
        text("""
            UPDATE filereference
               SET status = :status,
                   last_error = :err,
                   failure_status = :failure_status
             WHERE id = :id
        """),
        {
            "id": row_id,
            "status": "failed" if final else "pending",
            "err": str(err)[:4000],
            "failure_status": failure_status,
        },
    )


def _mark_skipped(conn, row_id, reason):
    conn.execute(
        text("""
            UPDATE filereference
               SET status = 'skipped',
                   last_error = :err
             WHERE id = :id
        """),
        {"id": row_id, "err": reason[:4000]},
    )


def _mark_deferred_large(conn, row_id, err):
    conn.execute(
        text("""
            UPDATE filereference
               SET status = 'deferred_large',
                   file_size = :size,
                   last_error = :err
             WHERE id = :id
        """),
        {"id": row_id, "size": err.size if err.exact else None, "err": str(err)[:4000]},
    )


def _looks_like_zip(url, file_type):
    ft = (file_type or "").lower().lstrip(".")
    return ft == "zip" or urlparse(url).path.lower().endswith(".zip")


def _record_remote_manifest(engine, row_id, url, file_type):
    """List a deferred zip's members via Range reads into archive_member."""
    if not (REMOTE_MANIFEST and _looks_like_zip(url, file_type)):
        return
    try:
        members = remote_zip.list_members(url, session())
    except Exception as e:  # no Range support, not a zip, ...: just no manifest
        log.info("no remote manifest for %s: %s", url, e)
        return
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM archive_member WHERE filereference_id = :id"),
            {"id": row_id},
        )
        for m in members:
            conn.execute(
                text("""
                INSERT INTO archive_member
                    (filereference_id, path, size, compressed_size, kind, source)
                VALUES (:id, :path, :size, :csize, :kind, 'remote')
                ON CONFLICT (filereference_id, path) DO NOTHING
            """),
                {
                    "id": row_id,
                    "path": m.path[:2048],
                    "size": m.size,
                    "csize": m.compressed_size,
                    "kind": m.kind,
                },
            )
    log.info(
        "remote manifest for %s: %d members, %d sidecar candidates",
        url,
        len(members),
        len(remote_zip.sidecar_members(members)),
    )


def _existing_by_checksum(conn, checksum):
    row = conn.execute(
        text("""
            SELECT storage_key, file_size
              FROM filereference
             WHERE checksum = :c AND storage_key IS NOT NULL
             LIMIT 1
        """),
        {"c": checksum},
    ).fetchone()
    return row


def _queue_layer(conn, service_row_id, layer_url):
    """Insert a pending row for one layer of a service row, inheriting its
    page, resolver and catalog key, and link it to all of its pages."""
    conn.execute(
        text("""
            INSERT INTO filereference
                (id, url, source_page_id, file_type, resolver, catalog_key, status)
            SELECT :id, :url, source_page_id, 'arcgis_service', resolver, catalog_key, 'pending'
              FROM filereference WHERE id = :service_id
            ON CONFLICT (url) DO NOTHING
        """),
        {"id": str(uuid.uuid4()), "url": layer_url, "service_id": service_row_id},
    )
    conn.execute(
        text("""
            INSERT INTO page_filereference (page_id, filereference_id)
            SELECT pf.page_id, f.id
              FROM page_filereference pf
              JOIN filereference f ON f.url = :url
             WHERE pf.filereference_id = :service_id
            ON CONFLICT DO NOTHING
        """),
        {"url": layer_url, "service_id": service_row_id},
    )


def _expand_service(engine, row_id, url, attempts):
    """Replace a service-level row with one pending row per layer."""
    try:
        layers = service_layer_urls(url)
    except Exception as e:
        log.warning("arcgis layer enumeration failed %s: %s", url, e)
        with engine.begin() as conn:
            _mark_failed(conn, row_id, e, attempts, url)
        return
    with engine.begin() as conn:
        if not layers:
            _mark_skipped(
                conn, row_id, "webmap_only: ArcGIS service has no queryable layers"
            )
            return
        for layer in layers:
            _queue_layer(conn, row_id, layer)
        _mark_skipped(
            conn, row_id, f"{EXPANDED_PREFIX} {len(layers)} layer row(s) queued"
        )
    log.info("expanded arcgis service %s into %d layer row(s)", url, len(layers))


def _handle_arcgis(engine, s3, bucket, row_id, url, page_id, attempts):
    if not is_layer_url(url):
        _expand_service(engine, row_id, url, attempts)
        return

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".geojson")
    tmp.close()
    try:
        log.info("exporting arcgis layer %s", url)
        n = export_layer_geojson(url, tmp.name)
        size = os.path.getsize(tmp.name)
        h = hashlib.sha256()
        with open(tmp.name, "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                h.update(chunk)
        checksum = h.hexdigest()

        with engine.begin() as conn:
            existing = _existing_by_checksum(conn, checksum)
        if existing:
            storage_key = existing[0]
        else:
            storage_key = f"rocktalk/{page_id}/{checksum}/arcgis_layer.geojson"
            _upload(s3, bucket, storage_key, tmp.name)
            log.info(
                "uploaded s3://%s/%s (%d features, %d bytes)",
                bucket,
                storage_key,
                n,
                size,
            )
        s3_cache.put_file(bucket, storage_key, tmp.name, sha256=checksum)

        with engine.begin() as conn:
            _mark_downloaded(
                conn,
                row_id,
                storage_key=storage_key,
                checksum=checksum,
                size=size,
            )
    except NotALayerUrl:
        with engine.begin() as conn:
            _mark_skipped(conn, row_id, "not a layer URL after re-check")
    except Exception as e:
        log.warning("arcgis export failed %s: %s", url, e)
        with engine.begin() as conn:
            _mark_failed(conn, row_id, e, attempts, url)
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def process_one(engine, s3, bucket, publisher=None, url_regex=None, ngmdb_ids=None):
    with engine.begin() as conn:
        claim = _claim_next(conn, publisher, url_regex, ngmdb_ids)
    if not claim:
        return False

    row_id, url, page_id, attempts, file_type = claim

    if file_type == "arcgis_service":
        _handle_arcgis(engine, s3, bucket, row_id, url, page_id, attempts)
        return True

    try:
        log.info("downloading %s", url)
        path, checksum, size, disposition = _stream_to_temp(url)
        try:
            with engine.begin() as conn:
                existing = _existing_by_checksum(conn, checksum)
            if existing:
                storage_key = existing[0]
                log.info("dedup hit for %s -> %s", url, storage_key)
            else:
                basename = _pick_basename(url, file_type, disposition)
                storage_key = f"rocktalk/{page_id}/{checksum}/{basename}"
                _upload(s3, bucket, storage_key, path)
                log.info("uploaded s3://%s/%s (%d bytes)", bucket, storage_key, size)
            # The ingest that follows reads it from the cache, not back from S3.
            s3_cache.put_file(bucket, storage_key, path, sha256=checksum)
            with engine.begin() as conn:
                _mark_downloaded(
                    conn,
                    row_id,
                    storage_key=storage_key,
                    checksum=checksum,
                    size=size,
                )
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
    except TooLarge as e:
        log.info("deferred %s: %s", url, e)
        with engine.begin() as conn:
            _mark_deferred_large(conn, row_id, e)
        _record_remote_manifest(engine, row_id, url, file_type)
    except Exception as e:
        log.warning("failed %s: %s", url, e)
        with engine.begin() as conn:
            _mark_failed(conn, row_id, e, attempts, url)
    return True


def _human(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def _partial_name(basename: str) -> str:
    stem, dot, ext = basename.rpartition(".")
    return f"{stem}.partial.{ext}" if dot else f"{basename}.partial.zip"


def _disposition(url: str) -> str | None:
    """The server's Content-Disposition for ``url``, without the body (a
    DSpace bitstream URL ends in /content; the header names the file)."""
    try:
        r = session().head(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
        return r.headers.get("Content-Disposition")
    except Exception:
        return None


def _deferred_zips(conn, publisher=None, url_regex=None, ngmdb_ids=None):
    scope, params = "", {"publisher": publisher, "url_regex": url_regex}
    if ngmdb_ids:
        scope = RECORD_SCOPE_SQL
        params["seed_urls"] = seed_urls(ngmdb_ids)
    rows = conn.execute(
        text(f"""
        SELECT f.id, f.url, f.source_page_id, f.file_type
          FROM filereference f
         WHERE f.status = 'deferred_large'
           AND (CAST(:publisher AS TEXT) IS NULL OR EXISTS (
               SELECT 1 FROM page_filereference pf
                 JOIN link l ON l.destination_page_id = pf.page_id
                 JOIN dataset d ON d.source_page_id = l.source_page_id
                WHERE pf.filereference_id = f.id
                  AND d.publisher = CAST(:publisher AS TEXT)))
           AND (CAST(:url_regex AS TEXT) IS NULL OR f.url ~* CAST(:url_regex AS TEXT)){scope}
         ORDER BY f.created_at
        """),
        params,
    ).fetchall()
    return [r for r in rows if _looks_like_zip(r.url, r.file_type)]


def fetch_partial(engine, s3, bucket, row) -> bool:
    """Store a deferred zip without its bulk. True if the row is now
    'downloaded'; False if it stays deferred (the reason is logged)."""
    try:
        members = remote_zip.list_members(row.url, session())
    except Exception as e:
        log.info("no partial download of %s: %s", row.url, e)
        return False
    kept, left_out = remote_zip.without_bulk(members, PARTIAL_GROUP_BYTES)
    if not left_out:
        log.info("no partial download of %s: no member group over the limit", row.url)
        return False
    packed = sum(m.compressed_size for m in kept)
    if not kept or packed > MAX_DOWNLOAD_BYTES:
        log.info(
            "no partial download of %s: %s would remain, over MAX_DOWNLOAD_BYTES",
            row.url,
            _human(packed),
        )
        return False
    note = (
        f"{PARTIAL_PREFIX} {len(kept)} of {len(members)} members; left out "
        + ", ".join(
            f"{g or '(top level)'} ({_human(n)})"
            for g, n in sorted(left_out.items(), key=lambda kv: -kv[1])
        )
    )
    log.info("%s: %s", row.url, note)
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    tmp.close()
    try:
        remote_zip.repack_members(
            remote_zip.RangeFile(row.url, session()), {m.path for m in kept}, tmp.name
        )
        h = hashlib.sha256()
        with open(tmp.name, "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                h.update(chunk)
        checksum, size = h.hexdigest(), os.path.getsize(tmp.name)
        basename = _partial_name(
            _pick_basename(row.url, row.file_type, _disposition(row.url))
        )
        storage_key = f"rocktalk/{row.source_page_id}/{checksum}/{basename}"
        _upload(s3, bucket, storage_key, tmp.name)
        log.info("uploaded s3://%s/%s (%d bytes)", bucket, storage_key, size)
        s3_cache.put_file(bucket, storage_key, tmp.name, sha256=checksum)
        with engine.begin() as conn:
            _mark_downloaded(
                conn, row.id, storage_key=storage_key, checksum=checksum, size=size
            )
            conn.execute(
                text("UPDATE filereference SET last_error = :note WHERE id = :id"),
                {"id": row.id, "note": note[:4000]},
            )
        return True
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--publisher",
        metavar="NAME",
        help="only download files linked from this publisher's records "
        "(dataset.publisher, e.g. 'U.S. Geological Survey')",
    )
    ap.add_argument(
        "--url-regex",
        metavar="REGEX",
        help="only download files whose URL matches REGEX (case-insensitive)",
    )
    ap.add_argument(
        "--ngmdb-id",
        type=int,
        nargs="+",
        metavar="ID",
        help="only files linked from these NGMDB records",
    )
    ap.add_argument(
        "--partial-large",
        action="store_true",
        help="instead of the pending queue: store the deferred zips in scope "
        "without their bulk (needs --publisher, --url-regex or --ngmdb-id)",
    )
    args = ap.parse_args()
    if args.partial_large and not (args.publisher or args.url_regex or args.ngmdb_id):
        ap.error("--partial-large needs --publisher, --url-regex or --ngmdb-id")

    engine, s3, bucket = connect.engine_s3_bucket()

    if args.partial_large:
        with engine.connect() as conn:
            rows = _deferred_zips(conn, args.publisher, args.url_regex, args.ngmdb_id)
        done = sum(fetch_partial(engine, s3, bucket, r) for r in rows)
        log.info("done. deferred zips=%d stored in part=%d", len(rows), done)
        return

    processed = 0
    while process_one(
        engine,
        s3,
        bucket,
        publisher=args.publisher,
        url_regex=args.url_regex,
        ngmdb_ids=args.ngmdb_id,
    ):
        processed += 1
    log.info("done. processed=%d", processed)


if __name__ == "__main__":
    main()
