# --- Cost monitoring: a budget and anomaly alerts for this project's spend -- #
#
# The AWS account is shared with other projects, so these filter on the
# project tag (local.project) that default_tags (main.tf) puts on every
# resource here. Both send their alerts to one SNS topic, with an email
# subscriber that has to be confirmed by clicking AWS's email after apply.
#
# What the filter counts and what it misses:
# - `project` must be an active cost-allocation tag. It is, account-wide, and
#   rail-archiver's Terraform owns that setting (aws_ce_cost_allocation_tag in
#   us-rail-peformance-archiver/terraform/cost_monitoring.tf). Don't declare it
#   here as well: two states would manage one account setting, and destroying
#   either would turn it off for both.
# - The data bucket isn't managed here. It is tagged by hand (docs/deploy.md,
#   "Costs"), and so must be anything else made outside Terraform.
# - Crunchy Bridge (Postgres) and Claude usage are billed outside AWS.
# - Tags only count from when they're applied, and the data lags about a day.

resource "aws_sns_topic" "cost_alerts" {
  name = "${local.project}-cost-alerts"
}

resource "aws_sns_topic_subscription" "cost_alerts_email" {
  topic_arn = aws_sns_topic.cost_alerts.arn
  protocol  = "email"
  endpoint  = var.cost_alert_email
}

# Budgets and Cost Anomaly Detection publish as AWS services, not as the
# caller, so the topic has to allow them explicitly.
resource "aws_sns_topic_policy" "cost_alerts" {
  arn = aws_sns_topic.cost_alerts.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AllowBudgetsPublish"
        Effect    = "Allow"
        Principal = { Service = "budgets.amazonaws.com" }
        Action    = "SNS:Publish"
        Resource  = aws_sns_topic.cost_alerts.arn
        Condition = {
          StringEquals = { "AWS:SourceAccount" = data.aws_caller_identity.current.account_id }
        }
      },
      {
        Sid       = "AllowCostAnomalyPublish"
        Effect    = "Allow"
        Principal = { Service = "costalerts.amazonaws.com" }
        Action    = "SNS:Publish"
        Resource  = aws_sns_topic.cost_alerts.arn
        Condition = {
          StringEquals = { "AWS:SourceAccount" = data.aws_caller_identity.current.account_id }
        }
      },
    ]
  })
}

# Expected spend is about $36 a month (docs/deploy.md, "Costs"). Alerts at 80%
# of the limit actually spent, and when AWS forecasts the month going over.
resource "aws_budgets_budget" "monthly" {
  name         = "${local.project}-monthly"
  budget_type  = "COST"
  limit_amount = var.monthly_cost_budget_usd
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_filter {
    # user:<tag key>$<value>. format() because "$${" would be a literal "${".
    name   = "TagKeyValue"
    values = [format("user:project$%s", local.project)]
  }

  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 80
    threshold_type            = "PERCENTAGE"
    notification_type         = "ACTUAL"
    subscriber_sns_topic_arns = [aws_sns_topic.cost_alerts.arn]
  }

  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 100
    threshold_type            = "PERCENTAGE"
    notification_type         = "FORECASTED"
    subscriber_sns_topic_arns = [aws_sns_topic.cost_alerts.arn]
  }

  depends_on = [aws_sns_topic_policy.cost_alerts]
}

# Catches a spike (a runaway request loop, egress from a popular map) within
# a day instead of at the end of the month.
resource "aws_ce_anomaly_monitor" "project" {
  name         = "${local.project}-cost-anomaly"
  monitor_type = "CUSTOM"
  monitor_specification = jsonencode({
    # AWS returns the whole Expression object, every other filter type null,
    # and the tag key with the "user:" prefix it adds. Writing it the same way
    # here keeps plan from destroying and recreating the monitor every time.
    # (ProductAttributes is newer than rail-archiver's copy of this block; the
    # provider reads it back too.)
    And               = null
    Or                = null
    Not               = null
    Dimensions        = null
    CostCategories    = null
    ProductAttributes = null
    Tags = {
      Key          = "user:project"
      Values       = [local.project]
      MatchOptions = ["EQUALS"]
    }
  })
}

resource "aws_ce_anomaly_subscription" "project" {
  name = "${local.project}-cost-anomaly-subscription"
  # An SNS subscriber must be IMMEDIATE (one alert per anomaly); only email
  # subscribers can take the DAILY or WEEKLY digests.
  frequency        = "IMMEDIATE"
  monitor_arn_list = [aws_ce_anomaly_monitor.project.arn]

  subscriber {
    type    = "SNS"
    address = aws_sns_topic.cost_alerts.arn
  }

  threshold_expression {
    dimension {
      key           = "ANOMALY_TOTAL_IMPACT_ABSOLUTE"
      values        = [tostring(var.cost_anomaly_threshold_usd)]
      match_options = ["GREATER_THAN_OR_EQUAL"]
    }
  }

  depends_on = [aws_sns_topic_policy.cost_alerts]
}

# S3 data transfer to the internet, per day. Pipeline scripts run on a
# workstation, outside AWS, so every object they read from the bucket is
# internet egress at $0.09/GB. Re-reads without a cache made it 4.5 GB on
# 2026-11-17, 174 GB on 11-18 and 552 GB on 11-19, unseen because the
# bucket wasn't tagged yet. This counts our tagged bucket only; it fires a few
# hours after the fact (Budgets refresh several times a day), so it is a
# backstop for whatever the workstation's own limits miss, not a brake.
resource "aws_budgets_budget" "s3_egress_daily" {
  name         = "${local.project}-s3-egress-daily"
  budget_type  = "USAGE"
  limit_amount = var.s3_egress_daily_alert_gb
  limit_unit   = "GB"
  time_unit    = "DAILY"

  cost_filter {
    # Usage budgets can't filter on Service, and the usage type
    # DataTransfer-Out-Bytes is shared with EC2 (the API box's responses),
    # so filter on S3's own usage type group instead.
    name   = "UsageTypeGroup"
    values = ["S3: Data Transfer - Internet (Out)"]
  }

  cost_filter {
    name   = "TagKeyValue"
    values = [format("user:project$%s", local.project)]
  }

  # Daily budgets have no forecast; alert on what was actually transferred.
  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 100
    threshold_type            = "PERCENTAGE"
    notification_type         = "ACTUAL"
    subscriber_sns_topic_arns = [aws_sns_topic.cost_alerts.arn]
  }

  depends_on = [aws_sns_topic_policy.cost_alerts]
}
