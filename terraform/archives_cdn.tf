# The data bucket's raw downloads through CloudFront, for workstation scripts.
#
# A script on a workstation that reads the bucket pays internet egress,
# $0.09/GB (docs/deploy.md, "S3 egress"). Through this distribution the same
# bytes are CloudFront's to deliver: free within its 1 TB a month, and S3
# doesn't charge for what it sends CloudFront. So the distribution also serves
# the content-addressed keys download_worker.py writes, /rocktalk/* and the
# older /ngmdb/* (the two behaviors and the bucket policy are in cdn.tf).
#
# They are not public. Both behaviors trust only the key group below, so a
# request needs a URL signed with its private key, and anything else gets 403:
#
# - an RSA key pair. Its private key sits in the state, like the tile signing
#   key, and in Parameter Store as /rocktalk-batch/archives-signing-key;
# - a CloudFront public key and a key group holding it;
# - ROCKTALK_CDN_URL and ROCKTALK_CDN_KEY_PAIR_ID in the batch settings
#   (batch_runner.tf). rocktalk/ops/pull_env.py copies them and the key to the
#   workstation's .env, and rocktalk/s3_cache.py then reads raw downloads
#   through rocktalk/cdn.py. The batch runner itself keeps reading S3, which
#   is free and closer there (ROCKTALK_IN_AWS).
#
# The publishers' files are not ours to hand out (docs/data_terms.md): don't
# give the key group to a behavior that visitors use.
#
# Public keys and key groups cost nothing. To rotate the key, run
#   terraform apply -replace=tls_private_key.archives
# and `uv run python rocktalk/ops/pull_env.py` on each workstation.

locals {
  # Top-level prefixes of the content-addressed keys (s3_cache.IMMUTABLE_RE).
  archive_prefixes = ["rocktalk", "ngmdb"]

  # Merged into the batch settings, where pull_env.py finds them.
  archives_cdn_settings = {
    ROCKTALK_CDN_URL         = "https://${var.domain_name}"
    ROCKTALK_CDN_KEY_PAIR_ID = aws_cloudfront_public_key.archives.id
  }
}

resource "tls_private_key" "archives" {
  algorithm = "RSA"
  rsa_bits  = 2048
}

resource "aws_cloudfront_public_key" "archives" {
  name_prefix = "${var.name}-archives-"
  comment     = "Checks the signed URLs of the raw downloads (rocktalk/cdn.py)"
  encoded_key = tls_private_key.archives.public_key_pem

  # A new key replaces this one in the key group before this one is deleted:
  # CloudFront won't delete a public key that a group still holds.
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_cloudfront_key_group" "archives" {
  name    = "${var.name}-archives"
  comment = "Signers of the raw downloads' URLs; the /rocktalk/* and /ngmdb/* behaviors trust it"
  items   = [aws_cloudfront_public_key.archives.id]
}

resource "aws_ssm_parameter" "archives_signing_key" {
  name        = "${local.batch_param_prefix}/archives-signing-key"
  description = "PEM private key that signs the raw downloads' CloudFront URLs (ROCKTALK_CDN_SIGNING_KEY, base64 in .env)"
  type        = "SecureString"
  value       = tls_private_key.archives.private_key_pem
}
