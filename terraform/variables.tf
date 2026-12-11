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
  description = "Hostname the site is served at, through CloudFront (cdn.tf). The box itself is origin.<this>, the name Caddy gets its TLS certificate for."
}

variable "route53_zone" {
  type        = string
  default     = "gtfscast.com"
  description = "Public Route 53 zone that holds domain_name. The domain must be delegated to it: plan fails if public DNS names other nameservers (andrewkoure.com, for one, is served by Vercel)."
}

variable "cloudfront_free_plan" {
  type        = bool
  default     = false
  description = <<-EOT
    Put the distribution on CloudFront's flat-rate Free plan: $0 a month, 1M
    requests and 100 GB included, and no overage charges. It adds the WAF web
    ACL the plan requires, which costs about $5 a month off the plan. Off (pay
    as you go), the always-free tier's 1 TB and 10M requests a month cover
    today's traffic anyway. docs/deploy.md, "CloudFront pricing".
  EOT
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
  description = "Postgres host (Crunchy Bridge) for the API: the internal i.<cluster> host, which the box reaches over the VPC peering (db_network.tf). The p.<cluster> host in .env goes over the internet instead, through the Crunchy Bridge firewall's allowlist."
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
  type        = string
  default     = "t4g.small"
  description = <<-EOT
    2 GB. It has the same CPU as a t4g.medium (2 vCPU at a 20% baseline, 24 credits an
    hour), and the box averages 1% CPU, so only memory differs. With DuckDB at 512MB the
    API peaked at 0.76 GB on the interactive endpoints and 1.25 GB on a 975 km²
    /report?geometry=true (docs/deploy.md, Measured, #193). Changing it stops and starts
    the box in place.
  EOT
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
  default = "512MB" # compose.yaml caps the API container at 1536m
}

variable "report_max_area_km2" {
  type        = string
  default     = "500"
  description = "Largest bbox /report?geometry=true accepts (REPORT_MAX_AREA_KM2; the API's own default is 1000). 500 km² peaked the API at about 0.9 GB, which leaves room on a t4g.small; 1,000 km² peaked at 1.25 GB."
}

variable "tiles_require_login" {
  type        = bool
  default     = false
  description = "Let only signed-in users read the map tiles, with CloudFront signed cookies (tile_signing.tf, #184). For when #181 puts exploring the map behind a login. Deploy after applying."
}

variable "extra_api_env" {
  type        = map(string)
  default     = {}
  description = "More settings for the API's .env, e.g. { REPORT_SUMMARY_MAX_AREA_KM2 = \"100000\" }. Applied on the next deploy."
}

variable "cost_alert_email" {
  type        = string
  description = "Email address the cost budget and anomaly alerts go to (cost_monitoring.tf). After apply, AWS sends a confirmation email; nothing is delivered until it is clicked."
}

variable "ops_alert_email" {
  type        = string
  default     = null
  description = "Email address the uptime alarm goes to (monitoring.tf). Null sends it to cost_alert_email. AWS sends a confirmation email after apply; nothing is delivered until it is clicked."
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
  description = "The batch runner's disk: its S3 cache (40 GB), expanded archives and tile scratch. It goes when the box does, so it's billed only while a batch runs (100 GB: about $0.01 an hour)."
}

variable "batch_idle_minutes" {
  type        = number
  default     = 20
  description = "The batch runner powers itself off, which terminates it, after this long without a job."
}

variable "uv_version" {
  type        = string
  default     = "0.13.1"
  description = "uv release the batch runner installs; the one uv.lock is written by (as in the Dockerfile)."
}

variable "batch_launch_users" {
  type        = list(string)
  default     = []
  description = "IAM users who run rocktalk/ops/batch_run.py. Launching the runner passes its role to EC2 (iam:PassRole), which PowerUserAccess doesn't allow; these users get the rocktalk-batch-launch policy for it."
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
  default     = ["http://localhost:8765/callback", "http://localhost:5173/callback"]
  description = "Where the login pages may send a user back to with a code, besides the site's own /callback (auth.tf). The first is rocktalk/ops/login.py's (and the auth_login_url output's); the second is the web app's dev server (web/README.md). Cognito allows http only for localhost."
}

variable "auth_logout_urls" {
  type        = list(string)
  default     = ["http://localhost:5173/"]
  description = "Where the logout endpoint may send a user afterwards, besides the site's own / (auth.tf). The default is the web app's dev server."
}

variable "web_other_origins" {
  type        = list(string)
  default     = ["https://rocktalk.andrewkoure.com"]
  description = "Other hosts that serve the web app besides domain_name, such as its Vercel project (web/vercel.json, which passes /api and /tiles through to domain_name). Cognito may send people back to each one's /callback and / (auth.tf). No trailing slash. Vercel's preview URLs change with each deploy, so they can't sign in."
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

variable "report_worker_memory_mb" {
  type        = number
  default     = 4096
  description = "The report worker Lambda's memory (report_worker.tf). vCPUs scale with it. DuckDB gets 70% (DUCKDB_MEMORY_LIMIT). The Massachusetts summary peaked at 1.7 GB locally."
  validation {
    condition     = var.report_worker_memory_mb >= 3008 && var.report_worker_memory_mb <= 10240
    error_message = "Between 3008 and 10240 MB (#186)."
  }
}

variable "report_worker_tmp_mb" {
  type        = number
  default     = 2048
  description = "The report worker's /tmp (ephemeral storage). It holds DuckDB's spill and a job's files (#187), each uploaded and deleted before the next is written: the largest, a GeoJSON or GeoPackage of a 10,000 km² box of 1:24,000 maps, can run to a few hundred MB. Beyond Lambda's free 512 MB it costs about $0.00000003 per GB-second."
  validation {
    condition     = var.report_worker_tmp_mb >= 512 && var.report_worker_tmp_mb <= 10240
    error_message = "Between 512 and 10240 MB."
  }
}

variable "report_worker_timeout_s" {
  type        = number
  default     = 900
  description = "The report worker's time limit, at most Lambda's 15 minutes. The worker stops a job 20 s before it and marks it failed."
  validation {
    condition     = var.report_worker_timeout_s >= 60 && var.report_worker_timeout_s <= 900
    error_message = "Between 60 and 900 seconds."
  }
}

variable "report_worker_concurrency" {
  type        = number
  default     = 2
  description = "Most report jobs running at once: the function's reserved concurrency and the queue's maximum concurrency. Each holds at most one Postgres connection; it also caps the cost."
  validation {
    condition     = var.report_worker_concurrency >= 2
    error_message = "At least 2, the smallest maximum concurrency an SQS event source takes."
  }
}

variable "report_worker_max_attempts" {
  type        = number
  default     = 2
  description = "Runs of a failing report job before it goes to the dead-letter queue (the queue's maxReceiveCount). Bad parameters and timeouts aren't retried."
}

variable "report_worker_subnets" {
  type = map(string)
  default = {
    "us-east-1a" = "172.31.112.0/24"
    "us-east-1b" = "172.31.113.0/24"
  }
  description = "The report worker's private subnets in the default VPC: availability zone => CIDR. Lambda doesn't support the zone use1-az3, which is us-east-1e in this account. The default VPC's /20s end at 172.31.95.255, and the unmanaged RDS-Pvt-* subnets take 172.31.96-101.0/24."
}

variable "crunchy_peering_connection_id" {
  type        = string
  default     = "pcx-098af527123f52318"
  description = "The VPC peering with Crunchy Bridge's network (#196). Made in Crunchy's dashboard, not by Terraform."
}

variable "crunchy_cidr" {
  type        = string
  default     = "172.18.0.0/20"
  description = "Crunchy Bridge's network, at the other end of the peering."
}

variable "report_worker_db_host" {
  type        = string
  default     = null
  description = "Postgres host for the report worker. Null: db_host with i. in place of p., Crunchy Bridge's internal host, which resolves only inside the peered VPC."
}

variable "extra_report_worker_env" {
  type        = map(string)
  default     = {}
  description = "More environment for the report worker, e.g. { DUCKDB_THREADS = \"8\", REPORT_JOB_MAX_AREA_KM2 = \"20000\" } (rocktalk/api/lambda_worker.py)."
}
