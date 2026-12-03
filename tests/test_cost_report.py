"""rocktalk/ops/cost_report.py: the pure helpers, on canned AWS responses."""

import datetime as dt
import json

import pytest

from ops.cost_report import (
    Budget,
    Month,
    budget_from_response,
    format_report,
    has_tag,
    month_window,
    summarize,
    tag_filter,
    tagging_command,
)


def _period(start, groups, estimated=False):
    return {
        "TimePeriod": {"Start": start, "End": "ignored"},
        "Total": {},
        "Groups": [
            {
                "Keys": [k],
                "Metrics": {"UnblendedCost": {"Amount": str(v), "Unit": "USD"}},
            }
            for k, v in groups
        ],
        "Estimated": estimated,
    }


def test_month_window_within_a_year():
    assert month_window(dt.date(2026, 11, 19), 3) == (
        dt.date(2026, 9, 1),
        dt.date(2026, 11, 20),
    )


def test_month_window_crosses_the_year():
    assert month_window(dt.date(2026, 2, 10), 3) == (
        dt.date(2025, 12, 1),
        dt.date(2026, 2, 11),
    )
    assert month_window(dt.date(2026, 1, 31), 13) == (
        dt.date(2025, 1, 1),
        dt.date(2026, 2, 1),
    )


def test_month_window_one_month_is_this_month():
    assert month_window(dt.date(2026, 11, 1), 1) == (
        dt.date(2026, 11, 1),
        dt.date(2026, 11, 2),
    )


def test_month_window_rejects_zero():
    with pytest.raises(ValueError):
        month_window(dt.date(2026, 11, 19), 0)


def test_tag_filter():
    assert tag_filter("rocktalk") == {
        "Tags": {"Key": "project", "Values": ["rocktalk"], "MatchOptions": ["EQUALS"]}
    }


def test_summarize_sorts_services_and_totals_months():
    months = summarize(
        [
            _period("2026-10-01", []),
            _period(
                "2026-11-01",
                [
                    ("Amazon Simple Storage Service", 1.5),
                    ("Amazon Elastic Compute Cloud - Compute", 12.25),
                    ("AWS Key Management Service", 0.001),
                ],
                estimated=True,
            ),
        ]
    )
    assert [m.start for m in months] == [dt.date(2026, 10, 1), dt.date(2026, 11, 1)]
    assert months[0].total == 0 and not months[0].estimated
    nov = months[1]
    assert nov.estimated
    assert nov.total == pytest.approx(13.751)
    assert [s for s, _ in nov.services] == [
        "Amazon Elastic Compute Cloud - Compute",
        "Amazon Simple Storage Service",
        "AWS Key Management Service",
    ]


def test_summarize_merges_a_month_split_across_pages():
    months = summarize(
        [
            _period("2026-11-01", [("EC2 - Other", 2.0)]),
            _period(
                "2026-11-01",
                [("Amazon Virtual Private Cloud", 1.0), ("EC2 - Other", 0.5)],
                estimated=True,
            ),
        ]
    )
    assert len(months) == 1
    assert months[0].total == pytest.approx(3.5)
    assert months[0].estimated
    assert months[0].services[0] == ("EC2 - Other", 2.5)


def test_budget_from_response_without_a_forecast():
    b = budget_from_response(
        {
            "BudgetName": "rocktalk-monthly",
            "BudgetLimit": {"Amount": "50.0", "Unit": "USD"},
            "CalculatedSpend": {"ActualSpend": {"Amount": "1.2", "Unit": "USD"}},
        }
    )
    assert b == Budget(name="rocktalk-monthly", limit=50.0, actual=1.2, forecast=None)


def test_budget_from_response_with_a_forecast():
    b = budget_from_response(
        {
            "BudgetName": "rocktalk-monthly",
            "BudgetLimit": {"Amount": "50.0", "Unit": "USD"},
            "CalculatedSpend": {
                "ActualSpend": {"Amount": "20", "Unit": "USD"},
                "ForecastedSpend": {"Amount": "36.5", "Unit": "USD"},
            },
        }
    )
    assert b.forecast == 36.5


