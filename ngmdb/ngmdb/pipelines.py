# Define your item pipelines here
#
# Don't forget to add your pipeline to the ITEM_PIPELINES setting
# See: https://docs.scrapy.org/en/latest/topics/item-pipeline.html


# useful for handling different item types with a single interface
from itemadapter import ItemAdapter
import re
import uuid
from datetime import datetime
from sqlalchemy import create_engine, text


class NgmdbPipeline:
    def process_item(self, item, spider):
        # Log missing downloads
        if not item.get("has_download"):
            spider.logger.info(f"No data available for {item['publication_url']}")

        # Save or process the item as needed
        return item


class SaveFilesPipeline:
    def __init__(self, db_uri, crawl_uuid):
        self.db_uri = db_uri
        self.crawl_uuid = crawl_uuid

    @classmethod
    def from_crawler(cls, crawler):
        return cls(
            db_uri=crawler.settings.get("DATABASE_URL"),
            crawl_uuid=crawler.settings.get("CRAWL_RUN_ID")
        )

    def open_spider(self, spider):
        try:
            self.engine = create_engine(self.db_uri)
            spider.logger.info("[PIPELINE] DB connection opened")
        except Exception as e:
            spider.logger.info(f"[PIPELINE ERROR] {e}")

    def process_item(self, item, spider):
        # Assume item["files"] is a list of dicts
        page_id = item.get("url")
        with self.engine.begin() as conn:
            for file_obj in item.get("external_links", []):
                link_url = file_obj.get("url")
                isFile = None
                file_type = None

                file_endings = ('.pdf', '.zip', '.tif', '.shp')
                matched_ending = next((fe for fe in file_endings if link_url.lower().endswith(fe)), None)
                if matched_ending:
                    isFile = True
                    file_type = matched_ending[1:]

                if "gems_download" in link_url:
                    isFile = True
                    file_type = "GeMS Geodatabase"

                try:
                    stmt = text("""
                        INSERT INTO ngmdb_item_xlink (xlink_uuid, ngmdb_item_fk, link_url, link_label, crawl_uuid, is_file, file_type)
                        VALUES (:id, :page_id, :url, :link_label, :crawl_uuid, :is_file, :file_type)
                    """)
                    conn.execute(stmt, {
                        "id": str(uuid.uuid4()),
                        "page_id": int(page_id),
                        "url": file_obj.get("url"),
                        "link_label": file_obj.get("label"),
                        "crawl_uuid": self.crawl_uuid,
                        "is_file": isFile,
                        "file_type": file_type
                    })
                    spider.logger.info(f"[PIPELINE] Inserted: {page_id}")
                except Exception as e:
                    spider.logger.info(f"[PIPELINE ERROR] Insert failed for {page_id}: {e}")

        return item
