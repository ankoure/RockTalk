# --- The batch runner: corpus-wide pipeline passes inside us-east-1 ------- #
#
# Scripts run on a workstation read the data bucket over the internet, at
# $0.09/GB (docs/deploy.md, "S3 egress"); on an instance in us-east-1 the same
# reads are free. There is no standing instance, only a launch template:
#
# - rocktalk/ops/batch_run.py finds a running box by its Application tag, or
#   launches one from this template, ships the current checkout's code through
#   s3://<bucket>/batch/jobs/<id>/, and runs a command there under systemd
#   (deploy/batch/*.sh).
# - The box powers itself off after var.batch_idle_minutes without a job, and
#   powering off terminates it: its disk goes with it, so an idle runner costs
#   nothing. Each box runs the current first-boot script and Ubuntu image.
# - review/, the one folder jobs share, outlives the boxes in
#   s3://<bucket>/batch/state/review/ (batch_user_data.sh).
# - It reaches Postgres over the Crunchy Bridge VPC peering (Crunchy's
#   internal i. host), whose firewall allows the whole default VPC, so its
#   public address needn't be allowed and can change. It has one only for
#   downloads (PyPI, apt), and AWS bills it only while the box exists.
# - Shell access is through SSM sessions only; there is no inbound rule.
# - Its database password isn't in Terraform. /rocktalk-batch/connection-string
#   is put by hand (docs/deploy.md, "Batch runner"): a managed SecureString's
#   value would be copied into the local state on every refresh.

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
    # rocktalk/ops/pull_env.py copies this one to the workstation too.
    TILES_DISTRIBUTION_ID = aws_cloudfront_distribution.site.id
    # The host deploy/batch/run-job.sh puts in CONNECTION_STRING: Crunchy
    # Bridge's internal name for the cluster, the public one with i. in place
    # of p., which resolves to its address across the peering. The parameter
    # itself keeps the public host, because rocktalk/ops/pull_env.py writes every
    # workstation's .env from it, and workstations are outside the VPC.
    DB_HOST = replace(var.db_host, "/^p\\./", "i.")
    # ROCKTALK_CDN_URL and ROCKTALK_CDN_KEY_PAIR_ID (archives_cdn.tf): for
    # pull_env.py to copy to workstations. The runner reads S3 directly.
  }, local.archives_cdn_settings, var.extra_batch_env)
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
    # (build_tiles.py --upload), the jobs' logs and outputs, and review/
    # between boxes (batch/state/review/). Not the raw downloads:
    # download_worker.py runs on the workstation.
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

# What batch_run.py launches. Launching passes the runner's role to EC2, which
# PowerUserAccess can't do: aws_iam_policy.batch_launch below allows it.
resource "aws_launch_template" "batch" {
  name        = local.batch_name
  description = "The RockTalk batch runner; rocktalk/batch_run.py launches it."
  # Canonical's current Ubuntu 24.04 arm64 image (SSM agent preinstalled), for
  # the same apt tippecanoe, tesseract and GDAL as the workstation. Looked up
  # at each launch, so every box starts patched.
  image_id                             = "resolve:ssm:/aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id"
  instance_type                        = var.batch_instance_type
  instance_initiated_shutdown_behavior = "terminate" # the idle timer's poweroff ends it
  update_default_version               = true        # batch_run.py launches $Default
  user_data = base64encode(templatefile("${path.module}/batch_user_data.sh", {
    uv_version   = var.uv_version
    idle_minutes = var.batch_idle_minutes
    bucket       = var.data_bucket
    region       = var.region
  }))

  iam_instance_profile {
    name = aws_iam_instance_profile.batch.name
  }

  network_interfaces {
    device_index                = 0
    subnet_id                   = data.aws_subnet.api.id
    security_groups             = [aws_security_group.batch.id]
    associate_public_ip_address = true # for downloads; billed only while the box exists
    delete_on_termination       = true
  }

  block_device_mappings {
    device_name = "/dev/sda1" # the root device of Canonical's images
    ebs {
      volume_size           = var.batch_root_volume_gb
      volume_type           = "gp3"
      encrypted             = true
      delete_on_termination = true
    }
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 1          # no containers here
  }

  # The provider's default_tags don't reach what a template launches; the
  # cost budget counts the box and its disk by the project tag.
  dynamic "tag_specifications" {
    for_each = ["instance", "volume", "network-interface"]
    content {
      resource_type = tag_specifications.value
      tags = {
        Name    = local.batch_name
        project = local.project
        # rocktalk/ops/batch_run.py finds the runner by this tag. The deploy role
        # can only command Application=<var.name> boxes, so it can't run jobs
        # here.
        Application = local.batch_name
      }
    }
  }
}

# Lets the IAM users in var.batch_launch_users launch the runner with its
# role. It's the one permission batch_run.py needs that PowerUserAccess lacks.
data "aws_iam_policy_document" "batch_launch" {
  statement {
    sid       = "PassTheRunnersRole"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.batch.arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_policy" "batch_launch" {
  name        = "${local.batch_name}-launch"
  description = "rocktalk/batch_run.py: launch the batch runner with its role (on top of PowerUserAccess)"
  policy      = data.aws_iam_policy_document.batch_launch.json
}

resource "aws_iam_user_policy_attachment" "batch_launch" {
  for_each   = toset(var.batch_launch_users)
  user       = each.value
  policy_arn = aws_iam_policy.batch_launch.arn
}
