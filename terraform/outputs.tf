output "url" {
  value = "https://${var.domain_name}"
}

output "public_ip" {
  value       = aws_eip.api.public_ip
  description = "The box's Elastic IP. Allow it (/32) in the Crunchy Bridge firewall if the cluster restricts by IP."
}

output "instance_id" {
  value       = aws_instance.api.id
  description = "Shell on the box: aws ssm start-session --target <this>"
}

output "ecr_repository_url" {
  value = aws_ecr_repository.api.repository_url
}

output "deploy_role_arn" {
  value       = aws_iam_role.deploy.arn
  description = "Set as the GitHub repo variable AWS_DEPLOY_ROLE_ARN."
}

output "db_password" {
  value       = random_password.db.result
  sensitive   = true
  description = "Password of the read-only DB role; docs/deploy.md sets it on the role without printing it."
}

output "cost_alerts_topic_arn" {
  value       = aws_sns_topic.cost_alerts.arn
  description = "SNS topic the cost budget and anomaly alerts publish to. `aws sns publish` a test message to check the email arrives."
}

output "ops_alerts_topic_arn" {
  value       = aws_sns_topic.ops_alerts.arn
  description = "SNS topic (us-east-1) the uptime alarm publishes to, and future report-job and CloudFront alarms should. `aws sns publish` a test message to check the email arrives."
}

output "health_check_id" {
  value       = aws_route53_health_check.api.id
  description = "Route 53 health check on /readyz. Its status: aws route53 get-health-check-status --health-check-id <this>"
}

output "batch_launch_template" {
  value       = aws_launch_template.batch.name
  description = "What rocktalk/batch_run.py launches the batch runner from; it terminates itself when idle. Shell on a running one: aws ssm start-session --target <instance id from batch_run.py status>"
}

output "report_queue_url" {
  value       = aws_sqs_queue.report_jobs.url
  description = "Where report jobs go (rocktalk/report_jobs.py finds it by name)."
}

output "report_worker_function" {
  value       = aws_lambda_function.worker.function_name
  description = "Set as the GitHub repo variable REPORT_WORKER_FUNCTION, and deploy-api.yml deploys the worker too."
}

output "report_worker_repository_url" {
  value = aws_ecr_repository.worker.repository_url
}