def test_tagging_command_keeps_other_tags_and_fixes_a_wrong_value():
    cmd = tagging_command(
        "my-bucket",
        [{"Key": "owner", "Value": "me"}, {"Key": "project", "Value": "ngmdb"}],
        "rocktalk",
    )
    assert cmd.startswith("aws s3api put-bucket-tagging --bucket my-bucket --tagging '")
    tagging = json.loads(cmd.split("--tagging ", 1)[1].strip("'"))
    assert tagging == {
        "TagSet": [
            {"Key": "owner", "Value": "me"},
            {"Key": "project", "Value": "rocktalk"},
        ]
    }


def test_has_tag():
    assert has_tag([{"Key": "project", "Value": "rocktalk"}], "rocktalk")
    assert not has_tag([{"Key": "project", "Value": "rail-archiver"}], "rocktalk")
    assert not has_tag([], "rocktalk")


def _months():
    return [
        Month(dt.date(2026, 10, 1)),
        Month(
            dt.date(2026, 11, 1),
            total=3.0,
            estimated=True,
            services=[
                ("Amazon Elastic Compute Cloud - Compute", 2.999),
                ("AWS Key Management Service", 0.001),
            ],
        ),
    ]


def test_report_with_budget_and_tagged_bucket():
    out = format_report(
        _months(),
        "rocktalk",
        budget=Budget("rocktalk-monthly", 50.0, 3.0, 36.0),
        budget_name="rocktalk-monthly",
        bucket="b",
        bucket_tags=[{"Key": "project", "Value": "rocktalk"}],
    )
    assert "2026-11       $3.00  month to date  (estimated)" in out
    assert "Amazon Elastic Compute Cloud - Compute  " in out
    assert "Key Management" not in out  # under half a cent
    assert (
        "Budget rocktalk-monthly: $3.00 of $50.00 spent (6%), forecast $36.00 for the month."
        in out
    )
    assert "Data bucket b: tagged project=rocktalk." in out


def test_report_before_anything_exists():
    out = format_report(
        [Month(dt.date(2026, 11, 1))],
        "rocktalk",
        budget=None,
        budget_name="rocktalk-monthly",
        bucket="b",
        bucket_tags=[],
    )
    assert "No spend tagged project=rocktalk" in out
    assert "Budget rocktalk-monthly: not found." in out
    assert "Data bucket b: not tagged project=rocktalk" in out
    assert "put-bucket-tagging --bucket b" in out


def test_report_budget_without_forecast_and_no_bucket_name():
    out = format_report(
        _months(),
        "rocktalk",
        budget=Budget("rocktalk-monthly", 50.0, 3.0, None),
        budget_name="rocktalk-monthly",
        bucket=None,
        bucket_tags=None,
    )
    assert "no forecast yet (not enough history)" in out
    assert "BUCKET_NAME isn't set" in out


# --- S3 egress per day ------------------------------------------------------

from ops.cost_report import (  # noqa: E402
    EGRESS_USAGE_TYPE,
    EgressDay,
    egress_request,
    egress_window,
    format_egress,
    summarize_egress,
)


def _day(start, groups, estimated=True):
    return {
        "TimePeriod": {"Start": start, "End": "ignored"},
        "Total": {},
        "Groups": [
            {
                "Keys": [k],
                "Metrics": {
                    "UsageQuantity": {"Amount": str(gb), "Unit": "GB"},
                    "UnblendedCost": {"Amount": str(usd), "Unit": "USD"},
                },
            }
            for k, gb, usd in groups
        ],
        "Estimated": estimated,
    }


def test_egress_window_includes_today():
    assert egress_window(dt.date(2026, 11, 20), 14) == (
        dt.date(2026, 11, 7),
        dt.date(2026, 11, 21),
    )
    assert egress_window(dt.date(2026, 11, 20), 1) == (
        dt.date(2026, 11, 20),
        dt.date(2026, 11, 21),
    )
    with pytest.raises(ValueError):
        egress_window(dt.date(2026, 11, 20), 0)


