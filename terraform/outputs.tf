output "url" {
  value = "https://${var.domain_name}"
}

output "origin_url" {
  value       = "https://${local.origin_domain}"
  description = "The box, behind CloudFront. Answers 403 to anything without CloudFront's X-Origin-Verify header."
}

output "distribution_id" {
  value       = aws_cloudfront_distribution.site.id
  description = "TILES_DISTRIBUTION_ID: build_tiles.py --upload invalidates the tiles here. /rocktalk-batch/settings has it too."
}

output "archives_key_pair_id" {
  description = "CloudFront public key that checks the raw downloads' signed URLs (ROCKTALK_CDN_KEY_PAIR_ID)"
  value       = aws_cloudfront_public_key.archives.id
}

output "distribution_domain_name" {
  value       = aws_cloudfront_distribution.site.domain_name
  description = "The distribution's own *.cloudfront.net name, which the site's alias records point at."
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
  description = "What rocktalk/ops/batch_run.py launches the batch runner from; it terminates itself when idle. Shell on a running one: aws ssm start-session --target <instance id from batch_run.py status>"
}

output "report_queue_url" {
  value       = aws_sqs_queue.report_jobs.url
  description = "Where report jobs go (rocktalk/ops/report_jobs.py finds it by name)."
}

output "report_worker_function" {
  value       = aws_lambda_function.worker.function_name
  description = "Set as the GitHub repo variable REPORT_WORKER_FUNCTION, and deploy-api.yml deploys the worker too."
}

output "report_worker_repository_url" {
  value = aws_ecr_repository.worker.repository_url
}

output "web_bucket" {
  value       = aws_s3_bucket.web.id
  description = "The web app's bucket; web/deploy.sh reads it from /<name>/web-settings"
}

output "auth_issuer" {
  value       = "https://${aws_cognito_user_pool.users.endpoint}"
  description = "The user pool's issuer URL: AUTH_ISSUER for the API and rocktalk/ops/login.py."
}

output "auth_client_id" {
  value       = aws_cognito_user_pool_client.web.id
  description = "The app client: AUTH_AUDIENCE for the API, AUTH_CLIENT_ID for rocktalk/ops/login.py."
}

output "auth_login_url" {
  value       = "${local.auth_domain_url}/login?client_id=${aws_cognito_user_pool_client.web.id}&response_type=code&redirect_uri=${urlencode(var.auth_callback_urls[0])}"
  description = "The managed login page, to look at. Logging in for real goes through rocktalk/ops/login.py or the web app, which add PKCE."
}

output "google_redirect_uri" {
  value       = "${local.auth_domain_url}/oauth2/idpresponse"
  description = "Add this to the Google OAuth client's authorized redirect URIs, and its https://<domain> part to the client's authorized JavaScript origins."
}
