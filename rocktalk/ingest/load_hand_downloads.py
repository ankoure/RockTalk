"""Load files downloaded by hand (docs/hand_downloads.md).

links/hand_download_folders.py makes one folder per record under
downloads/<set>/<publisher>/<ngmdb_id>_<title>/. A person saves the record's
files there through a browser. This puts each file where download_worker.py
would have: the object in S3 under rocktalk/<page id>/<sha256>/<name>, and a
`downloaded` filereference row linked to the record's destination page, so
ingest_features.py and the description readers find it like any other file.

Which row a file gets, in this order:

1. a `skipped` row of the record whose URL ends in the file's name (a file
   the resolver listed but couldn't fetch, e.g. behind a login);
2. the blocked row whose NGMDB GeMS id is in the file's name
   (`X_GeMS.1653.zip` for `gems_download.pl?id=1653`); a GeMS file whose id
   is another record's is refused, as saved in the wrong folder;
3. the blocked page's one blocked row, when the folder brings one new data
   file (an NGMDB-hosted GeMS database: the row's URL is gems_download.pl,
   and the file is whatever zip the form hands out);
4. otherwise a new row on the record's blocked page, with the URL
   `<page url>#hand-download=<file name>` and resolver 'hand_download'.
   A WGNHS record has no file rows at all, so all of its files land here.

A record with two blocked pages (17 WGNHS records also link an NGMDB GeMS
database) is not guessed at: it is reported, and --page-url says which site
the folder's files came from.

A file whose bytes the record already has is left alone, so a re-run only
loads what is new. A file saved again under the same name with new bytes
replaces the row's object. Unfinished browser downloads, hidden files and
subfolders are passed over.

Nothing is written without --apply: the default prints the plan. Datasets
are not touched; the last lines print the ingest command for the records
that got data files.

Run from rocktalk/:
    uv run python ingest/load_hand_downloads.py ngmdb_gems             # plan only
    uv run python ingest/load_hand_downloads.py ngmdb_gems --apply
    uv run python ingest/load_hand_downloads.py wgnhs --ngmdb-id 49369 --apply
    uv run python ingest/load_hand_downloads.py misc --ngmdb-id 64 \\
        --page-url https://example.org/the/landing/page --apply
"""

import argparse
import dataclasses
import hashlib
import logging
import re
import shutil
import sys
import tempfile
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from sqlalchemy import text

if __package__ in (
    None,
    "",
):  # run as rocktalk/ingest/load_hand_downloads.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect
import s3_cache
from rocktalk.parsers.ngmdb import NGMDB_FACTPAGE_URL

log = logging.getLogger("load_hand_downloads")

DOWNLOADS = Path(__file__).resolve().parents[2] / "downloads"
RESOLVER = "hand_download"
FRAGMENT = "#hand-download="
# Read as documents by ingest_features (DOCUMENT_TYPES) or as page scans.
DOCUMENT_EXTS = {
    "pdf",
    "doc",
    "docx",
    "htm",
    "html",
    "txt",
    "jpg",
    "jpeg",
    "png",
    "tif",
    "tiff",
}
UNFINISHED_EXTS = {"crdownload", "part", "partial", "download", "tmp"}
# Reasons a resolver gives a row it listed but did not fetch.
BLOCKED_REASONS = ("blocked:", "login_required:")
_FOLDER_RE = re.compile(r"^(\d+)_")


class PlanError(Exception):
    """A record's files can't be placed without a decision from the user."""


@dataclasses.dataclass(frozen=True)
class HandFile:
    path: Path
    checksum: str
    size: int

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def ext(self) -> str:
        return self.path.suffix.lower().lstrip(".")

    @property
    def is_document(self) -> bool:
        return self.ext in DOCUMENT_EXTS


@dataclasses.dataclass(frozen=True)
class Action:
    kind: str  # 'update' an existing row, 'insert' a new one, or 'skip'
    file: HandFile
    page_id: str | None = None
    row_id: str | None = None
    url: str | None = None
    note: str = ""


def record_folders(set_dir: Path, ngmdb_ids=None) -> dict[int, Path]:
    """{ngmdb id: folder} for downloads/<set>/<publisher>/<id>_<title>/."""
    out: dict[int, Path] = {}
    for folder in sorted(set_dir.glob("*/*")):
        m = _FOLDER_RE.match(folder.name)
        if not (folder.is_dir() and m):
            continue
        ngmdb_id = int(m.group(1))
        if ngmdb_ids and ngmdb_id not in ngmdb_ids:
            continue
        if ngmdb_id in out:
            raise PlanError(
                f"record {ngmdb_id} has two folders: {out[ngmdb_id]}, {folder}"
            )
        out[ngmdb_id] = folder
    return out


