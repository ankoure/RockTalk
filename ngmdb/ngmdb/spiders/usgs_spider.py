import scrapy
from ngmdb.items import NgmdbItem
import boto3
import re
from ngmdb.parsers.ngmdb import extract_ngmdb_metadata
from sqlalchemy import create_engine, text
import uuid

class UsgsSpider(scrapy.Spider):
    name = "usgs_spider"
    allowed_domains = []  # Leave this empty since we are working locally
    # "ngmdb.usgs.gov"

    def __init__(self, db_url=None, aws_profile=None,bucket_name=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.db_url = db_url
        self.conn = None
        self.aws_profile = aws_profile
        self.bucket_name = bucket_name

    async def start(self):
        self.engine = create_engine(self.db_url)
        with self.engine.connect() as conn:
            result = conn.execute(text("SELECT ngmdb_id FROM ngmdb_item"))
            # https://ngmdb.usgs.gov/Prodesc/proddesc_{ngmdb_id}.htm
            for ngmdb_id in result:
                yield scrapy.Request(
                    url=f"http://127.0.0.1:5500/ngmdb/ngmdb/html/{ngmdb_id[0]}.htm",
                    callback=self.parse,
                    meta={"ngmdb_id": ngmdb_id[0]}
                )

    def parse(self, response):
        html_content = response.text
        metadata = extract_ngmdb_metadata(html_content)
        url = response.request.url
        match = re.search(r"(\d+)(?=\.htm)", url)
        if match:
            metadata["url"] = match.group(1)
        else:
            metadata["url"] = None


        # session = boto3.Session(profile_name=self.aws_profile)
        # s3 = session.client("s3")
        # crawl_uuid = uuid.uuid4()
        # ngmdb_id = response.meta['ngmdb_id']
        # key = f"raw_html/{ngmdb_id}/{crawl_uuid}.html"
        # s3.put_object(
        #     Bucket=self.bucket_name,
        #     Key=key,
        #     Body=response.text.encode("utf-8"),
        #     ContentType="text/html"
        # )

        yield NgmdbItem(**metadata)
