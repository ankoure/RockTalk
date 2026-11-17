import sys
from pathlib import Path

# The Scrapy project package lives at ngmdb/ngmdb; put ngmdb/ on the path so
# tests can `import ngmdb.parsers...` the same way the spider does.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ngmdb"))
