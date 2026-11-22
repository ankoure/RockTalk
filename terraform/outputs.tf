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

output "auth_issuer" {
  value       = "https://${aws_cognito_user_pool.users.endpoint}"
  description = "The user pool's issuer URL: AUTH_ISSUER for the API and rocktalk/login.py."
}

output "auth_client_id" {
  value       = aws_cognito_user_pool_client.web.id
  description = "The app client: AUTH_AUDIENCE for the API, AUTH_CLIENT_ID for rocktalk/login.py."
}

output "auth_login_url" {
  value       = "${local.auth_domain_url}/login?client_id=${aws_cognito_user_pool_client.web.id}&response_type=code&redirect_uri=${urlencode(var.auth_callback_urls[0])}"
  description = "The managed login page, to look at. Logging in for real goes through rocktalk/login.py or the web app, which add PKCE."
}

output "google_redirect_uri" {
  value       = "${local.auth_domain_url}/oauth2/idpresponse"
  description = "Add this to the Google OAuth client's authorized redirect URIs, and its https://<domain> part to the client's authorized JavaScript origins."
}
