# Define here the models for your scraped items
#
# See documentation in:
# https://docs.scrapy.org/en/latest/topics/items.html

import scrapy


class NgmdbItem(scrapy.Item):
    publication_title = scrapy.Field()
    publication_url = scrapy.Field()
    s3_key = scrapy.Field()
    has_download = scrapy.Field()  # Boolean to track if download is available
    direct_download_links = scrapy.Field(default=[])  # List of download URLs (i.e .zip, .shp, etc)
    count_pub_ref_links = scrapy.Field(default=[])
    gis_data_links = scrapy.Field(default=[])  # Links to other GIS data pages
    data_agency_links = scrapy.Field(default=[])
    external_links = scrapy.Field(default=[])  # External links to be followed List of Urls that are not on ngmdb.usgs.gov
    unclassified_links = scrapy.Field(default=[])  # Field for non-deterministic links to be stored for pipeline processing
    error = scrapy.Field()  # To log any scraping issues