def folder_files(folder: Path) -> list[Path]:
    """The finished downloads in a record's folder."""
    files = []
    for p in sorted(folder.iterdir()):
        ext = p.suffix.lower().lstrip(".")
        if p.is_dir():
            log.warning("passing over subfolder %s (save archives as downloaded)", p)
        elif p.name.startswith(".") or ext in UNFINISHED_EXTS or p.stat().st_size == 0:
            log.warning("passing over %s (hidden, unfinished or empty)", p)
        else:
            files.append(p)
    return files


def hand_file(path: Path) -> HandFile:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return HandFile(path, h.hexdigest(), path.stat().st_size)


def _url_name(url: str) -> str:
    if FRAGMENT in url:
        return unquote(url.split(FRAGMENT, 1)[1]).lower()
    return unquote(Path(urlparse(url).path).name).lower()


def _url_gems_id(url: str) -> str | None:
    """id= of an NGMDB gems_download.pl URL."""
    if "/ngm-bin/gems_download.pl" not in url:
        return None
    return (parse_qs(urlparse(url).query).get("id") or [None])[0]


def _file_gems_id(name: str) -> str | None:
    """The download id NGMDB puts in a GeMS file's name: X_GeMS.1653.zip.
    A browser's "X_GeMS.1653 (1).zip" for a second save reads the same."""
    m = re.search(r"\.(\d+)(?: \(\d+\))?\.zip$", name, re.I)
    return m.group(1) if m else None


def _is_blocked_row(row) -> bool:
    return row["status"] == "skipped" and (row["last_error"] or "").startswith(
        BLOCKED_REASONS
    )


def _target_page(pages, page_url, taken=()):
    """The destination page new rows hang off. A page whose blocked rows all
    got their file (``taken``) is no longer a candidate: an NGMDB GeMS page
    hands out one database, so what is left came from the other site."""
    if page_url:
        for p in pages:
            if p["url"] == page_url:
                return p
        raise PlanError(
            f"--page-url {page_url} is not one of the record's links: "
            + ", ".join(p["url"] for p in pages)
        )
    if not pages:
        raise PlanError("the record's fact page has no links to hang a file on")
    blocked = [
        p
        for p in pages
        if p["resolve_status"] not in (None, "resolved")
        or any(_is_blocked_row(r) and r["id"] not in taken for r in p["rows"])
    ]
    if len(blocked) == 1:
        return blocked[0]
    if len(pages) == 1:
        return pages[0]
    raise PlanError(
        "can't tell which link the files came from; pass --page-url with one of: "
        + ", ".join(p["url"] for p in (blocked or pages))
    )


