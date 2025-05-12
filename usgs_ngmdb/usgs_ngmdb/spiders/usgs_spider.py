import scrapy
import os
from usgs_ngmdb.items import UsgsScraperItem

class UsgsSpider(scrapy.Spider):
    name = 'usgs_spider'
    allowed_domains = []  # Leave this empty since we are working locally
    
    # Generate file URLs
    start_urls = [
        f"file://{os.path.abspath(f'/home/andrew/USGS_NGMDB_Scrape_and_Parse/html/{file}')}" 
        for file in os.listdir('/home/andrew/USGS_NGMDB_Scrape_and_Parse/html/') 
        if file.endswith('.htm')
    ]

    def parse(self, response):
        item = UsgsScraperItem()
        item['publication_title'] = response.css('h1::text').get()
        item['publication_url'] = response.url
        
        download_links = response.css('a::attr(href)').re(r'.*\.zip|.*\.pdf|.*\.shp| .*\.pl*')
        agency_links = response.css('a[data-agency]::attr(href)').getall()

        item['external_links'] = set(agency_links) - set(download_links)
        item['has_download'] = bool(download_links)
        item['download_links'] = download_links
        yield item
