"""Report what RockTalk costs on AWS: spend per month and by service, the budget's state and forecast, and whether the data bucket is tagged.

Spend is what Cost Explorer attributes to the tag project=rocktalk, which
Terraform puts on everything it manages (terraform/cost_monitoring.tf;
docs/deploy.md, "Costs"). Tag data lags about a day, and figures for the
current month are estimates until AWS closes it.

A run makes one Cost Explorer call, which AWS bills at $0.01 (more if the
answer is paginated). The budget, whose forecast this shows, and the bucket
check are free. AWS_PROFILE and BUCKET_NAME come from .env.

    uv run python rocktalk/cost_report.py
    uv run python rocktalk/cost_report.py --months 6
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
        months.append(Month(start=start, total=sum(v for _, v in services),
                            estimated=acc["estimated"], services=services))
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
    tags = [t for t in tag_set if t["Key"] != TAG_KEY] + [{"Key": TAG_KEY, "Value": tag_value}]
    return (f"aws s3api put-bucket-tagging --bucket {bucket} "
            f"--tagging '{json.dumps({'TagSet': tags}, separators=(',', ':'))}'")


def _usd(x: float) -> str:
    return f"${x:,.2f}"


def format_report(months: list[Month], tag_value: str, *,
                  budget: Budget | None, budget_name: str,
                  bucket: str | None, bucket_tags: list[dict] | None) -> str:
    lines = [f"AWS spend tagged {TAG_KEY}={tag_value}, from Cost Explorer "
             "(tag data lags about a day)", ""]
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
        lines += ["", f"No spend tagged {TAG_KEY}={tag_value} in these months yet. "
                      "Cost Explorer shows a tag's spend about a day after the tag "
                      "is applied, and doesn't count spend from before it."]

    lines.append("")
    if budget is None:
        lines.append(f"Budget {budget_name}: not found. terraform/cost_monitoring.tf "
                     "creates it; it also gives the month's forecast.")
    else:
        pct = 100 * budget.actual / budget.limit if budget.limit else 0
        forecast = (f"forecast {_usd(budget.forecast)} for the month"
                    if budget.forecast is not None else "no forecast yet (not enough history)")
        lines.append(f"Budget {budget.name}: {_usd(budget.actual)} of {_usd(budget.limit)} "
                     f"spent ({pct:.0f}%), {forecast}.")

    if bucket is None:
        lines.append("Data bucket: BUCKET_NAME isn't set, so its tag wasn't checked.")
    elif bucket_tags is not None and has_tag(bucket_tags, tag_value):
        lines.append(f"Data bucket {bucket}: tagged {TAG_KEY}={tag_value}.")
    else:
        lines += [f"Data bucket {bucket}: not tagged {TAG_KEY}={tag_value}, so its "
                  "S3 cost isn't counted above. Tag it with:",
                  "  " + tagging_command(bucket, bucket_tags or [], tag_value)]
    return "\n".join(lines)


def _error_code(e) -> str:
    return e.response.get("Error", {}).get("Code", "")


def main(argv=None):
    import boto3
    from botocore.exceptions import ClientError
    from dotenv import load_dotenv
    load_dotenv()

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--months", type=int, default=3,
                    help="calendar months to show, the current one included (default 3)")
    ap.add_argument("--tag-value", default=DEFAULT_TAG_VALUE,
                    help=f"value of the {TAG_KEY!r} tag to report on (default %(default)s)")
    ap.add_argument("--budget-name", default=DEFAULT_BUDGET,
                    help="AWS budget to show (default %(default)s)")
    args = ap.parse_args(argv)
    if args.months < 1:
        ap.error("--months must be at least 1")

    profile = os.getenv("AWS_PROFILE") or None
    session = boto3.Session(profile_name=profile) if profile else boto3.Session()

    # Cost Explorer works in UTC days.
    today = dt.datetime.now(dt.timezone.utc).date()
    start, end = month_window(today, args.months)
    ce = session.client("ce", region_name="us-east-1")
    request = dict(TimePeriod={"Start": start.isoformat(), "End": end.isoformat()},
                   Granularity="MONTHLY", Metrics=["UnblendedCost"],
                   Filter=tag_filter(args.tag_value),
                   GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}])
    results = []
    while True:
        resp = ce.get_cost_and_usage(**request)
        results += resp["ResultsByTime"]
        if not resp.get("NextPageToken"):
            break
        request["NextPageToken"] = resp["NextPageToken"]

    budget = None
    try:
        account = session.client("sts").get_caller_identity()["Account"]
        resp = session.client("budgets", region_name="us-east-1").describe_budget(
            AccountId=account, BudgetName=args.budget_name)
        budget = budget_from_response(resp["Budget"])
    except ClientError as e:
        if _error_code(e) != "NotFoundException":
            raise

    bucket = os.getenv("BUCKET_NAME") or None
    bucket_tags = None
    if bucket:
        try:
            bucket_tags = session.client("s3").get_bucket_tagging(Bucket=bucket)["TagSet"]
        except ClientError as e:
            if _error_code(e) != "NoSuchTagSet":
                raise
            bucket_tags = []

    print(format_report(summarize(results), args.tag_value, budget=budget,
                        budget_name=args.budget_name, bucket=bucket,
                        bucket_tags=bucket_tags))


if __name__ == "__main__":
    main()
