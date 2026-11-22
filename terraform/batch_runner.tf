# --- The batch runner: corpus-wide pipeline passes inside us-east-1 ------- #
#
# Scripts run on a workstation read the data bucket over the internet, at
# $0.09/GB (docs/deploy.md, "S3 egress"); on an instance in us-east-1 the same
# reads are free. This is one on-demand instance, stopped while idle:
#
# - rocktalk/batch_run.py finds it by its Application tag, starts it, ships
#   the current checkout's code through s3://<bucket>/batch/jobs/<id>/, and
#   runs a command there under systemd (deploy/batch/*.sh).
# - It powers itself off after var.batch_idle_minutes without a job.
# - Shell access is through SSM sessions only; there is no inbound rule.
# - Its Elastic IP has to be allowed once in the Crunchy Bridge firewall, as
#   the API box's is.
# - Its database password isn't in Terraform. /rocktalk-batch/connection-string
#   is put by hand (docs/deploy.md, "Batch runner"): a managed SecureString's
#   value would be copied into the local state on every refresh.
#
# Standing cost while stopped: the EBS volume (100 GB gp3, $8/month) and the
# Elastic IP ($3.65/month). Running: the instance's hourly price.

locals {
  batch_name         = "${local.project}-batch"
  batch_param_prefix = "/${local.batch_name}"
  batch_settings = merge({
    BUCKET_NAME          = var.data_bucket
    AWS_REGION           = var.region
    ROCKTALK_IN_AWS      = "1" # S3 reads are free here: no egress ledger or cap
    ROCKTALK_S3_CACHE    = "/srv/rocktalk/s3-cache"
    ROCKTALK_S3_CACHE_GB = "40"
    TMPDIR               = "/srv/rocktalk/tmp"
    # build_tiles.py --upload invalidates the CDN's copy of the tiles (cdn.tf).
    # rocktalk/pull_env.py copies this one to the workstation too.
    TILES_DISTRIBUTION_ID = aws_cloudfront_distribution.site.id
  }, var.extra_batch_env)
}

# Canonical's current Ubuntu 24.04 arm64 image (SSM agent preinstalled), for
# the same apt tippecanoe, tesseract and GDAL as the workstation.
data "aws_ssm_parameter" "ubuntu_noble_arm64" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id"
}

resource "aws_security_group" "batch" {
  name        = local.batch_name
  description = "Batch runner: no inbound; shell access through SSM sessions."
  vpc_id      = data.aws_vpc.default.id
  tags        = { Name = local.batch_name }
}

resource "aws_vpc_security_group_egress_rule" "batch_all" {
  security_group_id = aws_security_group.batch.id
  description       = "Postgres, S3, SSM, PyPI, apt"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_iam_role" "batch" {
  name               = local.batch_name
  assume_role_policy = data.aws_iam_policy_document.ec2_assume.json
}

resource "aws_iam_role_policy_attachment" "batch_ssm" {
  role       = aws_iam_role.batch.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "batch" {
  statement {
    sid       = "ReadTheBucket"
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::${var.data_bucket}/*"]
  }
  statement {
    sid       = "ListTheBucket" # s3_cache.py sync, batch_run.py list
    actions   = ["s3:ListBucket"]
    resources = ["arn:aws:s3:::${var.data_bucket}"]
  }
  statement {
    # Parquets (ingest_features.py, sort_feature_parquets.py), tiles
    # (build_tiles.py --upload), and the jobs' logs and outputs. Not the raw
    # downloads: download_worker.py runs on the workstation.
    sid     = "WriteParquetsTilesAndJobs"
    actions = ["s3:PutObject", "s3:AbortMultipartUpload"]
    resources = [
      "arn:aws:s3:::${var.data_bucket}/features/*",
      "arn:aws:s3:::${var.data_bucket}/tiles/*",
      "arn:aws:s3:::${var.data_bucket}/batch/*",
    ]
  }
  statement {
    # build_tiles.py --upload: CloudFront drops its cached copy of the old
    # tiles, so the map gets the new ones within minutes.
    sid       = "InvalidateTheTiles"
    actions   = ["cloudfront:CreateInvalidation"]
    resources = [aws_cloudfront_distribution.site.arn]
  }
  statement {
    sid     = "ReadBatchParameters"
    actions = ["ssm:GetParameter"]
    # SecureString uses the AWS-managed aws/ssm key: no kms:Decrypt needed.
    resources = ["arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter${local.batch_param_prefix}/*"]
  }
}

resource "aws_iam_role_policy" "batch" {
  name   = "batch"
  role   = aws_iam_role.batch.id
  policy = data.aws_iam_policy_document.batch.json
}

resource "aws_iam_instance_profile" "batch" {
  name = local.batch_name
  role = aws_iam_role.batch.name
}

resource "aws_ssm_parameter" "batch_settings" {
  name        = "${local.batch_param_prefix}/settings"
  description = "Non-secret lines of a batch job's .env (deploy/batch/run-job.sh)"
  type        = "String"
  value       = join("\n", [for k, v in local.batch_settings : "${k}=${v}"])
}

resource "aws_instance" "batch" {
  ami                                  = data.aws_ssm_parameter.ubuntu_noble_arm64.insecure_value
  instance_type                        = var.batch_instance_type
  subnet_id                            = data.aws_subnet.api.id
  vpc_security_group_ids               = [aws_security_group.batch.id]
  iam_instance_profile                 = aws_iam_instance_profile.batch.name
  instance_initiated_shutdown_behavior = "stop" # the idle timer's poweroff stops it
  user_data = templatefile("${path.module}/batch_user_data.sh", {
    uv_version   = var.uv_version
    idle_minutes = var.batch_idle_minutes
  })

  root_block_device {
    volume_size = var.batch_root_volume_gb
    volume_type = "gp3"
    encrypted   = true
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 1          # no containers here
  }

  lifecycle {
    # As for the API box: a new AMI or an edit to the first-boot script
    # mustn't replace the runner on the next apply. Replace it on purpose:
    #   terraform apply -replace=aws_instance.batch
    ignore_changes = [ami, user_data]
  }

  tags = {
    Name = local.batch_name
    # rocktalk/batch_run.py finds the runner by this tag. The deploy role can
    # only command Application=<var.name> boxes, so it can't run jobs here.
    Application = local.batch_name
  }
}

# Separate from the instance, so replacing the runner keeps the address the
# Crunchy Bridge firewall allows.
resource "aws_eip" "batch" {
  domain = "vpc"
  tags   = { Name = local.batch_name }
}

resource "aws_eip_association" "batch" {
  instance_id   = aws_instance.batch.id
  allocation_id = aws_eip.batch.id
}
