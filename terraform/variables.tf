variable "region" {
  type    = string
  default = "us-east-1" # where Crunchy Bridge and the data bucket are
}

variable "aws_profile" {
  type        = string
  default     = null
  description = "AWS named profile for the provider. It must be able to create IAM roles (admin; PowerUserAccess can't). Null uses the default credential chain."
}

variable "name" {
  type        = string
  default     = "rocktalk-api"
  description = "Name of the instance, ECR repository, roles and security group, the Application tag the deploy workflow finds the box by, and the Parameter Store prefix (/<name>/...). deploy-api.yml has the same value in env.NAME."
}

variable "domain_name" {
  type        = string
  default     = "rocktalk.gtfscast.com"
  description = "Hostname the API is served at. Caddy gets its TLS certificate."
}

variable "route53_zone" {
  type        = string
  default     = "gtfscast.com"
  description = "Public Route 53 zone that holds domain_name. The domain must be delegated to it: plan fails if public DNS names other nameservers (andrewkoure.com, for one, is served by Vercel)."
}

variable "github_repository" {
  type        = string
  default     = "ankoure/RockTalk"
  description = "owner/repo that deploys, for descriptions. The trust policy matches github_oidc_subject_prefix."
}

variable "github_oidc_subject_prefix" {
  type        = string
  default     = "repo:ankoure@50218177/RockTalk@771699367"
  description = <<-EOT
    The start of the `sub` claim in this repo's GitHub OIDC tokens. The repo uses
    GitHub's immutable subjects, with the owner and repo IDs, which survive renames
    and transfers, unlike the `repo:ankoure/RockTalk` form older repos send. Check it with
      gh api repos/ankoure/RockTalk/actions/oidc/customization/sub
  EOT
}

variable "create_github_oidc_provider" {
  type        = bool
  default     = false
  description = "An account has one GitHub OIDC provider; other repos' deploy roles already use it. Set true only if the account has none."
}

variable "data_bucket" {
  type        = string
  description = "S3 bucket holding the feature parquets (BUCKET_NAME in .env). The box may read features/* only."
}

variable "db_host" {
  type        = string
  description = "Postgres host (Crunchy Bridge), from CONNECTION_STRING in .env."
}

variable "db_name" {
  type    = string
  default = "surficialgeology"
}

variable "db_user" {
  type        = string
  default     = "rocktalk_api"
  description = "The read-only role deploy/api_role.sql creates. Terraform generates its password; docs/deploy.md has the command that sets it."
}

variable "instance_type" {
  type    = string
  default = "t4g.medium" # 4 GB: a cap-sized /report peaked the API container at 1.6 GB
}

variable "root_volume_gb" {
  type    = number
  default = 30 # AL2023 + Docker + two image versions (~2 GB each) + swap
}

variable "availability_zone" {
  type    = string
  default = "us-east-1a"
}

variable "compose_version" {
  type        = string
  default     = "v5.6.1"
  description = "docker compose plugin release (AL2023's docker package doesn't include it)."
}

variable "duckdb_memory_limit" {
  type    = string
  default = "1GB" # compose.yaml caps the API container at 3g
}

variable "extra_api_env" {
  type        = map(string)
  default     = {}
  description = "More settings for the API's .env, e.g. { REPORT_MAX_AREA_KM2 = \"500\" }. Applied on the next deploy."
}

variable "cost_alert_email" {
  type        = string
  description = "Email address the cost budget and anomaly alerts go to (cost_monitoring.tf). After apply, AWS sends a confirmation email; nothing is delivered until it is clicked."
}

variable "monthly_cost_budget_usd" {
  type        = string
  default     = "50"
  description = "Monthly budget (USD) for spend tagged project=rocktalk. Expected spend is about $36 (docs/deploy.md, \"Costs\")."
}

variable "cost_anomaly_threshold_usd" {
  type        = string
  default     = "5"
  description = "Smallest dollar impact of a cost anomaly that sends an alert: about four days of normal spend."
}

variable "s3_egress_daily_alert_gb" {
  type        = string
  default     = "25"
  description = "Alert when the data bucket sends more than this many GB to the internet in one UTC day (cost_monitoring.tf). 25 GB is about $2.25."
}

variable "batch_instance_type" {
  type        = string
  default     = "m7g.4xlarge"
  description = "The batch runner (batch_runner.tf): 16 vCPU and 64 GB for parallel ingest shards and tile builds (tippecanoe peaked at 19.5 GB). About $0.65 an hour, only while a job runs."
}

variable "batch_root_volume_gb" {
  type        = number
  default     = 100
  description = "The batch runner's disk: its S3 cache (40 GB), expanded archives and tile scratch. $8 a month, stopped or not."
}

variable "batch_idle_minutes" {
  type        = number
  default     = 20
  description = "The batch runner powers itself off after this long without a job."
}

variable "uv_version" {
  type        = string
  default     = "0.13.1"
  description = "uv release the batch runner installs; the one uv.lock is written by (as in the Dockerfile)."
}

variable "extra_batch_env" {
  type        = map(string)
  default     = {}
  description = "More settings for batch jobs' .env, e.g. { MAX_DOWNLOAD_BYTES = \"8000000000\" }."
}

variable "auth_domain_prefix" {
  type        = string
  default     = "rocktalk"
  description = "The login pages' address: https://<this>.auth.<region>.amazoncognito.com (auth.tf). Unique per region across AWS, and it may not contain aws, amazon or cognito."
}

variable "auth_callback_urls" {
  type        = list(string)
  default     = ["http://localhost:8765/callback"]
  description = "Where the login pages may send a user back to with a code. The default is rocktalk/login.py's; the web app (#191) adds its own. Cognito allows http only for localhost."
}

variable "auth_logout_urls" {
  type        = list(string)
  default     = []
  description = "Where the logout endpoint may send a user afterwards (the web app, #191)."
}

variable "google_client_id" {
  type        = string
  default     = ""
  description = "OAuth client ID of a Google Cloud \"Web application\" client, for Google sign-in (auth.tf). Empty: email and password only. The client's authorized redirect URI is the google_redirect_uri output."
}

variable "google_client_secret" {
  type        = string
  default     = ""
  sensitive   = true
  description = "That Google OAuth client's secret. It ends up in the Terraform state, which is local and private."
}
