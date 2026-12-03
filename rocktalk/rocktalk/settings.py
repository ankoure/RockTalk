# Scrapy settings for the rocktalk project.
#
# run_spiders.py is the entry point: it installs the item pipeline
# (pipelines.NgmdbDbPipeline) along with the DB URL and crawl-run id it needs.
# See https://docs.scrapy.org/en/latest/topics/settings.html

import os

from dotenv import load_dotenv

# Pick up the repo-root .env even when launched via `scrapy crawl` rather
# than run_spiders.py (which loads it itself; existing env vars win).
load_dotenv()

BOT_NAME = "rocktalk"

SPIDER_MODULES = ["rocktalk.spiders"]
NEWSPIDER_MODULE = "rocktalk.spiders"

# Crawl responsibly by identifying yourself on the user-agent, with a contact
# address (CRAWLER_CONTACT_EMAIL in .env) so the site operator can reach us.
# Lowercase name so Scrapy doesn't pick it up as a setting.
_contact_email = os.getenv("CRAWLER_CONTACT_EMAIL", "").strip()
USER_AGENT = "rocktalk-research-crawler/0.1" + (
    f" (+mailto:{_contact_email})" if _contact_email else ""
)

# Obey robots.txt rules (ngmdb.usgs.gov allows /Prodesc/ fact pages)
ROBOTSTXT_OBEY = True

CONCURRENT_REQUESTS = 16
DOWNLOAD_DELAY = 0.5
CONCURRENT_REQUESTS_PER_DOMAIN = 4

# Retry middleware setup to gracefully handle 429
RETRY_ENABLED = True
RETRY_TIMES = 3  # Keep low to avoid hammering the server
RETRY_HTTP_CODES = [429, 500, 502, 503, 504]

# See https://docs.scrapy.org/en/latest/topics/autothrottle.html
AUTOTHROTTLE_ENABLED = True
# The initial download delay. AutoThrottle converges on the server's latency
# within ~10 responses (NGMDB fact pages: ~0.9s), so a long start only adds
# warm-up time.
AUTOTHROTTLE_START_DELAY = 5
# The maximum download delay to be set in case of high latencies
AUTOTHROTTLE_MAX_DELAY = 600
# The average number of requests Scrapy should be sending in parallel to
# each remote server
AUTOTHROTTLE_TARGET_CONCURRENCY = 1.0
AUTOTHROTTLE_DEBUG = False

# HTTP cache (rocktalk/.scrapy/httpcache), so a re-crawl within a day
# doesn't refetch fact pages.
HTTPCACHE_ENABLED = True
HTTPCACHE_EXPIRATION_SECS = 86400
HTTPCACHE_DIR = "httpcache"
HTTPCACHE_IGNORE_HTTP_CODES = [429, 500, 502, 503, 504]
HTTPCACHE_STORAGE = "scrapy.extensions.httpcache.FilesystemCacheStorage"

# Set settings whose default value is deprecated to a future-proof value
FEED_EXPORT_ENCODING = "utf-8"
