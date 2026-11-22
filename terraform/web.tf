# --- The web app (web/, #191): a static build in its own bucket ------------ #
#
# CloudFront serves it as the site's default (cdn.tf): every path that isn't
# /api/* or /tiles/* comes from this bucket. web/deploy.sh builds it with the
# login settings below and uploads it; the web workflow runs that on pushes
# to main.
#
# The app is a single page: /explore, /account and /callback are all
# index.html, and the app's router picks the page. A CloudFront Function makes
# that so, rather than the distribution's custom error responses, which would
# also turn the API's real 404s and 403s into index.html.

resource "aws_s3_bucket" "web" {
  bucket = "${local.project}-web-${data.aws_caller_identity.current.account_id}"
  # Nothing in it that a deploy can't rebuild.
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "web" {
  bucket                  = aws_s3_bucket.web.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_cloudfront_origin_access_control" "web" {
  name                              = "${local.project}-web"
  description                       = "CloudFront signs its reads of the web app's bucket"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

# Only the distribution reads the bucket. s3:ListBucket makes a missing file
# a 404 rather than a 403.
data "aws_iam_policy_document" "web_bucket" {
  statement {
    sid       = "CloudFrontReadsTheApp"
    actions   = ["s3:GetObject", "s3:ListBucket"]
    resources = [aws_s3_bucket.web.arn, "${aws_s3_bucket.web.arn}/*"]
    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.site.arn]
    }
  }
}

resource "aws_s3_bucket_policy" "web" {
  bucket     = aws_s3_bucket.web.id
  policy     = data.aws_iam_policy_document.web_bucket.json
  depends_on = [aws_s3_bucket_public_access_block.web]
}

# A page's path (no file extension in its last segment) gets index.html. Files
# (/assets/index-abc123.js, /favicon.svg) are fetched as they are.
resource "aws_cloudfront_function" "web_pages" {
  name    = "${local.project}-web-pages"
  runtime = "cloudfront-js-2.0"
  comment = "The web app's pages are all index.html"
  publish = true
  code    = file("${path.module}/web_pages.js")
}

# What web/deploy.sh needs: where to upload, and the login settings the build
# bakes in (web/.env.example). None of it is secret: the settings end up in
# the bundle anyway.
resource "aws_ssm_parameter" "web_settings" {
  name        = "${local.param_prefix}/web-settings"
  description = "The web app's build settings and bucket (read by web/deploy.sh)"
  type        = "String"
  value = join("\n", [
    "WEB_BUCKET=${aws_s3_bucket.web.id}",
    "VITE_AUTH_AUTHORITY=https://${aws_cognito_user_pool.users.endpoint}",
    "VITE_AUTH_CLIENT_ID=${aws_cognito_user_pool_client.web.id}",
    "VITE_AUTH_LOGOUT_URL=${local.auth_domain_url}/logout",
    "VITE_AUTH_SIGNUP_URL=${local.auth_domain_url}/signup",
  ])
}
