# Define here the models for your scraped items
#
# See documentation in:
# https://docs.scrapy.org/en/latest/topics/items.html

import scrapy


class NgmdbItem(scrapy.Item):
    url = scrapy.Field()
    title = scrapy.Field()
    authors = scrapy.Field(default=[])
    publisher = scrapy.Field()
    series = scrapy.Field()
    publication_date = scrapy.Field()
    map_scale = scrapy.Field()
    cross_section = scrapy.Field()
    downloads = scrapy.Field(default=[])
    external_links = scrapy.Field(default=[])
