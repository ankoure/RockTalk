"""Downloader worker.

Polls `filereference` for rows with status='pending', streams each URL
to a temp file, computes SHA-256, uploads to S3, and flips the row to
status='downloaded' (or 'failed'). Dedupes by checksum: if two URLs
produce identical bytes, both rows point at the same S3 object.

ArcGIS service rows are deferred until a dedicated downloader branch
lands — see plan step 8.

Files larger than MAX_DOWNLOAD_BYTES (env, default 2 GiB) are parked
with status='deferred_large' instead of being downloaded; the check
uses Content-Length up front and the running byte count otherwise.
"""

import hashlib
import logging
import os
import tempfile
from datetime import datetime, timezone
from urllib.parse import urlparse

import boto3
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from ngmdb.arcgis_export import NotALayerUrl, export_layer_geojson, is_layer_url
from ngmdb.resolvers.http import session
from ngmdb.resolvers.sniff import filename_from_disposition


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("download_worker")


CHUNK = 1024 * 1024
REQUEST_TIMEOUT = (15, 120)  # (connect, read) seconds
MAX_ATTEMPTS = 3
MAX_DOWNLOAD_BYTES = int(os.getenv("MAX_DOWNLOAD_BYTES") or 2 * 1024**3)


class TooLarge(Exception):
    def __init__(self, size, known):
        self.size = size
        self.known = known  # True if size came from Content-Length
        qual = "" if known else "more than "
        super().__init__(f"{qual}{size} bytes exceeds MAX_DOWNLOAD_BYTES={MAX_DOWNLOAD_BYTES}")


def _pick_basename(url: str, disposition_name=None) -> str:
    # Extensionless endpoints (DSpace .../content, FileDirector.asp)
    # carry the real filename in Content-Disposition.
    name = disposition_name or os.path.basename(urlparse(url).path) or "download.bin"
    return name[:255]


def _stream_to_temp(url: str):
    """Download to a temp file; return (path, sha256, size, filename).

    filename is from Content-Disposition, or None. Raises TooLarge.
    """
    h = hashlib.sha256()
    size = 0
    tmp = tempfile.NamedTemporaryFile(delete=False)
    try:
        with session().get(url, stream=True, timeout=REQUEST_TIMEOUT, allow_redirects=True) as r:
            r.raise_for_status()
            length = r.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > MAX_DOWNLOAD_BYTES:
                raise TooLarge(int(length), known=True)
            filename = filename_from_disposition(r.headers.get("Content-Disposition"))
            for chunk in r.iter_content(chunk_size=CHUNK):
                if not chunk:
                    continue
                tmp.write(chunk)
                h.update(chunk)
                size += len(chunk)
                if size > MAX_DOWNLOAD_BYTES:
                    raise TooLarge(size, known=False)
        tmp.close()
        return tmp.name, h.hexdigest(), size, filename
    except Exception:
        tmp.close()
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        raise


def _upload(s3, bucket, key, path):
    s3.upload_file(path, bucket, key)


def _claim_next(conn):
    row = conn.execute(
        text("""
            UPDATE filereference
               SET status = 'downloading',
                   attempts = attempts + 1
             WHERE id = (
                 SELECT id FROM filereference
                  WHERE status = 'pending'
                  ORDER BY created_at
                  FOR UPDATE SKIP LOCKED
                  LIMIT 1
             )
         RETURNING id, url, source_page_id, attempts, file_type
        """)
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


def _mark_failed(conn, row_id, err, attempts):
    final = attempts >= MAX_ATTEMPTS
    conn.execute(
        text("""
            UPDATE filereference
               SET status = :status,
                   last_error = :err
             WHERE id = :id
        """),
        {
            "id": row_id,
            "status": "failed" if final else "pending",
            "err": str(err)[:4000],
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
        {"id": row_id, "size": err.size if err.known else None, "err": str(err)},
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


def _handle_arcgis(engine, s3, bucket, row_id, url, page_id, attempts):
    if not is_layer_url(url):
        # Service-level URLs (no layer id) need per-layer enumeration
        # that hasn't been implemented yet. Mark skipped so they don't
        # churn through retries.
        with engine.begin() as conn:
            _mark_skipped(conn, row_id, "service-level ArcGIS URL; layer enumeration not implemented")
        log.info("skipped arcgis service-level %s", url)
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
            storage_key = f"ngmdb/{page_id}/{checksum}/arcgis_layer.geojson"
            _upload(s3, bucket, storage_key, tmp.name)
            log.info("uploaded s3://%s/%s (%d features, %d bytes)", bucket, storage_key, n, size)

        with engine.begin() as conn:
            _mark_downloaded(
                conn, row_id,
                storage_key=storage_key, checksum=checksum, size=size,
            )
    except NotALayerUrl:
        with engine.begin() as conn:
            _mark_skipped(conn, row_id, "not a layer URL after re-check")
    except Exception as e:
        log.warning("arcgis export failed %s: %s", url, e)
        with engine.begin() as conn:
            _mark_failed(conn, row_id, e, attempts)
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def process_one(engine, s3, bucket):
    with engine.begin() as conn:
        claim = _claim_next(conn)
    if not claim:
        return False

    row_id, url, page_id, attempts, file_type = claim

    if file_type == "arcgis_service":
        _handle_arcgis(engine, s3, bucket, row_id, url, page_id, attempts)
        return True

    try:
        log.info("downloading %s", url)
        path, checksum, size, filename = _stream_to_temp(url)
        try:
            with engine.begin() as conn:
                existing = _existing_by_checksum(conn, checksum)
            if existing:
                storage_key = existing[0]
                log.info("dedup hit for %s -> %s", url, storage_key)
            else:
                basename = _pick_basename(url, filename)
                storage_key = f"ngmdb/{page_id}/{checksum}/{basename}"
                _upload(s3, bucket, storage_key, path)
                log.info("uploaded s3://%s/%s (%d bytes)", bucket, storage_key, size)
            with engine.begin() as conn:
                _mark_downloaded(
                    conn, row_id,
                    storage_key=storage_key, checksum=checksum, size=size,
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
    except Exception as e:
        log.warning("failed %s: %s", url, e)
        with engine.begin() as conn:
            _mark_failed(conn, row_id, e, attempts)
    return True


def main():
    connection = os.getenv("CONNECTION_STRING")
    bucket = os.getenv("BUCKET_NAME")
    profile = os.getenv("AWS_PROFILE")
    if not (connection and bucket):
        raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")

    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    s3 = session.client("s3")
    engine = create_engine(connection)

    processed = 0
    while process_one(engine, s3, bucket):
        processed += 1
    log.info("done. processed=%d", processed)


if __name__ == "__main__":
    main()
