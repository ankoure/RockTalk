# AWS side of the RockTalk API deployment (docs/deploy.md): the CloudFront
# distribution the site is served through (cdn.tf), the EC2 box behind Caddy
# that it forwards the API to, the box's Elastic IP and DNS records, the ECR
# repository the deploy-api workflow pushes to, the instance and GitHub deploy
# roles, and the Parameter Store entries the box builds its .env from.
#
#   terraform -chdir=terraform init
#   terraform -chdir=terraform apply -var aws_profile=admin

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
    dns = {
      source  = "hashicorp/dns"
      version = "~> 3.4"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
  }
  # State is local (terraform.tfstate, gitignored), as in the rail-archiver
  # repo. It holds the API's generated database password, so keep it private.
}

provider "aws" {
  region = var.region
  # Creating the IAM roles needs more than PowerUserAccess; use the admin profile.
  profile = var.aws_profile

  default_tags {
    tags = {
      project   = local.project
      managedby = "terraform"
    }
  }
}

# CloudFront's certificate, its WAF web ACL and its pricing plan live in
# us-east-1 whatever var.region is (cdn.tf). So do Route 53 health-check
# metrics and CloudFront's, so alarms on them, and the SNS topic they notify,
# are created there too (monitoring.tf).
provider "aws" {
  alias   = "us_east_1"
  region  = "us-east-1"
  profile = var.aws_profile

  default_tags {
    tags = {
      project   = local.project
      managedby = "terraform"
    }
  }
}

locals {
  # The project tag on every resource here. The cost budget and anomaly
  # monitor (cost_monitoring.tf) filter on it, so it is defined once.
  project = "rocktalk"
}

data "aws_caller_identity" "current" {}
