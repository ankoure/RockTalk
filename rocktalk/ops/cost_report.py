"""Report what RockTalk costs on AWS: spend per month and by service, S3 data transfer to the internet per day, the budget's state and forecast, and whether the data bucket is tagged.

Spend is what Cost Explorer attributes to the tag project=rocktalk, which
Terraform puts on everything it manages (terraform/cost_monitoring.tf;
docs/deploy.md, "Costs"). Tag data lags about a day, and figures for the
current month are estimates until AWS closes it.

The egress section counts S3's DataTransfer-Out-Bytes per day: every object a
script on a workstation reads from the bucket, billed at $0.09/GB past the
account's free 100 GB a month. It is split by the project tag rather than
filtered on it, so egress from an untagged bucket (ours was untagged until
2026-11-19, when 726 GB in two days went unseen) still shows.

A run makes two Cost Explorer calls, which AWS bills at $0.01 each (more if an
answer is paginated); --egress-days 0 skips the second. The budget, whose
forecast this shows, and the bucket check are free. AWS_PROFILE and
BUCKET_NAME come from .env.

    uv run python rocktalk/ops/cost_report.py
    uv run python rocktalk/ops/cost_report.py --months 6 --egress-days 30
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from dataclasses import dataclass, field

TAG_KEY = "project"
DEFAULT_TAG_VALUE = "rocktalk"
DEFAULT_BUDGET = "rocktalk-monthly"
# Services under half a cent in a month are left out of the breakdown (they
# still count in the total): requests to Parameter Store, KMS and the like.
SHOW_MIN_USD = 0.005
S3_SERVICE = "Amazon Simple Storage Service"
# S3 to the internet. In us-east-1 the usage type has no region prefix; other
# regions' egress (e.g. USW2-DataTransfer-Out-Bytes) isn't ours.
EGRESS_USAGE_TYPE = "DataTransfer-Out-Bytes"
DEFAULT_EGRESS_DAYS = 14


@dataclass
class Month:
    start: dt.date
    total: float = 0.0
    estimated: bool = False
    services: list[tuple[str, float]] = field(default_factory=list)  # dearest first


@dataclass
class Budget:
    name: str
    limit: float
    actual: float
    forecast: float | None  # AWS leaves it out until it has enough history


@dataclass
class EgressDay:
    """S3 data transfer to the internet on one UTC day, split by the project
    tag: ours, untagged (a bucket that lost or never had the tag), and other
    projects' buckets."""

    day: dt.date
    gb: float = 0.0
    usd: float = 0.0
    untagged_gb: float = 0.0
    untagged_usd: float = 0.0
    other_gb: float = 0.0
    estimated: bool = False


def month_window(today: dt.date, months: int) -> tuple[dt.date, dt.date]:
    """Cost Explorer's period for the last ``months`` calendar months up to
    ``today``: the first of the earliest month, and tomorrow (the end date is
    exclusive)."""
    if months < 1:
        raise ValueError("months must be at least 1")
    y, m = today.year, today.month - (months - 1)
    while m < 1:
        m += 12
        y -= 1
    return dt.date(y, m, 1), today + dt.timedelta(days=1)


def tag_filter(tag_value: str) -> dict:
    return {"Tags": {"Key": TAG_KEY, "Values": [tag_value], "MatchOptions": ["EQUALS"]}}


def egress_window(today: dt.date, days: int) -> tuple[dt.date, dt.date]:
    """Cost Explorer's period for the last ``days`` UTC days, today included
    (the end date is exclusive)."""
    if days < 1:
        raise ValueError("days must be at least 1")
    return today - dt.timedelta(days=days - 1), today + dt.timedelta(days=1)


def egress_request(start: dt.date, end: dt.date) -> dict:
    """GetCostAndUsage arguments for S3's internet egress per day, grouped by
    the project tag (not filtered on it, so untagged egress shows too)."""
    return dict(
        TimePeriod={"Start": start.isoformat(), "End": end.isoformat()},
        Granularity="DAILY",
        Metrics=["UsageQuantity", "UnblendedCost"],
        Filter={
            "And": [
                {"Dimensions": {"Key": "SERVICE", "Values": [S3_SERVICE]}},
                {"Dimensions": {"Key": "USAGE_TYPE", "Values": [EGRESS_USAGE_TYPE]}},
            ]
        },
        GroupBy=[{"Type": "TAG", "Key": TAG_KEY}],
    )


def summarize_egress(results_by_time: list[dict], tag_value: str) -> list[EgressDay]:
    """One EgressDay per period of a DAILY ``egress_request`` answer. Group
    keys look like ``project$rocktalk``; ``project$`` is untagged usage. Pages
    that split a day are merged, as in summarize()."""
    by_day: dict[dt.date, EgressDay] = {}
    for r in results_by_time:
        day = dt.date.fromisoformat(r["TimePeriod"]["Start"])
        d = by_day.setdefault(day, EgressDay(day))
        d.estimated = d.estimated or bool(r.get("Estimated"))
        for g in r.get("Groups", []):
            value = g["Keys"][0].partition("$")[2]
            gb = float(g["Metrics"]["UsageQuantity"]["Amount"])
            usd = float(g["Metrics"]["UnblendedCost"]["Amount"])
            if value == tag_value:
                d.gb += gb
                d.usd += usd
            elif value == "":
                d.untagged_gb += gb
                d.untagged_usd += usd
            else:
                d.other_gb += gb
    return [by_day[k] for k in sorted(by_day)]