def plan_record(files: list[HandFile], pages: list[dict], page_url: str | None = None):
    """Actions for one record's files. ``pages`` are the record's destination
    pages: {id, url, resolve_status, rows: [{id, url, status, checksum,
    last_error}]}. Raises PlanError when a file can't be placed."""
    rows = [(p, r) for p in pages for r in p["rows"]]
    have = {r["checksum"] for _, r in rows if r["status"] == "downloaded"}
    actions, new, taken = [], [], set()
    for f in files:
        if f.checksum in have:
            actions.append(Action("skip", f, note="already loaded"))
        else:
            new.append(f)

    # 1. A row that names the file: one the resolver listed, or an earlier
    #    hand download of the same name (now with different bytes).
    unplaced = []
    for f in new:
        named = [
            (p, r)
            for p, r in rows
            if r["id"] not in taken
            and _url_name(r["url"]) == f.name.lower()
            and (r["status"] == "skipped" or FRAGMENT in r["url"])
        ]
        if len(named) == 1:
            p, r = named[0]
            taken.add(r["id"])
            actions.append(
                Action("update", f, p["id"], r["id"], r["url"], "row names the file")
            )
        else:
            unplaced.append(f)

    # 1b. NGMDB names a GeMS download "<name>_GeMS.<id>.zip", and <id> is the
    #     id= of the record's gems_download.pl link.
    for f in list(unplaced):
        named = [
            (p, r)
            for p, r in rows
            if r["id"] not in taken
            and _is_blocked_row(r)
            and _file_gems_id(f.name)
            and _url_gems_id(r["url"]) == _file_gems_id(f.name)
        ]
        if len(named) == 1:
            p, r = named[0]
            taken.add(r["id"])
            unplaced.remove(f)
            actions.append(
                Action("update", f, p["id"], r["id"], r["url"], "GeMS id matches")
            )

    if not unplaced:
        return actions
    # The rest came from one page: the one named, or the record's one blocked
    # page. A record can have two (17 WGNHS records also link an NGMDB GeMS
    # database), and then only the user knows which site the files are from.
    page = _target_page(pages, page_url, taken)

    # 2. That page's one blocked row and one new data file: the row's download.
    blocked = [r for r in page["rows"] if _is_blocked_row(r) and r["id"] not in taken]
    data = [f for f in unplaced if not f.is_document]
    if len(blocked) == 1 and len(data) == 1:
        (r,) = blocked
        ours, theirs = _url_gems_id(r["url"]), _file_gems_id(data[0].name)
        if ours and theirs and ours != theirs:
            raise PlanError(
                f"{data[0].name} is NGMDB GeMS download {theirs}, but this record's"
                f" is {ours}: saved in the wrong folder?"
            )
        unplaced.remove(data[0])
        actions.append(
            Action("update", data[0], page["id"], r["id"], r["url"], "the blocked row")
        )

    # 3. New rows on that page.
    for f in unplaced:
        url = page["url"] + FRAGMENT + quote(f.name)
        actions.append(Action("insert", f, page["id"], None, url, "new row"))
    return actions


RECORD_SQL = """
    SELECT p.id AS page_id, p.url AS page_url, p.resolve_status,
           fr.id AS row_id, fr.url, fr.status, fr.checksum, fr.last_error
      FROM page s
      JOIN link l ON l.source_page_id = s.id
      JOIN page p ON p.id = l.destination_page_id
      LEFT JOIN page_filereference pf ON pf.page_id = p.id
      LEFT JOIN filereference fr ON fr.id = pf.filereference_id
     WHERE s.url = :seed
     ORDER BY p.url, fr.url
"""


def record_pages(conn, ngmdb_id: int) -> list[dict]:
    pages: dict[str, dict] = {}
    seed = NGMDB_FACTPAGE_URL.format(ngmdb_id=ngmdb_id)
    for r in conn.execute(text(RECORD_SQL), {"seed": seed}).mappings():
        page = pages.setdefault(
            str(r["page_id"]),
            {
                "id": str(r["page_id"]),
                "url": r["page_url"],
                "resolve_status": r["resolve_status"],
                "rows": [],
            },
        )
        if r["row_id"] is not None:
            page["rows"].append(
                {
                    "id": str(r["row_id"]),
                    "url": r["url"],
                    "status": r["status"],
                    "checksum": r["checksum"],
                    "last_error": r["last_error"],
                }
            )
    return list(pages.values())


def _storage_key(conn, s3, bucket, action: Action) -> str:
    """The file's S3 key, uploading it unless the bucket has these bytes."""
    f = action.file
    existing = conn.execute(
        text(
            "SELECT storage_key FROM filereference"
            " WHERE checksum = :c AND storage_key IS NOT NULL LIMIT 1"
        ),
        {"c": f.checksum},
    ).scalar()
    if existing:
        log.info("dedup hit for %s -> %s", f.name, existing)
        key = existing
    else:
        key = f"rocktalk/{action.page_id}/{f.checksum}/{f.name[:255]}"
        s3.upload_file(str(f.path), bucket, key)
        log.info("uploaded s3://%s/%s (%d bytes)", bucket, key, f.size)
    # The ingest that follows reads it from the cache, not back from S3.
    # put_file links its source into the cache and makes it read-only, so it
    # gets a copy and the user's file is left as it was.
    with tempfile.TemporaryDirectory() as tmp:
        copy = shutil.copy(f.path, Path(tmp) / "f")
        s3_cache.put_file(bucket, key, copy, sha256=f.checksum)
    return key


