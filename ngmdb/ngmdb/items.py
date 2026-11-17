# Define here the models for your scraped items
#
# See documentation in:
# https://docs.scrapy.org/en/latest/topics/items.html

import scrapy


class NgmdbItem(scrapy.Item):
    source_url = scrapy.Field()
    ngmdb_id = scrapy.Field()
    title = scrapy.Field()
    authors = scrapy.Field(default=[])
    publisher = scrapy.Field()
    series = scrapy.Field()
    publication_date = scrapy.Field()
    map_scale = scrapy.Field()
    cross_section = scrapy.Field()
    downloads = scrapy.Field(default=[])
    external_links = scrapy.Field(default=[])


class AZGSItem(scrapy.Item):
    url = scrapy.Field()
    authors = scrapy.Field(default=[])
    citations = scrapy.Field(default=[])
    descriptions = scrapy.Field(default=[])
    rights = scrapy.Field(default=[])
    series_report_numbers = scrapy.Field(default=[])
    additional_links = scrapy.Field(default=[])
    issue_dates = scrapy.Field(default=[])
    datasets = scrapy.Field(default=[])
