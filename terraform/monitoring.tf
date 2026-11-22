# --- Uptime monitoring: a Route 53 health check on /readyz, and an alarm --- #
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
# Not watched yet, because they don't exist: report jobs (#185, #186) and
# CloudFront's 5xx rate (#183). Their alarms belong here, on the same topic
# (docs/deploy.md, "Monitoring").
#
# Cost: $1.00 a month for HTTPS on the health check (the basic check is one
# of Route 53's 50 free for AWS endpoints, else $0.50), and $0.10 for the
# alarm.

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
