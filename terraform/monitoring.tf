# --- Monitoring: uptime, report jobs and CloudFront's errors (#194) -------- #
#
# Every alarm here emails the rocktalk-ops-alerts topic. docs/deploy.md,
# "Monitoring", says what each one means and where to look.
#
# --- Uptime: a Route 53 health check on /readyz, and an alarm --------------- #
#
# Route 53 checkers in three regions fetch https://<domain_name>/api/readyz every
# 30 s. /readyz (rocktalk/api/ready.py) answers 200 only when the API can
# reach Postgres and S3, so the check fails when the box, Caddy or the API
# container is down, and when the database or the bucket is unreachable.
# /healthz stays a liveness check for Docker: a database outage shouldn't
# restart the container.
#
# The check resolves domain_name rather than pinning the Elastic IP, so once
# CloudFront serves the name (#183) it goes through CloudFront, as customers do.
#
# Timing: a checker calls the endpoint unhealthy after 3 failures in a row
# (60–90 s), and the alarm fires on the first minute the check as a whole is
# unhealthy (fewer than 18% of checkers see it healthy). An outage reaches the
# inbox in about 3–4 minutes. A deploy's ~15 s restart is too short to trip
# it. The alarm emails again when the check recovers.
#
# Cost: $1.00 a month for HTTPS on the health check (the basic check is one
# of Route 53's 50 free for AWS endpoints, else $0.50). Each alarm is $0.10 a
# month past CloudWatch's 10 free, which the whole account shares.

# Its own topic, not rocktalk-cost-alerts: outages and recoveries arrive
# minutes apart and want attention now, and this one can go to a different
# address (ops_alert_email). Like the cost topic, its email subscription
# delivers nothing until AWS's confirmation email is clicked. The default
# topic policy lets this account publish, which covers CloudWatch alarms and
# a test `aws sns publish`; a service such as EventBridge would need a
# statement of its own, as the cost topic has for Budgets.
resource "aws_sns_topic" "ops_alerts" {
  provider = aws.us_east_1
  name     = "${local.project}-ops-alerts"
}

resource "aws_sns_topic_subscription" "ops_alerts_email" {
  provider  = aws.us_east_1
  topic_arn = aws_sns_topic.ops_alerts.arn
  protocol  = "email"
  endpoint  = coalesce(var.ops_alert_email, var.cost_alert_email)
}

resource "aws_route53_health_check" "api" {
  # Under /api: the site's other paths are the web app, which always answers.
  resource_path = "/api/readyz"
  fqdn          = var.domain_name
  type          = "HTTPS"
  port          = 443
  # Caddy picks its certificate by SNI and refuses a handshake without one.
  enable_sni        = true
  request_interval  = 30
  failure_threshold = 3
  # The fewest Route 53 allows. Every checker in every region probes each
  # interval; three regions are enough to tell an outage from one region's
  # network trouble. /readyz reuses its result for 10 s however many ask.
  regions = ["us-east-1", "us-west-2", "eu-west-1"]

  tags = { Name = "${var.name} /readyz" }
}

resource "aws_cloudwatch_metric_alarm" "api_down" {
  provider   = aws.us_east_1
  alarm_name = "${var.name}-down"
  alarm_description = join(" ", [
    "https://${var.domain_name}/api/readyz is failing Route 53's health checks:",
    "the box, Caddy or the API container is down, or the API can't reach Postgres or S3.",
    "curl it; the body names the check that failed.",
    "See docs/deploy.md, Monitoring.",
  ])
  namespace   = "AWS/Route53"
  metric_name = "HealthCheckStatus"
  dimensions  = { HealthCheckId = aws_route53_health_check.api.id }
  # 1 healthy, 0 unhealthy. Route 53 publishes it every minute.
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 1
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  alarm_actions       = [aws_sns_topic.ops_alerts.arn]
  ok_actions          = [aws_sns_topic.ops_alerts.arn]
}

# --- Report jobs (#185, #186) ----------------------------------------------- #
#
# A job ends in one of three ways that need a look:
#
# - Failed, and recorded so: rejected, out of time, its release pruned, or an
#   unexpected error on its last attempt. The worker logs one "report job
#   failed" line for each (FAILED_LOG in rocktalk/api/lambda_worker.py), a
#   metric filter counts them, and report_jobs_failed emails on the first.
# - Never recorded: the function crashed, ran out of memory or hit Lambda's
#   time limit. report_worker_errors emails at once. SQS retries the message,
#   so it may still finish.
# - Dead-lettered: every attempt failed. report_dead_letters emails, and stays
#   in alarm until the dead-letter queue is emptied.
#
# report_worker_slow warns when a job comes close to the time limit, before
# jobs start failing on it.
#
# Their metrics are in var.region, the worker's, and an alarm can only notify
# a topic in its own region. The topic is in us-east-1, as var.region is.
#
# Cost: the four alarms. The failed-jobs metric is billed only for the hours
# a job fails in, so it costs nearly nothing.

resource "aws_cloudwatch_log_metric_filter" "report_jobs_failed" {
  name           = "${local.worker_queue_name}-failed"
  log_group_name = aws_cloudwatch_log_group.worker.name
  pattern        = "\"report job failed\""

  metric_transformation {
    namespace = "RockTalk"
    name      = "ReportJobsFailed"
    value     = "1"
    unit      = "Count"
  }
}

