import logging
import os
import uuid

from dotenv import load_dotenv
from scrapy.crawler import CrawlerProcess
from scrapy.utils.project import get_project_settings
from sqlalchemy import create_engine, text

from rocktalk.spiders.usgs_spider import UsgsSpider

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("run_spiders")

connection = os.getenv("CONNECTION_STRING")
aws_profile = os.getenv("AWS_PROFILE")
bucket_name = os.getenv("BUCKET_NAME")

if not connection:
    raise SystemExit("CONNECTION_STRING env var is required")
if not os.getenv("CRAWLER_CONTACT_EMAIL", "").strip():
    log.warning(
        "CRAWLER_CONTACT_EMAIL is not set; User-Agent will carry no contact address"
    )

engine = create_engine(connection)
crawl_run_id = str(uuid.uuid4())

with engine.begin() as conn:
    conn.execute(
        text("""
            INSERT INTO crawlrun (id, status, seed_metadata)
            VALUES (:id, 'running', :seed)
        """),
        {"id": crawl_run_id, "seed": '{"scope": "USGS"}'},
    )
log.info("CrawlRun %s started", crawl_run_id)

settings = get_project_settings().copy()
settings.set("ITEM_PIPELINES", {"rocktalk.pipelines.NgmdbDbPipeline": 300})
settings.set("DATABASE_URL", connection)
settings.set("CRAWL_RUN_ID", crawl_run_id)

process = CrawlerProcess(settings=settings)
process.crawl(
    UsgsSpider,
    db_url=connection,
    aws_profile=aws_profile,
    bucket_name=bucket_name,
)
process.start()  # blocks until crawl finishes

with engine.begin() as conn:
    conn.execute(
        text("""
            UPDATE crawlrun
            SET end_time = NOW(), status = 'completed'
            WHERE id = :id
        """),
        {"id": crawl_run_id},
    )
log.info("CrawlRun %s completed", crawl_run_id)
