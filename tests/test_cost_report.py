"""rocktalk/cost_report.py: the pure helpers, on canned AWS responses."""

import datetime as dt
import json

import pytest

from cost_report import (
    Budget, Month, budget_from_response, format_report, has_tag, month_window,
    summarize, tag_filter, tagging_command,
)


def _period(start, groups, estimated=False):
    return {
        "TimePeriod": {"Start": start, "End": "ignored"},
        "Total": {},
        "Groups": [{"Keys": [k], "Metrics": {"UnblendedCost": {"Amount": str(v), "Unit": "USD"}}}
                   for k, v in groups],
        "Estimated": estimated,
    }


def test_month_window_within_a_year():
    assert month_window(dt.date(2026, 11, 19), 3) == (dt.date(2026, 9, 1), dt.date(2026, 11, 20))


def test_month_window_crosses_the_year():
    assert month_window(dt.date(2026, 2, 10), 3) == (dt.date(2025, 12, 1), dt.date(2026, 2, 11))
    assert month_window(dt.date(2026, 1, 31), 13) == (dt.date(2025, 1, 1), dt.date(2026, 2, 1))


def test_month_window_one_month_is_this_month():
    assert month_window(dt.date(2026, 11, 1), 1) == (dt.date(2026, 11, 1), dt.date(2026, 11, 2))


def test_month_window_rejects_zero():
    with pytest.raises(ValueError):
        month_window(dt.date(2026, 11, 19), 0)


def test_tag_filter():
    assert tag_filter("rocktalk") == {
        "Tags": {"Key": "project", "Values": ["rocktalk"], "MatchOptions": ["EQUALS"]}}


def test_summarize_sorts_services_and_totals_months():
    months = summarize([
        _period("2026-10-01", []),
        _period("2026-11-01", [("Amazon Simple Storage Service", 1.5),
                               ("Amazon Elastic Compute Cloud - Compute", 12.25),
                               ("AWS Key Management Service", 0.001)], estimated=True),
    ])
    assert [m.start for m in months] == [dt.date(2026, 10, 1), dt.date(2026, 11, 1)]
    assert months[0].total == 0 and not months[0].estimated
    nov = months[1]
    assert nov.estimated
    assert nov.total == pytest.approx(13.751)
    assert [s for s, _ in nov.services] == [
        "Amazon Elastic Compute Cloud - Compute", "Amazon Simple Storage Service",
        "AWS Key Management Service"]


def test_summarize_merges_a_month_split_across_pages():
    months = summarize([
        _period("2026-11-01", [("EC2 - Other", 2.0)]),
        _period("2026-11-01", [("Amazon Virtual Private Cloud", 1.0), ("EC2 - Other", 0.5)],
                estimated=True),
    ])
    assert len(months) == 1
    assert months[0].total == pytest.approx(3.5)
    assert months[0].estimated
    assert months[0].services[0] == ("EC2 - Other", 2.5)


def test_budget_from_response_without_a_forecast():
    b = budget_from_response({
        "BudgetName": "rocktalk-monthly",
        "BudgetLimit": {"Amount": "50.0", "Unit": "USD"},
        "CalculatedSpend": {"ActualSpend": {"Amount": "1.2", "Unit": "USD"}},
    })
    assert b == Budget(name="rocktalk-monthly", limit=50.0, actual=1.2, forecast=None)


def test_budget_from_response_with_a_forecast():
    b = budget_from_response({
        "BudgetName": "rocktalk-monthly",
        "BudgetLimit": {"Amount": "50.0", "Unit": "USD"},
        "CalculatedSpend": {"ActualSpend": {"Amount": "20", "Unit": "USD"},
                            "ForecastedSpend": {"Amount": "36.5", "Unit": "USD"}},
    })
    assert b.forecast == 36.5


def test_tagging_command_keeps_other_tags_and_fixes_a_wrong_value():
    cmd = tagging_command("my-bucket", [{"Key": "owner", "Value": "me"},
                                        {"Key": "project", "Value": "ngmdb"}], "rocktalk")
    assert cmd.startswith("aws s3api put-bucket-tagging --bucket my-bucket --tagging '")
    tagging = json.loads(cmd.split("--tagging ", 1)[1].strip("'"))
    assert tagging == {"TagSet": [{"Key": "owner", "Value": "me"},
                                  {"Key": "project", "Value": "rocktalk"}]}


def test_has_tag():
    assert has_tag([{"Key": "project", "Value": "rocktalk"}], "rocktalk")
    assert not has_tag([{"Key": "project", "Value": "rail-archiver"}], "rocktalk")
    assert not has_tag([], "rocktalk")


def _months():
    return [Month(dt.date(2026, 10, 1)),
            Month(dt.date(2026, 11, 1), total=3.0, estimated=True,
                  services=[("Amazon Elastic Compute Cloud - Compute", 2.999),
                            ("AWS Key Management Service", 0.001)])]


def test_report_with_budget_and_tagged_bucket():
    out = format_report(_months(), "rocktalk",
                        budget=Budget("rocktalk-monthly", 50.0, 3.0, 36.0),
                        budget_name="rocktalk-monthly", bucket="b",
                        bucket_tags=[{"Key": "project", "Value": "rocktalk"}])
    assert "2026-11       $3.00  month to date  (estimated)" in out
    assert "Amazon Elastic Compute Cloud - Compute  " in out
    assert "Key Management" not in out  # under half a cent
    assert "Budget rocktalk-monthly: $3.00 of $50.00 spent (6%), forecast $36.00 for the month." in out
    assert "Data bucket b: tagged project=rocktalk." in out


def test_report_before_anything_exists():
    out = format_report([Month(dt.date(2026, 11, 1))], "rocktalk", budget=None,
                        budget_name="rocktalk-monthly", bucket="b", bucket_tags=[])
    assert "No spend tagged project=rocktalk" in out
    assert "Budget rocktalk-monthly: not found." in out
    assert "Data bucket b: not tagged project=rocktalk" in out
    assert "put-bucket-tagging --bucket b" in out


def test_report_budget_without_forecast_and_no_bucket_name():
    out = format_report(_months(), "rocktalk",
                        budget=Budget("rocktalk-monthly", 50.0, 3.0, None),
                        budget_name="rocktalk-monthly", bucket=None, bucket_tags=None)
    assert "no forecast yet (not enough history)" in out
    assert "BUCKET_NAME isn't set" in out