resource "aws_cloudwatch_metric_alarm" "report_jobs_failed" {
  alarm_name = "${local.worker_queue_name}-failed"
  alarm_description = join(" ", [
    "A report job failed.",
    "The worker's log has a \"report job failed\" line with the job's id and error:",
    "aws logs filter-log-events --log-group-name ${aws_cloudwatch_log_group.worker.name} --filter-pattern '\"report job failed\"'.",
    "See docs/deploy.md, Monitoring.",
  ])
  namespace   = aws_cloudwatch_log_metric_filter.report_jobs_failed.metric_transformation[0].namespace
  metric_name = aws_cloudwatch_log_metric_filter.report_jobs_failed.metric_transformation[0].name
  statistic   = "Sum"
  # Each minute with a failure is in alarm, and the next without one is OK
  # again, quietly: so one email per failure, or per burst of them.
  period              = 60
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.ops_alerts.arn]

  lifecycle {
    precondition {
      condition     = var.region == "us-east-1"
      error_message = "The report job alarms notify rocktalk-ops-alerts, which is in us-east-1, and an alarm can only notify a topic in its own region. Give them a topic in var.region."
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "report_worker_errors" {
  alarm_name = "${local.worker_name}-errors"
  alarm_description = join(" ", [
    "The report worker failed outside a job's own error handling:",
    "an error while starting up, out of memory, or Lambda's time limit.",
    "SQS retries the job, and dead-letters it after the last attempt.",
    "The log group ${aws_cloudwatch_log_group.worker.name} has the traceback or Lambda's REPORT line.",
    "See docs/deploy.md, Monitoring.",
  ])
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = local.worker_name }
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.ops_alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "report_worker_slow" {
  alarm_name = "${local.worker_name}-slow"
  alarm_description = join(" ", [
    "A report job ran more than 75% of the worker's ${var.report_worker_timeout_s} s time limit.",
    "Jobs that big will start failing on it: raise report_worker_timeout_s or",
    "report_worker_memory_mb, or lower the jobs' area caps.",
    "See docs/deploy.md, Monitoring.",
  ])
  namespace           = "AWS/Lambda"
  metric_name         = "Duration"
  dimensions          = { FunctionName = local.worker_name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.report_worker_timeout_s * 1000 * 0.75 # ms
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.ops_alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "report_dead_letters" {
  alarm_name = "${local.worker_queue_name}-dead-letters"
  alarm_description = join(" ", [
    "${aws_sqs_queue.report_jobs_dlq.name} has messages: report jobs that failed every attempt.",
    "It stays in alarm until the queue is emptied, so further dead letters don't email:",
    "read them, then redrive or purge the queue.",
    "See docs/deploy.md, Monitoring.",
  ])
  namespace   = "AWS/SQS"
  metric_name = "ApproximateNumberOfMessagesVisible"
  dimensions  = { QueueName = aws_sqs_queue.report_jobs_dlq.name }
  statistic   = "Maximum"
  # SQS publishes every minute while a queue is active, as one holding
  # messages is; it stops 6 hours after the queue was last emptied and
  # touched. 5 minutes rides out a gap, which would otherwise read as empty,
  # go OK and email again on the next datapoint.
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.ops_alerts.arn]
}

# --- CloudFront's 5xx rate (#183) ------------------------------------------- #
#
# Errors the health check doesn't see: an endpoint answering 500, origin
# timeouts (504), the tiles' S3 origin, or POST /api/reports answering 503
# when it can't queue a job. Every request through the distribution counts,
# the web app's proxied ones (Vercel) and Route 53's checks included. The
# checks are most of the traffic, about 11 requests a minute, so a handful of
# failing requests is a few percent.
#
# A deploy's ~15 s restart makes a 5-minute average of 2–4%, so it takes 5%
# for two 5-minute periods in a row: an email about 10 minutes into the
# errors. An outage trips this alarm as well as rocktalk-api-down.
#
# CloudFront publishes its metrics only in us-east-1, with Region = Global.
# 5xxErrorRate is one of its free default metrics.
resource "aws_cloudwatch_metric_alarm" "cloudfront_5xx" {
  provider   = aws.us_east_1
  alarm_name = "${local.project}-cloudfront-5xx"
  alarm_description = join(" ", [
    "More than 5% of requests to https://${var.domain_name} got a 5xx, for 10 minutes.",
    "CloudFront's standard logs aren't on. For the API, uvicorn's access log on the box names the paths:",
    "cd /opt/rocktalk && sudo docker compose logs --since 1h api | grep '\" 5[0-9][0-9]'.",
    "See docs/deploy.md, Monitoring.",
  ])
  namespace   = "AWS/CloudFront"
  metric_name = "5xxErrorRate"
  dimensions = {
    DistributionId = aws_cloudfront_distribution.site.id
    Region         = "Global"
  }
  statistic           = "Average" # percent of requests
  period              = 300
  evaluation_periods  = 2
  datapoints_to_alarm = 2
  comparison_operator = "GreaterThanThreshold"
  threshold           = 5
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.ops_alerts.arn]
  ok_actions          = [aws_sns_topic.ops_alerts.arn]
}
