import scrapy
import os
from ngmdb.items import AZGSItem
import boto3
from botocore.exceptions import NoCredentialsError
import re
from scrapy.linkextractors import LinkExtractor
from ngmdb.parsers.azgs import extract_azgs_metadata
from ngmdb.AZGS_Test import get_azgs_pages

class AzgsSpider(scrapy.Spider):
    name = "azgs_spider"
    allowed_domains = ["repository.arizona.edu", "hdl.handle.net"]

    # Generate file URLs
    start_urls = [item["url"] for item in get_azgs_pages() if item.get("url")]
    # Initialize the S3 client
    # s3 = boto3.client('s3')
    # bucket_name = 'your-s3-bucket-name'
    # folder_path = 'scrapy/html_files/'

    def parse(self, response):
        html_content = response.text
        metadata = extract_azgs_metadata(html_content)
        metadata["url"] = response.request.url

        yield AZGSItem(**metadata)
