# --- The report worker: report jobs on Lambda (#186) ----------------------- #
#
# Reports too big to answer inline run as jobs. A job goes on an SQS queue,
# and this function runs it (rocktalk/api/lambda_worker.py): the same code as
# GET /report, writing the result and a status object to
# s3://<bucket>/reports/<id>/. Submitting jobs from the API, and the `report`
# table, are #185; until then rocktalk/ops/report_jobs.py submits them.
#
# - Image: Dockerfile.worker (arm64), in its own ECR repository. deploy-api.yml
#   builds and pushes it and points the function at it, once the repo variable
#   REPORT_WORKER_FUNCTION is set. Terraform creates the function from :latest
#   and then leaves image_uri alone.
# - Network: two private subnets of its own in the default VPC. Their route
#   table sends Crunchy Bridge's CIDR over the VPC peering (#196) and S3
#   through a gateway endpoint, and has no internet route. So the function
#   reaches Postgres and the bucket and nothing else, without a NAT. Nothing
#   else uses these subnets, and the default subnets' routing is unchanged.
# - Database: the read-only rocktalk_api role, through Crunchy's internal host
#   (`i.` in place of `p.`), which resolves only inside the VPC. The Crunchy
#   firewall already allows 172.31.0.0/16. The connection string is in the
#   function's environment, encrypted at rest with the aws/lambda key.
#   Fetching it from Parameter Store would need an SSM interface endpoint,
#   about $7.30 a month per subnet, which is more than the rest of this costs.
# - Queue: one message per invocation. A job that fails
#   report_worker_max_attempts times goes to the dead-letter queue. Reserved
#   concurrency caps the number of workers, and with it the Postgres
#   connections and the cost.
#
# Standing cost: nothing while idle, beyond the images in ECR (cents a
# month). A job costs its GB-seconds: 4 GB for 10 s is about $0.0005 on arm64.

locals {
  worker_name       = "${local.project}-report-worker"
  worker_queue_name = "${local.project}-report-jobs"
  worker_db_host    = coalesce(var.report_worker_db_host, replace(var.db_host, "/^p\\./", "i."))
  worker_env = merge({
    BUCKET_NAME       = var.data_bucket
    CONNECTION_STRING = "postgresql://${var.db_user}:${random_password.db.result}@${local.worker_db_host}:5432/${var.db_name}?options=-csearch_path%3Drocktalk,public"
    # DuckDB's default is 80% of memory; leave Python room for the result.
    DUCKDB_MEMORY_LIMIT     = "${floor(var.report_worker_memory_mb * 0.7)}MB"
    REPORT_JOB_MAX_ATTEMPTS = tostring(var.report_worker_max_attempts)
  }, var.extra_report_worker_env)
  worker_function_arn = "arn:aws:lambda:${var.region}:${data.aws_caller_identity.current.account_id}:function:${local.worker_name}"
}

# --- Image ------------------------------------------------------------------ #

resource "aws_ecr_repository" "worker" {
  name                 = local.worker_name
  image_tag_mutability = "MUTABLE" # :latest moves

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "worker" {
  repository = aws_ecr_repository.worker.name
  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Untagged images (replaced :latest) after a day"
        selection = {
          tagStatus   = "untagged"
          countType   = "sinceImagePushed"
          countUnit   = "days"
          countNumber = 1
        }
        action = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "Keep the 10 newest images to roll back to"
        selection = {
          tagStatus   = "any"
          countType   = "imageCountMoreThan"
          countNumber = 10
        }
        action = { type = "expire" }
      },
    ]
  })
}

# Lambda pulls the image as itself, not as the function's role.
data "aws_iam_policy_document" "worker_ecr" {
  statement {
    sid = "LambdaPulls"
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
    actions = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    condition {
      test     = "StringLike"
      variable = "aws:sourceArn"
      values   = [local.worker_function_arn]
    }
  }
}

resource "aws_ecr_repository_policy" "worker" {
  repository = aws_ecr_repository.worker.name
  policy     = data.aws_iam_policy_document.worker_ecr.json
}

# --- Network ---------------------------------------------------------------- #

resource "aws_subnet" "worker" {
  for_each                = var.report_worker_subnets
  vpc_id                  = data.aws_vpc.default.id
  availability_zone       = each.key
  cidr_block              = each.value
  map_public_ip_on_launch = false
  tags                    = { Name = "${local.worker_name}-${each.key}" }
}

resource "aws_route_table" "worker" {
  vpc_id = data.aws_vpc.default.id
  tags   = { Name = local.worker_name }
}

resource "aws_route" "worker_crunchy" {
  route_table_id            = aws_route_table.worker.id
  destination_cidr_block    = var.crunchy_cidr
  vpc_peering_connection_id = var.crunchy_peering_connection_id
}

resource "aws_route_table_association" "worker" {
  for_each       = aws_subnet.worker
  subnet_id      = each.value.id
  route_table_id = aws_route_table.worker.id
}

# Free, unlike an interface endpoint, and only on the worker's route table.
data "aws_iam_policy_document" "worker_s3_endpoint" {
  statement {
    sid = "TheDataBucketOnly"
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    actions = ["s3:GetObject", "s3:PutObject"]
    resources = [
      "arn:aws:s3:::${var.data_bucket}/features/*",
      "arn:aws:s3:::${var.data_bucket}/reports/*",
    ]
  }
}