def apply_action(conn, s3, bucket, action: Action, today: date) -> None:
    f = action.file
    params = {
        "key": _storage_key(conn, s3, bucket, action),
        "checksum": f.checksum,
        "size": f.size,
        "ts": datetime.now(timezone.utc),
        "file_type": f.ext or None,
        "note": f"hand_download: saved through a browser, loaded {today.isoformat()}",
    }
    if action.kind == "update":
        conn.execute(
            text("""
                UPDATE filereference
                   SET status = 'downloaded', storage_key = :key, checksum = :checksum,
                       file_size = :size, downloaded_at = :ts, file_type = :file_type,
                       last_error = :note, failure_status = NULL
                 WHERE id = :id
            """),
            {**params, "id": action.row_id},
        )
        return
    row_id = str(uuid.uuid4())
    conn.execute(
        text("""
            INSERT INTO filereference
                (id, url, source_page_id, file_type, resolver, status, storage_key,
                 checksum, file_size, downloaded_at, last_error)
            VALUES
                (:id, :url, :page_id, :file_type, :resolver, 'downloaded', :key,
                 :checksum, :size, :ts, :note)
        """),
        {
            **params,
            "id": row_id,
            "url": action.url,
            "page_id": action.page_id,
            "resolver": RESOLVER,
        },
    )
    conn.execute(
        text(
            "INSERT INTO page_filereference (page_id, filereference_id) VALUES (:p, :f)"
        ),
        {"p": action.page_id, "f": row_id},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("set", help="folder name under downloads/, e.g. ngmdb_gems")
    parser.add_argument("--ngmdb-id", type=int, nargs="+", help="only these records")
    parser.add_argument(
        "--page-url",
        help="with one --ngmdb-id: the link the files came from, when the record has several",
    )
    parser.add_argument(
        "--apply", action="store_true", help="upload and write the rows"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.page_url and len(args.ngmdb_id or []) != 1:
        parser.error("--page-url needs exactly one --ngmdb-id")

    set_dir = DOWNLOADS / args.set
    if not set_dir.is_dir():
        raise SystemExit(f"no folder {set_dir}")
    try:
        folders = record_folders(set_dir, args.ngmdb_id)
    except PlanError as e:
        raise SystemExit(str(e))
    missing = set(args.ngmdb_id or []) - set(folders)
    if missing:
        raise SystemExit(f"no folder in {set_dir} for record(s) {sorted(missing)}")

    if args.apply:
        engine, s3, bucket = connect.engine_s3_bucket()
    else:
        engine, s3, bucket = connect.engine(), None, None

    today = date.today()
    counts = {"update": 0, "insert": 0, "skip": 0}
    with_data, problems, empty = [], [], 0
    for ngmdb_id, folder in folders.items():
        paths = folder_files(folder)
        if not paths:
            empty += 1
            continue
        files = [hand_file(p) for p in paths]
        with engine.connect() as conn:
            pages = record_pages(conn, ngmdb_id)
        try:
            actions = plan_record(files, pages, args.page_url)
        except PlanError as e:
            problems.append(f"{ngmdb_id}: {e}")
            continue
        for a in actions:
            counts[a.kind] += 1
            print(f"{ngmdb_id}  {a.kind:6}  {a.file.name}  ({a.note})  {a.url or ''}")
            if args.apply and a.kind != "skip":
                # One transaction per file: a row never points at a key that
                # wasn't uploaded, and a failure leaves the earlier files loaded.
                with engine.begin() as conn:
                    apply_action(conn, s3, bucket, a, today)
        if any(a.kind != "skip" and not a.file.is_document for a in actions):
            with_data.append(ngmdb_id)

    verb = "loaded" if args.apply else "would load"
    print(
        f"\n{verb}: {counts['update']} into existing rows, {counts['insert']} as new rows;"
        f" {counts['skip']} already loaded; {empty} of {len(folders)} folders empty"
    )
    for p in problems:
        print(f"NOT PLACED  {p}")
    if not args.apply and (counts["update"] or counts["insert"]):
        print("nothing written; re-run with --apply")
    if with_data:
        ids = " ".join(str(i) for i in with_data)
        with engine.connect() as conn:
            dataset_ids = conn.execute(
                text(
                    "SELECT id FROM dataset WHERE source_layer IS NULL"
                    " AND source_url = ANY(:seeds) ORDER BY source_url"
                ),
                {"seeds": [NGMDB_FACTPAGE_URL.format(ngmdb_id=i) for i in with_data]},
            ).scalars()
            dataset_ids = " ".join(str(d) for d in dataset_ids)
        print(
            "\nnext, for the records with data files:\n"
            f"  uv run python ingest/ingest_features.py --reingest --dataset-id {dataset_ids}\n"
            f"  uv run python links/triage_status.py rollup\n"
            f"  (records: {ids})"
        )
    if problems:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
