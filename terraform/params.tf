# The box's .env, which deploy/deploy.sh writes on every deploy from these
# parameters, so a replaced box needs nothing pasted in by hand:
#   /<name>/settings           non-secret settings, from the variables below
#   /<name>/connection-string  SecureString, with a password Terraform generates
#   /<name>/origin-verify      SecureString: the X-Origin-Verify value CloudFront
#                              sends (cdn.tf) and Caddy checks (deploy/Caddyfile)
#   /<name>/tiles-signing-key  SecureString, only with tiles_require_login
#                              (tile_signing.tf)
#
# The password must also be set on the rocktalk_api role itself; docs/deploy.md
# has the command. Letters and digits only, so it needs no escaping in the URL.

resource "random_password" "db" {
  length  = 40
  special = false
}

locals {
  param_prefix = "/${var.name}"
  api_settings = merge({
    BUCKET_NAME         = var.data_bucket
    AWS_REGION          = var.region
    SITE_ADDRESS        = local.origin_domain # the box's own name (network.tf)
    DUCKDB_MEMORY_LIMIT = var.duckdb_memory_limit
    REPORT_MAX_AREA_KM2 = var.report_max_area_km2
    # Login tokens (auth.tf): the user pool that issues them, and the app
    # client they must be for.
    AUTH_ISSUER   = "https://${aws_cognito_user_pool.users.endpoint}"
    AUTH_AUDIENCE = aws_cognito_user_pool_client.web.id
    # Report jobs (#185): POST /reports queues them for the Lambda worker
    # (report_worker.tf). If extra_report_worker_env changes the worker's
    # REPORT_JOB_*_KM2 caps, set the same in extra_api_env.
    REPORT_QUEUE_URL = aws_sqs_queue.report_jobs.url
  }, local.tiles_signing_settings, var.extra_api_env)
}

resource "aws_ssm_parameter" "settings" {
  name        = "${local.param_prefix}/settings"
  description = "Non-secret lines of the API's .env (written by deploy/deploy.sh)"
  type        = "String"
  value       = join("\n", [for k, v in local.api_settings : "${k}=${v}"])
}

resource "aws_ssm_parameter" "connection_string" {
  name        = "${local.param_prefix}/connection-string"
  description = "CONNECTION_STRING for the API, as the read-only ${var.db_user} role"
  type        = "SecureString"
  value       = "postgresql://${var.db_user}:${random_password.db.result}@${var.db_host}:5432/${var.db_name}?options=-csearch_path%3Drocktalk,public"
}

# Rotating it: terraform apply -replace=random_password.origin_verify, then
# deploy. CloudFront switches first, so the site answers 403 until the deploy
# has restarted Caddy with the new value.
resource "random_password" "origin_verify" {
  length  = 40
  special = false
}

resource "aws_ssm_parameter" "origin_verify" {
  name        = "${local.param_prefix}/origin-verify"
  description = "X-Origin-Verify: CloudFront sends it to the box, and Caddy answers 403 without it"
  type        = "SecureString"
  value       = random_password.origin_verify.result
}
