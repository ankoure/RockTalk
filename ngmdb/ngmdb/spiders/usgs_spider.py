import scrapy
import os
from ngmdb.items import NgmdbItem
import boto3
from botocore.exceptions import NoCredentialsError
import re
from scrapy.linkextractors import LinkExtractor
from ngmdb.parsers.ngmdb import extract_ngmdb_metadata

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
    # Initialize the S3 client
    # s3 = boto3.client('s3')
    # bucket_name = 'your-s3-bucket-name'
    # folder_path = 'scrapy/html_files/'

    def parse(self, response):
        html_content = response.text
        metadata = extract_ngmdb_metadata(html_content)
        url = response.request.url
        match = re.search(r"(\d+)(?=\.htm)", url)
        if match:
            metadata["url"] = match.group(1)
        else:
            metadata["url"] = None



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
        yield NgmdbItem(**metadata)
