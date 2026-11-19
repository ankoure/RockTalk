import sys
from pathlib import Path

# The Scrapy project package lives at rocktalk/rocktalk; put rocktalk/ on the path so
# tests can `import rocktalk.parsers...` the same way the spider does.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rocktalk"))