def format_egress(days: list[EgressDay], tag_value: str) -> str:
    """The per-day egress table. The untagged and other-projects columns only
    appear when there is something in them."""
    if not days:
        return ""
    show_untagged = any(d.untagged_gb >= 0.05 for d in days)
    show_other = any(d.other_gb >= 0.05 for d in days)
    head = f"  {'day':<10}  {TAG_KEY + '=' + tag_value:>20}"
    if show_untagged:
        head += f"  {'untagged':>20}"
    if show_other:
        head += f"  {'other projects':>14}"
    lines = [
        f"S3 data transfer to the internet per day (usage type {EGRESS_USAGE_TYPE}; "
        "the last day or two are incomplete):",
        head,
    ]
    for d in days:
        row = f"  {d.day.isoformat():<10}  {d.gb:>8.1f} GB {_usd(d.usd):>8}"
        if show_untagged:
            row += f"  {d.untagged_gb:>8.1f} GB {_usd(d.untagged_usd):>8}"
        if show_other:
            row += f"  {d.other_gb:>11.1f} GB"
        if d.estimated:
            row += "  (estimated)"
        lines.append(row)
    total = (
        f"  {'total':<10}  {sum(d.gb for d in days):>8.1f} GB "
        f"{_usd(sum(d.usd for d in days)):>8}"
    )
    if show_untagged:
        total += (
            f"  {sum(d.untagged_gb for d in days):>8.1f} GB "
            f"{_usd(sum(d.untagged_usd for d in days)):>8}"
        )
    lines.append(total)
    if show_untagged:
        lines.append(
            "  Untagged egress comes from a bucket without the project tag; "
            "if the data bucket isn't tagged (see below), it is probably ours."
        )
    return "\n".join(lines)


def summarize(results_by_time: list[dict]) -> list[Month]:
    """Turn ``ResultsByTime`` from a MONTHLY GetCostAndUsage grouped by
    SERVICE into one Month per period. A paginated answer can split a month's
    groups across pages, so entries with the same start are merged."""
    by_start: dict[dt.date, dict] = {}
    for r in results_by_time:
        start = dt.date.fromisoformat(r["TimePeriod"]["Start"])
        acc = by_start.setdefault(start, {"estimated": False, "services": {}})
        acc["estimated"] = acc["estimated"] or bool(r.get("Estimated"))
        for g in r.get("Groups", []):
            name = g["Keys"][0]
            usd = float(g["Metrics"]["UnblendedCost"]["Amount"])
            acc["services"][name] = acc["services"].get(name, 0.0) + usd
    months = []
    for start in sorted(by_start):
        acc = by_start[start]
        services = sorted(acc["services"].items(), key=lambda kv: (-kv[1], kv[0]))
        months.append(
            Month(
                start=start,
                total=sum(v for _, v in services),
                estimated=acc["estimated"],
                services=services,
            )
        )
    return months


def budget_from_response(budget: dict) -> Budget:
    """A Budget from DescribeBudget's ``Budget``."""
    spend = budget.get("CalculatedSpend", {})
    forecast = spend.get("ForecastedSpend")
    return Budget(
        name=budget["BudgetName"],
        limit=float(budget["BudgetLimit"]["Amount"]),
        actual=float(spend.get("ActualSpend", {}).get("Amount", 0)),
        forecast=float(forecast["Amount"]) if forecast else None,
    )


def has_tag(tag_set: list[dict], tag_value: str) -> bool:
    return any(t["Key"] == TAG_KEY and t["Value"] == tag_value for t in tag_set)


def tagging_command(bucket: str, tag_set: list[dict], tag_value: str) -> str:
    """The `aws s3api put-bucket-tagging` call that adds the project tag.
    It replaces the whole tag set, so the bucket's other tags are kept in it."""
    tags = [t for t in tag_set if t["Key"] != TAG_KEY] + [
        {"Key": TAG_KEY, "Value": tag_value}
    ]
    return (
        f"aws s3api put-bucket-tagging --bucket {bucket} "
        f"--tagging '{json.dumps({'TagSet': tags}, separators=(',', ':'))}'"
    )


def _usd(x: float) -> str:
    return f"${x:,.2f}"


