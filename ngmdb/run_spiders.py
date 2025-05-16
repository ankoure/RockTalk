import scrapy
from scrapy.utils.project import get_project_settings
from scrapy.crawler import CrawlerProcess
from ngmdb.ngmdb.spiders import usgs_spider, externalpage_spider
import psycopg2

# CREATE TABLE CrawlRun (
#     id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
#     start_time TIMESTAMP DEFAULT NOW(),
#     end_time TIMESTAMP NULL,
#     status VARCHAR(20) NOT NULL CHECK (status IN ('pending', 'running', 'completed', 'failed')),
#     seed_metadata JSONB,
#     created_at TIMESTAMP DEFAULT NOW()
# );


DB_NAME = "tkgafrwp"
DB_USER = "tkgafrwp"
DB_PASS = "iYYtLAXVbid-i6MV3NO1EnU-_9SW2uEi"
DB_HOST = "tyke.db.elephantsql.com"
DB_PORT = "5432"
conn = psycopg2.connect(
    database=DB_NAME, user=DB_USER, password=DB_PASS, host=DB_HOST, port=DB_PORT
)
print("Database connected successfully")

cur = conn.cursor()
cur.execute(
    """
    INSERT INTO CrawlRun (status) VALUES ('running')
  """
)
conn.commit()
conn.close()


process = CrawlerProcess(get_project_settings())

# Run initial crawl
process.crawl(usgs_spider)
process.start()  # the script will block here until the crawling is finished


process.crawl(externalpage_spider)
process.start()  # the script will block here until the crawling is finished
