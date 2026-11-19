# The API box: Docker running compose.yaml (the API behind Caddy), set up by
# user_data.sh and deployed to by deploy-api.yml over SSM.

# The latest AL2023 arm64 AMI when the box is created (SSM agent preinstalled).
data "aws_ssm_parameter" "al2023_arm64" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

resource "aws_instance" "api" {
  ami                    = data.aws_ssm_parameter.al2023_arm64.insecure_value
  instance_type          = var.instance_type
  subnet_id              = data.aws_subnet.api.id
  vpc_security_group_ids = [aws_security_group.api.id]
  iam_instance_profile   = aws_iam_instance_profile.instance.name
  user_data = templatefile("${path.module}/user_data.sh", {
    compose_version = var.compose_version
    ecr_registry    = split("/", aws_ecr_repository.api.repository_url)[0]
  })

  root_block_device {
    volume_size = var.root_volume_gb
    volume_type = "gp3"
    encrypted   = true
  }

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required" # IMDSv2 only
    # The API reads S3 with the instance role from inside a container, one
    # network hop past the host. With a limit of 1 it gets no credentials and
    # every parquet read fails with 403.
    http_put_response_hop_limit = 2
  }

  lifecycle {
    # Without this, a new AL2023 AMI or an edit to user_data.sh would replace
    # the live box on the next apply. Replace it on purpose instead:
    #   terraform apply -replace=aws_instance.api, then run the deploy workflow.
    # The Elastic IP and DNS record stay.
    ignore_changes = [ami, user_data]
  }

  tags = {
    Name = var.name
    # deploy-api.yml finds the box by this tag, and the deploy role can only
    # send commands to instances that carry it.
    Application = var.name
  }
}
