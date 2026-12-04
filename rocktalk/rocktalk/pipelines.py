"""Item pipelines that persist crawled NGMDB pages to the real schema.

Tables written to (all defined in schema.sql):
    page, metadata, link, filereference

Unresolved outbound links are stored as shell Page rows + a Link edge so
that the resolver stage can later pick them up and promote them to
FileReference rows.
"""

import uuid

from itemadapter import ItemAdapter
from sqlalchemy import create_engine, text


# Metadata keys written to the `metadata` table, pulled straight from the
# parsed NgmdbItem fields. Extend this list when the parser learns new
# fields.
_METADATA_FIELDS = (
    "title",
    "authors",
    "publisher",
    "series",
    "publication_date",
    "map_scale",
    "cross_section",
)


class NgmdbDbPipeline:
    def __init__(self, db_uri, crawl_run_id):
        self.db_uri = db_uri
        self.crawl_run_id = crawl_run_id

    @classmethod
    def from_crawler(cls, crawler):
        return cls(
            db_uri=crawler.settings.get("DATABASE_URL"),
            crawl_run_id=crawler.settings.get("CRAWL_RUN_ID"),
        )

    def open_spider(self, spider):
        self.engine = create_engine(self.db_uri)
        spider.logger.info("[PIPELINE] DB connection opened")

    def process_item(self, item, spider):
        adapter = ItemAdapter(item)
        source_url = adapter.get("source_url") or adapter.get("url")
        if not source_url:
            spider.logger.warning("[PIPELINE] item has no source_url, skipping")
            return item

        title = adapter.get("title")

        with self.engine.begin() as conn:
            page_id = upsert_page(
                conn,
                url=source_url,
                title=title,
                crawl_run_id=self.crawl_run_id,
                is_seed=True,
            )

            for field in _METADATA_FIELDS:
                value = adapter.get(field)
                if value is None:
                    continue
                if isinstance(value, list):
                    value = ", ".join(str(v) for v in value)
                _upsert_metadata(conn, page_id, field, str(value))

            for link_obj in adapter.get("external_links") or []:
                link_url = link_obj.get("url")
                if not link_url:
                    continue
                dest_id = upsert_page(
                    conn,
                    url=link_url,
                    title=None,
                    crawl_run_id=self.crawl_run_id,
                    is_seed=False,
                )
                upsert_link(
                    conn,
                    source_page_id=page_id,
                    destination_page_id=dest_id,
                    anchor_text=link_obj.get("label"),
                )

        return item


def upsert_page(
    conn, *, url, title=None, crawl_run_id=None, is_seed=False, keep_title=False
):
    """Insert or update the page for ``url``; its id.

    On conflict a new title replaces the stored one. With ``keep_title`` a
    stored title is kept and the new one only fills a gap: the link scripts'
    catalog titles (a filename, a listing entry) shouldn't overwrite what the
    crawl or a resolver wrote.
    """
    merged = (
        "page.title, EXCLUDED.title" if keep_title else "EXCLUDED.title, page.title"
    )
    row = conn.execute(
        text(f"""
            INSERT INTO page (id, url, title, crawl_run_id, is_seed)
            VALUES (:id, :url, :title, :crawl_run_id, :is_seed)
            ON CONFLICT (url) DO UPDATE
                SET title = COALESCE({merged}),
                    updated_at = NOW()
            RETURNING id
        """),
        {
            "id": str(uuid.uuid4()),
            "url": url,
            "title": title,
            "crawl_run_id": crawl_run_id,
            "is_seed": is_seed,
        },
    ).fetchone()
    return row[0]


def _upsert_metadata(conn, page_id, key, value):
    conn.execute(
        text("""
            INSERT INTO metadata (id, page_id, key, value)
            VALUES (:id, :page_id, :key, :value)
            ON CONFLICT (page_id, key) DO UPDATE
                SET value = EXCLUDED.value
        """),
        {
            "id": str(uuid.uuid4()),
            "page_id": page_id,
            "key": key,
            "value": value,
        },
    )


def upsert_link(conn, *, source_page_id, destination_page_id, anchor_text):
    """Link two pages, once. The anchor is cut to 512 characters; "" is stored as NULL."""
    conn.execute(
        text("""
            INSERT INTO link (id, source_page_id, destination_page_id, anchor_text)
            VALUES (:id, :src, :dst, :anchor)
            ON CONFLICT (source_page_id, destination_page_id) DO NOTHING
        """),
        {
            "id": str(uuid.uuid4()),
            "src": source_page_id,
            "dst": destination_page_id,
            "anchor": (anchor_text or "")[:512] or None,
        },
    )
