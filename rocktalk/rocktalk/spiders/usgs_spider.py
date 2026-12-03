import scrapy
from sqlalchemy import create_engine, text

from rocktalk.items import NgmdbItem
from rocktalk.parsers.ngmdb import extract_ngmdb_metadata


NGMDB_FACTPAGE_URL = "https://ngmdb.usgs.gov/Prodesc/proddesc_{ngmdb_id}.htm"


class UsgsSpider(scrapy.Spider):
    name = "usgs_spider"
    allowed_domains = ["ngmdb.usgs.gov"]

    def __init__(
        self, db_url=None, aws_profile=None, bucket_name=None, *args, **kwargs
    ):
        super().__init__(*args, **kwargs)
        self.db_url = db_url
        self.aws_profile = aws_profile
        self.bucket_name = bucket_name

    async def start(self):
        engine = create_engine(self.db_url)
        with engine.connect() as conn:
            result = conn.execute(text("SELECT ngmdb_id FROM ngmdb_item"))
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
