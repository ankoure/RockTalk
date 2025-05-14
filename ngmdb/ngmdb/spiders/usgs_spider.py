import scrapy
import os
from ngmdb.items import NgmdbItem


class UsgsSpider(scrapy.Spider):
    name = "usgs_spider"
    allowed_domains = []  # Leave this empty since we are working locally

    # Generate file URLs
    start_urls = [
        f"file://{os.path.abspath(f'/home/andrew/USGS_NGMDB_Scrape_and_Parse/ngmdb/ngmdb/html/{file}')}"
        for file in os.listdir(
            "/home/andrew/USGS_NGMDB_Scrape_and_Parse/ngmdb/ngmdb/html/"
        )
        if file.endswith(".htm")
    ]

    def parse(self, response):
        item = NgmdbItem()
        item["publication_title"] = response.css("h1::text").get()
        item["publication_url"] = response.url

        download_links = response.css("a::attr(href)").re(
            r".*\.zip|.*\.pdf|.*\.shp| .*\.pl.*"
        )

        # Grabs urls by data agency property. Hopefully filtering out redundant urls
        data_agency_links = response.css("a[data-agency]::attr(href)").getall()

        item["unclassified_links"] = set(data_agency_links + download_links)

        # count_pub_refs_links = [link for link in data_agency_links if "/ngm-bin/count_pub_refs.pl" in link]

        # item["data_agency_links"] = data_agency_links
        # item["has_download"] = bool(download_links)
        # item["download_links"] = download_links
        yield item
