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


        # filename = response.url.replace("https://", "").replace("/", "_") + ".html"
        # s3_key = f"{self.folder_path}{filename}"

        # item["s3_key"] = s3_key

        # try:
        #     # Upload HTML content to S3
        #     self.s3.put_object(
        #         Bucket=self.bucket_name,
        #         Key=s3_key,
        #         Body=response.body,
        #         ContentType='text/html'
        #     )
        #     self.log(f"Saved HTML to s3://{self.bucket_name}/{s3_key}")
        # except NoCredentialsError:
        #     self.log("AWS credentials not found.", level=scrapy.log.ERROR)

        # count_pub_refs_links = [link for link in data_agency_links if "/ngm-bin/count_pub_refs.pl" in link]
        # item["data_agency_links"] = data_agency_links
        # item["has_download"] = bool(download_links)
        # item["download_links"] = download_links
        yield AZGSItem(**metadata)
