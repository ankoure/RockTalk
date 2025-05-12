# Define here the models for your scraped items
#
# See documentation in:
# https://docs.scrapy.org/en/latest/topics/items.html

import scrapy


class UsgsScraperItem(scrapy.Item):
    publication_title = scrapy.Field()
    publication_url = scrapy.Field()
    has_download = scrapy.Field()  # Boolean to track if download is available
    download_links = scrapy.Field()  # List of download URLs
    gis_data_links = scrapy.Field()  # Links to other GIS data pages
    external_links = scrapy.Field()  # External links to be followed
    error = scrapy.Field()  # To log any scraping issues
