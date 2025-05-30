# Define your item pipelines here
#
# Don't forget to add your pipeline to the ITEM_PIPELINES setting
# See: https://docs.scrapy.org/en/latest/topics/item-pipeline.html


# useful for handling different item types with a single interface
from itemadapter import ItemAdapter
import re


class NgmdbPipeline:
    def process_item(self, item, spider):
        # Log missing downloads
        if not item.get("has_download"):
            spider.logger.info(f"No data available for {item['publication_url']}")

        # Save or process the item as needed
        return item


class filePipeline:
    """
    Pipeline to extract and filter download links from Scrapy responses.
    """
    def process_item(self, item, spider):
        file_patterns = [r".*\.zip", r".*\.pdf", r".*.\shp"]
        if "unclassified_links" in item:
            unclassified_links = item["unclassified_links"]

            filtered_links = []
            for link in unclassified_links:
                if any(re.match(pattern, link) for pattern in file_patterns):
                    filtered_links.append(link)

            filtered_links = list(set(filtered_links))

            item["unclassified_links"] = [link for link in unclassified_links if link not in filtered_links]
            item["direct_download_links"] = filtered_links
        return item
    
class gemsdownloadPipeline:
    """
    Pipeline to extract links that point to the perl script /ngm-bin/gems_download.pl.
    """
    def process_item(self, item, spider):
        file_patterns = [r"\/ngm-bin\/gems_download\.pl.*"]
        if "unclassified_links" in item:
            unclassified_links = item["unclassified_links"]

            filtered_links = []
            for link in unclassified_links:
                if any(re.match(pattern, link) for pattern in file_patterns):
                    filtered_links.append(link)

            filtered_links = list(set(filtered_links))

            #filter out zero length links
            filtered_links = [link for link in filtered_links if link != ""]

            item["unclassified_links"] = [link for link in unclassified_links if link not in filtered_links]
            item["direct_download_links"] = filtered_links
        return item

class countpubrefsPipeline:
    """
    Pipeline to extract links that point to the perl script /ngm-bin/count_pub_refs.pl.
    """
    def process_item(self, item, spider):
        file_patterns = [r"\/ngm-bin\/count_pub_refs\.pl.*"]
        if "unclassified_links" in item:
            unclassified_links = item["unclassified_links"]

            filtered_links = []
            for link in unclassified_links:
                if any(re.match(pattern, link) for pattern in file_patterns):
                    filtered_links.append(link)

            filtered_links = list(set(filtered_links))

            item["unclassified_links"] = [link for link in unclassified_links if link not in filtered_links]
            item["count_pub_ref_links"] = filtered_links
        return item



class arcgisPipeline:
    """
    Pipeline to extract links that point to arcgis.com.
    """
    def process_item(self, item, spider):
        file_patterns = [r".*arcgis\.com.*"]
        if "unclassified_links" in item:
            unclassified_links = item["unclassified_links"]

            filtered_links = []
            for link in unclassified_links:
                if any(re.match(pattern, link) for pattern in file_patterns):
                    filtered_links.append(link)

            filtered_links = list(set(filtered_links))

            item["unclassified_links"] = [link for link in unclassified_links if link not in filtered_links]
            item["gis_data_links"] = filtered_links
        return item


class removesocialmediaPipeline:
    #pipeline to remove commonly added links
    def process_item(self, item, spider):
        file_patterns = [".*facebook\.com\/usgeologicalsurvey",".*usgs\.gov\/foia",".*usgs\.gov\/ask",".*doi\.gov",".*instagram.com/usgs","/geochron/","/topoview/","^\/$",".*youtube\.com\/usgs",".*flickr\.com\/usgeologicalsurvey","\/Geolex\/Units\/.*","mailto.*", "\/ngm-bin\/count_pub_refs\.pl.*",".*ngmdb\.usgs\.gov\/Info\/standards\/GeMS\/"]
        if "unclassified_links" in item:
            unclassified_links = item["unclassified_links"]
            filtered_links = [
                link for link in unclassified_links
                if not any(re.match(pattern,link) for pattern in file_patterns)
            ]
            item["unclassified_links"] = filtered_links
        return item