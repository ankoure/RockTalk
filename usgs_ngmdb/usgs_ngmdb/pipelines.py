# Define your item pipelines here
#
# Don't forget to add your pipeline to the ITEM_PIPELINES setting
# See: https://docs.scrapy.org/en/latest/topics/item-pipeline.html


# useful for handling different item types with a single interface
from itemadapter import ItemAdapter


class UsgsNgmdbPipeline:
    def process_item(self, item, spider):
        # Log missing downloads
        if not item.get('has_download'):
            spider.logger.info(f"No data available for {item['publication_url']}")

        # Save or process the item as needed
        return item