def format_report(
    months: list[Month],
    tag_value: str,
    *,
    budget: Budget | None,
    budget_name: str,
    bucket: str | None,
    bucket_tags: list[dict] | None,
    egress: list[EgressDay] | None = None,
) -> str:
    lines = [
        f"AWS spend tagged {TAG_KEY}={tag_value}, from Cost Explorer "
        "(tag data lags about a day)",
        "",
    ]
    for i, m in enumerate(months):
        note = ""
        if i == len(months) - 1:
            note = "  month to date"
        if m.estimated:
            note += "  (estimated)"
        lines.append(f"  {m.start:%Y-%m}  {_usd(m.total):>10}{note}")

    current = months[-1] if months else None
    if current and current.total > 0:
        lines += ["", f"{current.start:%Y-%m} by service:"]
        shown = [(s, v) for s, v in current.services if v >= SHOW_MIN_USD]
        width = max(len(s) for s, _ in shown) if shown else 0
        for s, v in shown:
            lines.append(f"  {s:<{width}}  {_usd(v):>10}")
    elif not any(m.total > 0 for m in months):
        lines += [
            "",
            f"No spend tagged {TAG_KEY}={tag_value} in these months yet. "
            "Cost Explorer shows a tag's spend about a day after the tag "
            "is applied, and doesn't count spend from before it.",
        ]

    if egress:
        lines += ["", format_egress(egress, tag_value)]

    lines.append("")
    if budget is None:
        lines.append(
            f"Budget {budget_name}: not found. terraform/cost_monitoring.tf "
            "creates it; it also gives the month's forecast."
        )
    else:
        pct = 100 * budget.actual / budget.limit if budget.limit else 0
        forecast = (
            f"forecast {_usd(budget.forecast)} for the month"
            if budget.forecast is not None
            else "no forecast yet (not enough history)"
        )
        lines.append(
            f"Budget {budget.name}: {_usd(budget.actual)} of {_usd(budget.limit)} "
            f"spent ({pct:.0f}%), {forecast}."
        )

    if bucket is None:
        lines.append("Data bucket: BUCKET_NAME isn't set, so its tag wasn't checked.")
    elif bucket_tags is not None and has_tag(bucket_tags, tag_value):
        lines.append(f"Data bucket {bucket}: tagged {TAG_KEY}={tag_value}.")
    else:
        lines += [
            f"Data bucket {bucket}: not tagged {TAG_KEY}={tag_value}, so its "
            "S3 cost isn't counted above. Tag it with:",
            "  " + tagging_command(bucket, bucket_tags or [], tag_value),
        ]
    return "\n".join(lines)


def _error_code(e) -> str:
    return e.response.get("Error", {}).get("Code", "")


def main(argv=None):
    import boto3
    from botocore.exceptions import ClientError
    from dotenv import load_dotenv

    load_dotenv()

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--months",
        type=int,
        default=3,
        help="calendar months to show, the current one included (default 3)",
    )
    ap.add_argument(
        "--tag-value",
        default=DEFAULT_TAG_VALUE,
        help=f"value of the {TAG_KEY!r} tag to report on (default %(default)s)",
    )
    ap.add_argument(
        "--budget-name",
        default=DEFAULT_BUDGET,
        help="AWS budget to show (default %(default)s)",
    )
    ap.add_argument(
        "--egress-days",
        type=int,
        default=DEFAULT_EGRESS_DAYS,
        help="days of S3 internet egress to show, today included "
        "(default %(default)s; 0 skips it and its $0.01 call)",
    )
    args = ap.parse_args(argv)
    if args.months < 1:
        ap.error("--months must be at least 1")
    if args.egress_days < 0:
        ap.error("--egress-days can't be negative")

    profile = os.getenv("AWS_PROFILE") or None
    session = boto3.Session(profile_name=profile) if profile else boto3.Session()

    # Cost Explorer works in UTC days.
    today = dt.datetime.now(dt.timezone.utc).date()
    start, end = month_window(today, args.months)
    ce = session.client("ce", region_name="us-east-1")

    def all_results(request: dict) -> list[dict]:
        results = []
        while True:
            resp = ce.get_cost_and_usage(**request)
            results += resp["ResultsByTime"]
            if not resp.get("NextPageToken"):
                return results
            request["NextPageToken"] = resp["NextPageToken"]

    results = all_results(
        dict(
            TimePeriod={"Start": start.isoformat(), "End": end.isoformat()},
            Granularity="MONTHLY",
            Metrics=["UnblendedCost"],
            Filter=tag_filter(args.tag_value),
            GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
        )
    )
    egress = None
    if args.egress_days:
        egress = summarize_egress(
            all_results(egress_request(*egress_window(today, args.egress_days))),
            args.tag_value,
        )

    budget = None
    try:
        account = session.client("sts").get_caller_identity()["Account"]
        resp = session.client("budgets", region_name="us-east-1").describe_budget(
            AccountId=account, BudgetName=args.budget_name
        )
        budget = budget_from_response(resp["Budget"])
    except ClientError as e:
        if _error_code(e) != "NotFoundException":
            raise

    bucket = os.getenv("BUCKET_NAME") or None
    bucket_tags = None
    if bucket:
        try:
            bucket_tags = session.client("s3").get_bucket_tagging(Bucket=bucket)[
                "TagSet"
            ]
        except ClientError as e:
            if _error_code(e) != "NoSuchTagSet":
                raise
            bucket_tags = []

    print(
        format_report(
            summarize(results),
            args.tag_value,
            budget=budget,
            budget_name=args.budget_name,
            bucket=bucket,
            bucket_tags=bucket_tags,
            egress=egress,
        )
    )


if __name__ == "__main__":
    main()
