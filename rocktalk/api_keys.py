"""Create, list and revoke API keys for the bbox report API.

The API wants a key in the X-API-Key header on every data endpoint
(rocktalk/api/auth.py). Keys are stored as SHA-256 hashes in ``api_key``
(migration 016): ``create`` prints the key once, and it can't be recovered
after that. A revoked key stops working within a minute, because the API
caches each key check for 60 s.

Run with the admin CONNECTION_STRING; the deployed API's rocktalk_api role is
read-only.

    uv run python rocktalk/api_keys.py create "laptop"
    uv run python rocktalk/api_keys.py list
    uv run python rocktalk/api_keys.py revoke rt_AbC123   # prefix from `list`, or the id
"""

from __future__ import annotations

import argparse
import os

from sqlalchemy import Connection, text

from api.auth import API_KEY_HEADER, SHOWN_PREFIX_LEN, hash_key, new_key


def create(conn: Connection, name: str) -> str:
    """Store a new key for ``name`` and return it."""
    key = new_key()
    conn.execute(text("INSERT INTO api_key (name, key_prefix, key_hash) "
                      "VALUES (:name, :prefix, :hash)"),
                 {"name": name, "prefix": key[:SHOWN_PREFIX_LEN], "hash": hash_key(key)})
    return key


def list_keys(conn: Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(text(
        "SELECT id::text AS id, key_prefix, name, created_at, revoked_at "
        "FROM api_key ORDER BY created_at")).mappings()]


def revoke(conn: Connection, ref: str) -> list[str]:
    """Revoke the active key whose prefix or id is ``ref``, if exactly one
    matches. Returns the ids of the active keys that matched."""
    ids = conn.execute(text(
        "SELECT id::text FROM api_key "
        "WHERE revoked_at IS NULL AND (key_prefix = :ref OR id::text = :ref)"),
        {"ref": ref}).scalars().all()
    if len(ids) == 1:
        conn.execute(text("UPDATE api_key SET revoked_at = NOW() WHERE id = CAST(:id AS uuid)"),
                     {"id": ids[0]})
    return list(ids)


def main(argv=None):
    from dotenv import load_dotenv
    from sqlalchemy import create_engine
    load_dotenv()

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("create", help="create a key and print it (once)")
    p.add_argument("name", help="who or what the key is for")
    sub.add_parser("list", help="list keys, revoked ones included")
    p = sub.add_parser("revoke", help="revoke a key")
    p.add_argument("ref", help="the key's prefix (from `list`) or its id")
    args = ap.parse_args(argv)

    connection = os.getenv("CONNECTION_STRING")
    if not connection:
        raise SystemExit("CONNECTION_STRING env var is required")
    engine = create_engine(connection)

    with engine.begin() as conn:
        if args.cmd == "create":
            key = create(conn, args.name)
            print(key)
            print(f"\nThis is the only time the key is shown. Send it as the "
                  f"{API_KEY_HEADER} header.")
        elif args.cmd == "list":
            for k in list_keys(conn):
                state = f"revoked {k['revoked_at']:%Y-%m-%d}" if k["revoked_at"] else "active"
                print(f"{k['key_prefix']:<12} {k['created_at']:%Y-%m-%d}  {state:<18}  "
                      f"{k['name']}  ({k['id']})")
        else:
            ids = revoke(conn, args.ref)
            if not ids:
                raise SystemExit(f"no active key with prefix or id {args.ref!r}")
            if len(ids) > 1:
                raise SystemExit(f"{len(ids)} active keys have prefix {args.ref!r}; "
                                 f"revoke by id: {', '.join(ids)}")
            print(f"revoked {ids[0]}. The API stops accepting it within a minute.")


if __name__ == "__main__":
    main()