def test_egress_request_groups_by_tag_instead_of_filtering_on_it():
    req = egress_request(dt.date(2026, 11, 7), dt.date(2026, 11, 21))
    assert req["Granularity"] == "DAILY"
    assert req["GroupBy"] == [{"Type": "TAG", "Key": "project"}]
    dims = {
        f["Dimensions"]["Key"]: f["Dimensions"]["Values"] for f in req["Filter"]["And"]
    }
    assert dims == {
        "SERVICE": ["Amazon Simple Storage Service"],
        "USAGE_TYPE": [EGRESS_USAGE_TYPE],
    }
    assert set(req["Metrics"]) == {"UsageQuantity", "UnblendedCost"}


def test_summarize_egress_splits_ours_untagged_and_other():
    # What Cost Explorer answered for 2026-11-17..19, before the bucket was tagged.
    days = summarize_egress(
        [
            _day("2026-11-17", [("project$", 4.5, 0.0)], estimated=False),
            _day(
                "2026-11-18",
                [("project$", 173.5, 11.29), ("project$rail-archiver", 0.2, 0.0)],
            ),
            _day("2026-11-19", [("project$", 360.0, 32.4)]),
            _day("2026-11-20", [("project$rocktalk", 2.0, 0.18)]),
            _day("2026-11-21", []),
        ],
        "rocktalk",
    )
    assert [d.day for d in days] == [dt.date(2026, 11, d) for d in (17, 18, 19, 20, 21)]
    assert days[1] == EgressDay(
        dt.date(2026, 11, 18),
        untagged_gb=173.5,
        untagged_usd=11.29,
        other_gb=0.2,
        estimated=True,
    )
    assert (days[3].gb, days[3].usd, days[3].untagged_gb) == (2.0, 0.18, 0.0)
    assert days[4] == EgressDay(dt.date(2026, 11, 21), estimated=True)
    assert not days[0].estimated


def test_summarize_egress_merges_a_day_split_across_pages():
    days = summarize_egress(
        [
            _day("2026-11-19", [("project$rocktalk", 1.0, 0.09)]),
            _day("2026-11-19", [("project$rocktalk", 2.0, 0.18)]),
        ],
        "rocktalk",
    )
    assert (
        len(days) == 1
        and days[0].gb == pytest.approx(3.0)
        and days[0].usd == pytest.approx(0.27)
    )


def test_format_egress_shows_untagged_only_when_there_is_some():
    tagged = [EgressDay(dt.date(2026, 11, 20), gb=2.0, usd=0.18)]
    out = format_egress(tagged, "rocktalk")
    assert "project=rocktalk" in out
    assert "  2026-11-20       2.0 GB    $0.18" in out
    assert "untagged" not in out and "other projects" not in out

    out = format_egress(
        [
            EgressDay(
                dt.date(2026, 11, 19),
                untagged_gb=360.0,
                untagged_usd=32.4,
                estimated=True,
            )
        ]
        + tagged,
        "rocktalk",
    )
    assert "untagged" in out
    assert "  360.0 GB   $32.40  (estimated)" in out
    assert out.splitlines()[-2].startswith("  total")
    assert "  362.0" not in out  # untagged and ours are totalled separately
    assert "probably ours" in out


def test_format_egress_empty():
    assert format_egress([], "rocktalk") == ""


def test_report_includes_egress_when_given():
    out = format_report(
        _months(),
        "rocktalk",
        budget=None,
        budget_name="rocktalk-monthly",
        bucket="b",
        bucket_tags=[{"Key": "project", "Value": "rocktalk"}],
        egress=[EgressDay(dt.date(2026, 11, 20), gb=2.0, usd=0.18)],
    )
    assert "S3 data transfer to the internet per day" in out
    assert out.index("S3 data transfer") < out.index("Budget rocktalk-monthly")
