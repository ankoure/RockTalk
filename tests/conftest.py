import sys
from pathlib import Path

# The Scrapy project package lives at rocktalk/rocktalk; put rocktalk/ on the path so
# tests can `import rocktalk.parsers...` the same way the spider does.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rocktalk"))

import pytest


@pytest.fixture(autouse=True)
def _isolated_s3_cache(tmp_path_factory, monkeypatch):
    """Every test gets its own S3 cache and egress ledger (rocktalk/s3_cache.py),
    never ~/.cache/rocktalk-s3, and no free-space floor."""
    monkeypatch.setenv("ROCKTALK_S3_CACHE", str(tmp_path_factory.mktemp("s3cache")))
    monkeypatch.setenv("ROCKTALK_S3_MIN_FREE_GB", "0")
    for name in (
        "ROCKTALK_S3_CACHE_GB",
        "ROCKTALK_S3_DAILY_GB",
        "ROCKTALK_ALLOW_EGRESS",
        "ROCKTALK_IN_AWS",
        # Never a workstation's CloudFront settings (rocktalk/cdn.py).
        "ROCKTALK_CDN_URL",
        "ROCKTALK_CDN_KEY_PAIR_ID",
        "ROCKTALK_CDN_SIGNING_KEY",
        "ROCKTALK_CDN_MONTHLY_GB",
    ):
        monkeypatch.delenv(name, raising=False)
