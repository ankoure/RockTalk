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

output "batch_instance_id" {
  value       = aws_instance.batch.id
  description = "The batch runner (rocktalk/batch_run.py finds it by tag). Shell: aws ssm start-session --target <this>"
}

output "batch_public_ip" {
  value       = aws_eip.batch.public_ip
  description = "The batch runner's Elastic IP. Allow it (/32) in the Crunchy Bridge firewall, as for the API box."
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
