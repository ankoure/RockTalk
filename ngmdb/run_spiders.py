from scrapy.utils.project import get_project_settings
from scrapy.crawler import CrawlerProcess
from ngmdb.spiders.usgs_spider import UsgsSpider
from sqlalchemy import create_engine, text
import datetime
import uuid
from dotenv import load_dotenv
import os
load_dotenv()

# CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
# CREATE TABLE CrawlRun (
#     id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
#     start_time TIMESTAMP DEFAULT NOW(),
#     end_time TIMESTAMP NULL,
#     status VARCHAR(20) NOT NULL CHECK (status IN ('pending', 'running', 'completed', 'failed')),
#     created_at TIMESTAMP DEFAULT NOW()
# );

connection = os.getenv("CONNECTION_STRING")
aws_profile = os.getenv("AWS_PROFILE")
bucket_name = os.getenv("BUCKET_NAME")


engine = create_engine(connection)
conn = engine.connect()
print("Database connected successfully")  # TODO: Set this up to log instead

# conn.execute(text("INSERT INTO CrawlRun (status) VALUES ('running')"))

# Generate UUID and current timestamp
record_id = str(uuid.uuid4())
created_at = datetime.datetime.now(datetime.timezone.utc)

# Define SQL INSERT using SQLAlchemy's text()
stmt = text("""
    INSERT INTO crawl_metadata (crawl_uuid, start_timestamp, scope)
    VALUES (:crawl_uuid, :start_timestamp, :scope)
""")

# Execute with parameters
with engine.begin() as conn:
    conn.execute(stmt, {
        "crawl_uuid": record_id,
        "start_timestamp": created_at,
        "scope": "USGS"
    })

settings = get_project_settings().copy()
settings.set("ITEM_PIPELINES", {
    "ngmdb.pipelines.SaveFilesPipeline": 300
})
settings.set("DATABASE_URL", connection)
settings.set("CRAWL_RUN_ID", record_id)
process = CrawlerProcess(settings=settings)

# Run initial crawl
process.crawl(UsgsSpider, db_url=connection, aws_profile=aws_profile, bucket_name=bucket_name)
process.start()  # the script will block here until the crawling is finished

conn = engine.connect()
print("Database connected successfully")

end_timestamp = datetime.datetime.now(datetime.timezone.utc)


# Define SQL UPDATE using SQLAlchemy's text()
stmt = text("""
    UPDATE crawl_metadata
    SET end_timestamp = :end_timestamp
    WHERE crawl_uuid = :crawl_uuid
""")

# Execute with parameters
with engine.begin() as conn:
    conn.execute(stmt, {
        "crawl_uuid": record_id,
        "end_timestamp": end_timestamp
    })

# conn.execute(text("INSERT INTO CrawlRun (status) VALUES ('completed')"))
