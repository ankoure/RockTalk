# --- Instance role: SSM, parquets + tiles, report jobs, ECR pulls, .env ---- #

data "aws_iam_policy_document" "ec2_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "instance" {
  name               = "${var.name}-instance"
  assume_role_policy = data.aws_iam_policy_document.ec2_assume.json
}

resource "aws_iam_role_policy_attachment" "instance_ssm" {
  role       = aws_iam_role.instance.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "instance" {
  statement {
    sid     = "ReadFeatureParquetsAndTiles"
    actions = ["s3:GetObject"]
    # tiles/: the map's PMTiles archives. CloudFront serves them to the map
    # (cdn.tf, #183), but /readyz reads the archive's metadata as its S3 check
    # (api/ready.py, #194), and the API's /tiles routes read them in development.
    resources = [
      "arn:aws:s3:::${var.data_bucket}/features/*",
      "arn:aws:s3:::${var.data_bucket}/tiles/*",
    ]
  }
  statement {
    sid = "ReportResults"
    # The report worker writes results under reports/ (report_worker.tf), and
    # the API signs download links for them (#185). A presigned GET acts with
    # the signer's permissions, so the role needs GetObject.
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::${var.data_bucket}/reports/*"]
  }
  statement {
    sid = "QueueReportJobs"
    # POST /reports puts each new job on the worker's queue.
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.report_jobs.arn]
  }
  statement {
    sid       = "EcrSignIn"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid = "EcrPull"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = [aws_ecr_repository.api.arn]
  }
  statement {
    sid     = "ReadEnvParameters"
    actions = ["ssm:GetParameter"]
    # SecureString uses the AWS-managed aws/ssm key, whose key policy already
    # lets account principals decrypt through SSM: no kms:Decrypt needed here.
    # The prefix, not the parameters' ARNs: those read as unknown while a
    # parameter is updated, and this policy would be rewritten every time.
    resources = ["arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter${local.param_prefix}/*"]
  }
}

resource "aws_iam_role_policy" "instance" {
  name   = "api"
  role   = aws_iam_role.instance.id
  policy = data.aws_iam_policy_document.instance.json
}

resource "aws_iam_instance_profile" "instance" {
  name = "${var.name}-instance"
  role = aws_iam_role.instance.name
}

# --- Deploy role: assumed by deploy-api.yml through GitHub's OIDC provider -- #

data "aws_iam_openid_connect_provider" "github" {
  count = var.create_github_oidc_provider ? 0 : 1
  url   = "https://token.actions.githubusercontent.com"
}

resource "aws_iam_openid_connect_provider" "github" {
  count          = var.create_github_oidc_provider ? 1 : 0
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

locals {
  github_oidc_provider_arn = var.create_github_oidc_provider ? aws_iam_openid_connect_provider.github[0].arn : data.aws_iam_openid_connect_provider.github[0].arn
}

data "aws_iam_policy_document" "github_assume" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [local.github_oidc_provider_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    # Only workflows running on main (push or workflow_dispatch) can deploy.
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["${var.github_oidc_subject_prefix}:ref:refs/heads/main"]
    }
  }
}

resource "aws_iam_role" "deploy" {
  name                 = "${var.name}-deploy"
  description          = "deploy-api.yml and web.yml in ${var.github_repository}: push to ECR, restart the box over SSM, update the report worker, upload the web app"
  assume_role_policy   = data.aws_iam_policy_document.github_assume.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "deploy" {
  statement {
    sid       = "EcrSignIn"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid = "EcrPush"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:CompleteLayerUpload",
      "ecr:GetDownloadUrlForLayer",
      "ecr:InitiateLayerUpload",
      "ecr:PutImage",
      "ecr:UploadLayerPart",
    ]
    resources = [aws_ecr_repository.api.arn, aws_ecr_repository.worker.arn]
  }
  statement {
    # The report worker (report_worker.tf): point it at the image just pushed.
    # By ARN, so this can be applied before the function exists.
    sid       = "UpdateTheReportWorker"
    actions   = ["lambda:UpdateFunctionCode", "lambda:GetFunction", "lambda:GetFunctionConfiguration"]
    resources = [local.worker_function_arn]
  }
  statement {
    sid       = "FindTheBox"
    actions   = ["ec2:DescribeInstances"]
    resources = ["*"]
  }
  statement {
    sid       = "RunDeployOnTheBox"
    actions   = ["ssm:SendCommand"]
    resources = ["arn:aws:ec2:${var.region}:${data.aws_caller_identity.current.account_id}:instance/*"]
    condition {
      test     = "StringEquals"
      variable = "ssm:resourceTag/Application"
      values   = [var.name]
    }
  }
  statement {
    sid       = "WithRunShellScript"
    actions   = ["ssm:SendCommand"]
    resources = ["arn:aws:ssm:${var.region}::document/AWS-RunShellScript"]
  }
  statement {
    sid       = "ReadDeployResult"
    actions   = ["ssm:GetCommandInvocation"]
    resources = ["*"]
  }
  # The web app (web.yml, web/deploy.sh): read its build settings, then sync
  # the build into its bucket (web.tf).
  statement {
    sid       = "ReadWebSettings"
    actions   = ["ssm:GetParameter"]
    resources = [aws_ssm_parameter.web_settings.arn]
  }
  statement {
    sid       = "ListWebBucket"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.web.arn]
  }
  statement {
    sid       = "UploadWebApp"
    actions   = ["s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.web.arn}/*"]
  }
}

resource "aws_iam_role_policy" "deploy" {
  name   = "deploy"
  role   = aws_iam_role.deploy.id
  policy = data.aws_iam_policy_document.deploy.json
}
