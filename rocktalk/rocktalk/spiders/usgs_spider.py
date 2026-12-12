import scrapy
from sqlalchemy import create_engine, text

from rocktalk.items import NgmdbItem
from rocktalk.parsers.ngmdb import NGMDB_FACTPAGE_URL, extract_ngmdb_metadata


# Every catalog entry, or only those whose fact page was never crawled: the
# ones with no seed page yet (after seed_ngmdb_items.py adds entries).
ALL_ITEMS_SQL = "SELECT ngmdb_id FROM ngmdb_item ORDER BY ngmdb_id"
NEW_ITEMS_SQL = """
SELECT i.ngmdb_id
  FROM ngmdb_item i
 WHERE NOT EXISTS (
       SELECT 1 FROM page p
        WHERE p.is_seed
          AND p.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm')
 ORDER BY i.ngmdb_id
"""


def items_sql(new_only: bool) -> str:
    return NEW_ITEMS_SQL if new_only else ALL_ITEMS_SQL


class UsgsSpider(scrapy.Spider):
    name = "usgs_spider"
    allowed_domains = ["ngmdb.usgs.gov"]

    def __init__(
        self,
        db_url=None,
        aws_profile=None,
        bucket_name=None,
        new_only=False,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.db_url = db_url
        self.aws_profile = aws_profile
        self.bucket_name = bucket_name
        self.new_only = new_only

    async def start(self):
        engine = create_engine(self.db_url)
        with engine.connect() as conn:
            result = conn.execute(text(items_sql(self.new_only)))
            for (ngmdb_id,) in result:
                yield scrapy.Request(
                    url=NGMDB_FACTPAGE_URL.format(ngmdb_id=ngmdb_id),
                    callback=self.parse,
                    meta={"ngmdb_id": ngmdb_id},
                )

    def parse(self, response):
        metadata = extract_ngmdb_metadata(response.text)
        metadata["source_url"] = response.url
        metadata["ngmdb_id"] = response.meta.get("ngmdb_id")
        yield NgmdbItem(**metadata)