resource "aws_vpc_endpoint" "worker_s3" {
  vpc_id            = data.aws_vpc.default.id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.worker.id]
  policy            = data.aws_iam_policy_document.worker_s3_endpoint.json
  tags              = { Name = "${local.worker_name}-s3" }
}

resource "aws_security_group" "worker" {
  name        = local.worker_name
  description = "Report worker Lambda: Postgres over the Crunchy peering, and S3. No inbound."
  vpc_id      = data.aws_vpc.default.id
  tags        = { Name = local.worker_name }
}

# The VPC's DNS resolver, which the function needs for the i. host, isn't
# subject to security group rules.
resource "aws_vpc_security_group_egress_rule" "worker_postgres" {
  security_group_id = aws_security_group.worker.id
  description       = "Postgres on Crunchy Bridge, over the VPC peering"
  ip_protocol       = "tcp"
  from_port         = 5432
  to_port           = 5432
  cidr_ipv4         = var.crunchy_cidr
}

resource "aws_vpc_security_group_egress_rule" "worker_s3" {
  security_group_id = aws_security_group.worker.id
  description       = "S3, through the gateway endpoint"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  prefix_list_id    = aws_vpc_endpoint.worker_s3.prefix_list_id
}

# --- Queue ------------------------------------------------------------------ #

resource "aws_sqs_queue" "report_jobs_dlq" {
  name                      = "${local.worker_queue_name}-dlq"
  message_retention_seconds = 1209600 # 14 days, the most SQS keeps
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "report_jobs" {
  name = local.worker_queue_name
  # At least the function's timeout, or a running job's message reappears
  # and starts a second run. A failed job is retried after this long.
  visibility_timeout_seconds = var.report_worker_timeout_s + 60
  message_retention_seconds  = 86400 # a job no worker ran within a day is stale
  receive_wait_time_seconds  = 20
  sqs_managed_sse_enabled    = true
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.report_jobs_dlq.arn
    maxReceiveCount     = var.report_worker_max_attempts
  })
}

# --- Function --------------------------------------------------------------- #

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "worker" {
  name               = local.worker_name
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

# Its network interfaces in the subnets, and its logs.
resource "aws_iam_role_policy_attachment" "worker_vpc" {
  role       = aws_iam_role.worker.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

data "aws_iam_policy_document" "worker" {
  statement {
    sid       = "ReadFeatureParquets"
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::${var.data_bucket}/features/*"]
  }
  statement {
    sid       = "ReadAndWriteReports"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["arn:aws:s3:::${var.data_bucket}/reports/*"]
  }
  statement {
    # The event source mapping polls the queue as the function's role.
    sid = "ConsumeTheQueue"
    actions = [
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:GetQueueAttributes",
      "sqs:ChangeMessageVisibility",
    ]
    resources = [aws_sqs_queue.report_jobs.arn]
  }
}

resource "aws_iam_role_policy" "worker" {
  name   = "report-worker"
  role   = aws_iam_role.worker.id
  policy = data.aws_iam_policy_document.worker.json
}

resource "aws_cloudwatch_log_group" "worker" {
  name              = "/aws/lambda/${local.worker_name}"
  retention_in_days = 30
}

resource "aws_lambda_function" "worker" {
  function_name                  = local.worker_name
  description                    = "Runs report jobs from ${local.worker_queue_name} (rocktalk/api/lambda_worker.py, #186)"
  role                           = aws_iam_role.worker.arn
  package_type                   = "Image"
  image_uri                      = "${aws_ecr_repository.worker.repository_url}:latest"
  architectures                  = ["arm64"]
  memory_size                    = var.report_worker_memory_mb
  timeout                        = var.report_worker_timeout_s
  reserved_concurrent_executions = var.report_worker_concurrency

  # /tmp: DuckDB's spill, and a job's files (#187), one at a time.
  ephemeral_storage {
    size = var.report_worker_tmp_mb
  }

  vpc_config {
    subnet_ids         = [for s in aws_subnet.worker : s.id]
    security_group_ids = [aws_security_group.worker.id]
  }

  environment {
    variables = local.worker_env
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.worker.name
  }

  depends_on = [
    aws_iam_role_policy_attachment.worker_vpc,
    aws_ecr_repository_policy.worker,
    aws_route_table_association.worker,
  ]

  lifecycle {
    # deploy-api.yml points the function at each new image.
    ignore_changes = [image_uri]

    precondition {
      condition     = startswith(local.worker_db_host, "i.")
      error_message = "The worker reaches Postgres only over the VPC peering, by Crunchy Bridge's internal host (i.<cluster>...). db_host doesn't start with p., so set report_worker_db_host."
    }
  }
}

resource "aws_lambda_event_source_mapping" "worker" {
  event_source_arn        = aws_sqs_queue.report_jobs.arn
  function_name           = aws_lambda_function.worker.arn
  batch_size              = 1
  function_response_types = ["ReportBatchItemFailures"]

  # No more invocations at once than the function's reserved concurrency, so
  # SQS isn't throttled (a throttled receive still counts toward the DLQ).
  scaling_config {
    maximum_concurrency = var.report_worker_concurrency
  }

  # Creating the mapping checks that the role can receive from the queue.
  depends_on = [aws_iam_role_policy.worker]
}
