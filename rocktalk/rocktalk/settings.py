# Scrapy settings for rocktalk project
#
# For simplicity, this file contains only settings considered important or
# commonly used. You can find more settings consulting the documentation:
#
#     https://docs.scrapy.org/en/latest/topics/settings.html
#     https://docs.scrapy.org/en/latest/topics/downloader-middleware.html
#     https://docs.scrapy.org/en/latest/topics/spider-middleware.html

import os

from dotenv import load_dotenv

# Pick up the repo-root .env even when launched via `scrapy crawl` rather
# than run_spiders.py (which loads it itself; existing env vars win).
load_dotenv()

BOT_NAME = "rocktalk"

SPIDER_MODULES = ["rocktalk.spiders"]
NEWSPIDER_MODULE = "rocktalk.spiders"

ADDONS = {}


# Crawl responsibly by identifying yourself on the user-agent, with a contact
# address (CRAWLER_CONTACT_EMAIL in .env) so the site operator can reach us.
# Lowercase name so Scrapy doesn't pick it up as a setting.
_contact_email = os.getenv("CRAWLER_CONTACT_EMAIL", "").strip()
USER_AGENT = "rocktalk-research-crawler/0.1" + (f" (+mailto:{_contact_email})" if _contact_email else "")

# For storing data in AWS S3
# FEEDS = {
#     's3://your-bucket/path-to-data/%(name)s/data.json': {
#         'format': 'json',
#         'encoding': 'utf8',
#         'store_empty': False,
#         'indent': 4,
#     }
# }



# Obey robots.txt rules (ngmdb.usgs.gov allows /Prodesc/ fact pages)
ROBOTSTXT_OBEY = True

# Configure maximum concurrent requests performed by Scrapy (default: 16)
CONCURRENT_REQUESTS = 16

# Configure a delay for requests for the same website (default: 0)
# See https://docs.scrapy.org/en/latest/topics/settings.html#download-delay
# See also autothrottle settings and docs
DOWNLOAD_DELAY = 0.5
CONCURRENT_REQUESTS_PER_DOMAIN = 4
# The download delay setting will honor only one of:
# CONCURRENT_REQUESTS_PER_DOMAIN = 1
# CONCURRENT_REQUESTS_PER_IP = 1


# Retry middleware setup to gracefully handle 429
RETRY_ENABLED = True
RETRY_TIMES = 3  # Keep low to avoid hammering the server
RETRY_HTTP_CODES = [429, 500, 502, 503, 504]

# Caching (optional but useful during dev)
# HTTPCACHE_ENABLED = True
# HTTPCACHE_EXPIRATION_SECS = 86400  # 1 day

# Disable cookies (enabled by default)
#COOKIES_ENABLED = False

# Disable Telnet Console (enabled by default)
#TELNETCONSOLE_ENABLED = False

# Override the default request headers:
#DEFAULT_REQUEST_HEADERS = {
#    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
#    "Accept-Language": "en",
#}

# Enable or disable spider middlewares
# See https://docs.scrapy.org/en/latest/topics/spider-middleware.html
#SPIDER_MIDDLEWARES = {
#    "rocktalk.middlewares.RockTalkSpiderMiddleware": 543,
#}

# Enable or disable downloader middlewares
# See https://docs.scrapy.org/en/latest/topics/downloader-middleware.html
# DOWNLOADER_MIDDLEWARES = {
#    "rocktalk.middlewares.RockTalkDownloaderMiddleware": 543,
# }


# Enable or disable extensions
# See https://docs.scrapy.org/en/latest/topics/extensions.html
#EXTENSIONS = {
#    "scrapy.extensions.telnet.TelnetConsole": None,
#}

# Configure item pipelines
# See https://docs.scrapy.org/en/latest/topics/item-pipeline.html
ITEM_PIPELINES = {
    "rocktalk.pipelines.SaveFilesPipeline": 300
}
# "rocktalk.pipelines.RockTalkPipeline": 300,
#    "rocktalk.pipelines.filePipeline": 400,
#    "rocktalk.pipelines.gemsdownloadPipeline": 500,
#    "rocktalk.pipelines.arcgisPipeline": 700,
#    "rocktalk.pipelines.removesocialmediaPipeline": 800
# Enable and configure the AutoThrottle extension (disabled by default)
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
# Enable showing throttling stats for every response received:
AUTOTHROTTLE_DEBUG = False

# Enable and configure HTTP caching (disabled by default)
# See https://docs.scrapy.org/en/latest/topics/downloader-middleware.html#httpcache-middleware-settings
HTTPCACHE_ENABLED = True
HTTPCACHE_EXPIRATION_SECS = 86400
HTTPCACHE_DIR = "httpcache"
HTTPCACHE_IGNORE_HTTP_CODES = [429, 500, 502, 503, 504]
HTTPCACHE_STORAGE = "scrapy.extensions.httpcache.FilesystemCacheStorage"

# Set settings whose default value is deprecated to a future-proof value
FEED_EXPORT_ENCODING = "utf-8"
