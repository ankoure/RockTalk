# --- CloudFront: the site's one domain (#183) ----------------------------- #
#
# var.domain_name points at this distribution (network.tf). It has three origins:
#
# - /api/* -> the API box at local.origin_domain, uncached. CloudFront adds
#   X-Origin-Verify with a secret (params.tf), and Caddy answers 403 without
#   it (deploy/Caddyfile), so the CDN can't be bypassed. The security group
#   stays open: restricting it to CloudFront's prefix list would also block
#   Let's Encrypt's HTTP-01 check, which Caddy's certificate needs.
# - /tiles/* -> the data bucket, through origin access control. The map reads
#   its PMTiles archive with range requests, and CloudFront answers them from
#   its cache. build_tiles.py --upload invalidates the cached copy.
# - /rocktalk/* and /ngmdb/* -> the data bucket too: the raw downloads, for
#   workstation scripts, only with a signed URL (archives_cdn.tf).
# - Everything else -> the web app's bucket (web.tf), cached. A CloudFront
#   Function gives every page's path index.html.
#
# The API's old paths without /api (#191) no longer reach the box: they get
# the app's "No such page". The box still answers them, for its own health
# checks (Dockerfile) on /healthz.
#
# Only managed cache and origin request policies are used, so the distribution
# can also go on CloudFront's flat-rate Free plan (var.cloudfront_free_plan),
# which doesn't allow custom ones.

locals {
  tiles_origin_id = "tiles"
  api_origin_id   = "api"
  web_origin_id   = "web"
}

# --- Certificate: ACM in us-east-1 (CloudFront's region), DNS-validated ---- #

resource "aws_acm_certificate" "site" {
  provider          = aws.us_east_1
  domain_name       = var.domain_name
  validation_method = "DNS"

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "site_cert_validation" {
  for_each = {
    for o in aws_acm_certificate.site.domain_validation_options : o.domain_name => o
  }
  zone_id         = data.aws_route53_zone.api.zone_id
  name            = each.value.resource_record_name
  type            = each.value.resource_record_type
  ttl             = 300
  records         = [each.value.resource_record_value]
  allow_overwrite = true

  lifecycle {
    precondition {
      condition     = local.zone_served_by_route53
      error_message = local.zone_not_served_message
    }
  }
}

resource "aws_acm_certificate_validation" "site" {
  provider                = aws.us_east_1
  certificate_arn         = aws_acm_certificate.site.arn
  validation_record_fqdns = [for r in aws_route53_record.site_cert_validation : r.fqdn]
}

# --- Origins and policies -------------------------------------------------- #

data "aws_s3_bucket" "data" {
  bucket = var.data_bucket
}

resource "aws_cloudfront_origin_access_control" "tiles" {
  name                              = "${local.project}-tiles"
  description                       = "CloudFront signs its reads of the data bucket (tiles/*, raw downloads)"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

# Caching on, compression off: the archive's tiles are gzipped already (#101),
# and a viewer gets byte ranges of it. The TTL is 1 s to a year. The object's
# Cache-Control decides within that: build_tiles.py uploads with s-maxage of a
# day (api/tiles.py, CACHE_CONTROL), and an object with none is kept a day.
data "aws_cloudfront_cache_policy" "tiles" {
  name = "Managed-CachingOptimizedForUncompressedObjects"
}

data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

# The web app: cached as long as each file's Cache-Control says (1 s to a
# year). web/deploy.sh uploads the hashed files under assets/ for a year and
# everything else, index.html included, with no-cache, so a deploy shows up
# within a second. CloudFront compresses the JS and CSS.
data "aws_cloudfront_cache_policy" "web" {
  name = "Managed-CachingOptimized"
}

# HSTS, nosniff, X-Frame-Options SAMEORIGIN and a strict-origin referrer
# policy on the app's pages. Login tokens are kept in the page's
# localStorage, so it mustn't be framed by other sites.
data "aws_cloudfront_response_headers_policy" "security" {
  name = "Managed-SecurityHeadersPolicy"
}

# Every viewer header except Host (X-API-Key, Range, Accept-Encoding, ...),
# and every cookie and query string. CloudFront sends Host: origin_domain,
# the name Caddy has its certificate for.
data "aws_cloudfront_origin_request_policy" "all_viewer_except_host" {
  name = "Managed-AllViewerExceptHostHeader"
}

# --- The distribution ------------------------------------------------------ #

resource "aws_cloudfront_distribution" "site" {
  enabled         = true
  comment         = "${var.domain_name}: the app and tiles from S3, the API from the box"
  aliases         = [var.domain_name]
  is_ipv6_enabled = true
  http_version    = "http2and3"
  price_class     = "PriceClass_100" # North America and Europe edges, the cheapest
  web_acl_id      = var.cloudfront_free_plan ? aws_wafv2_web_acl.site[0].arn : null

  origin {
    origin_id                = local.web_origin_id
    domain_name              = aws_s3_bucket.web.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.web.id
  }

  origin {
    origin_id                = local.tiles_origin_id
    domain_name              = data.aws_s3_bucket.data.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.tiles.id
  }

  origin {
    origin_id   = local.api_origin_id
    domain_name = local.origin_domain

    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
      # A state-sized /report takes 10 s or more (docs/deploy.md, Measured).
      # 60 s is the most CloudFront allows without a quota increase.
      origin_read_timeout = 60
    }

    custom_header {
      name  = "X-Origin-Verify"
      value = random_password.origin_verify.result
    }
  }

  # The web app (web.tf): every path the two behaviors below don't take.
  default_cache_behavior {
    target_origin_id           = local.web_origin_id
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    cache_policy_id            = data.aws_cloudfront_cache_policy.web.id
    response_headers_policy_id = data.aws_cloudfront_response_headers_policy.security.id
    compress                   = true

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.web_pages.arn
    }
  }

  # The API: uncached, every method (report jobs POST, #185), the viewer's
  # headers and query strings. Caddy compresses the JSON. CloudFront wouldn't
  # anyway with caching off, and it passes Caddy's encoding through.
  ordered_cache_behavior {
    path_pattern             = "/api/*"
    target_origin_id         = local.api_origin_id
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all_viewer_except_host.id
    compress                 = false
  }

  # The map's tiles, straight from the bucket. CloudFront serves Range
  # requests from its cached copy itself. No API key: the tiles hold each
  # polygon's unit code, classification, GeoMaterial key and age, and the
  # attributes and descriptions stay behind the API (#181, #184).
  ordered_cache_behavior {
    path_pattern           = "/tiles/*"
    target_origin_id       = local.tiles_origin_id
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.tiles.id
    compress               = false
    # Empty, so the tiles are public. With tiles_require_login, a tile
    # request needs cookies signed by this group (tile_signing.tf, #184).
    trusted_key_groups = local.tiles_key_group_ids
  }

  # The raw downloads, for workstation scripts (archives_cdn.tf): only with a
  # URL signed by the archives key group. The keys name their content and
  # never change, so the edge may keep them; CloudFront leaves the signature's
  # query strings out of the cache key and doesn't send them to S3.
  dynamic "ordered_cache_behavior" {
    for_each = local.archive_prefixes
    content {
      path_pattern           = "/${ordered_cache_behavior.value}/*"
      target_origin_id       = local.tiles_origin_id
      viewer_protocol_policy = "https-only"
      allowed_methods        = ["GET", "HEAD"]
      cached_methods         = ["GET", "HEAD"]
      cache_policy_id        = data.aws_cloudfront_cache_policy.tiles.id
      compress               = false
      trusted_key_groups     = [aws_cloudfront_key_group.archives.id]
    }
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    acm_certificate_arn      = aws_acm_certificate_validation.site.certificate_arn
    ssl_support_method       = "sni-only"
    minimum_protocol_version = "TLSv1.2_2021"
  }
}

# --- The bucket lets this distribution read tiles/* and the raw downloads -- #
#
# The bucket isn't in Terraform, and it had no policy before this one
# (2026-11-22). This resource owns the whole policy: add any other statement
# here, or the next apply removes it. Without s3:ListBucket, S3 answers a
# missing key with 403, not 404.

data "aws_iam_policy_document" "data_bucket" {
  statement {
    sid       = "CloudFrontReadsTiles"
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::${var.data_bucket}/tiles/*"]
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

  # The raw downloads. The bucket lets the distribution read them; the
  # distribution only does for a signed URL (archives_cdn.tf).
  statement {
    sid       = "CloudFrontReadsRawDownloads"
    actions   = ["s3:GetObject"]
    resources = [for p in local.archive_prefixes : "arn:aws:s3:::${var.data_bucket}/${p}/*"]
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

resource "aws_s3_bucket_policy" "data" {
  bucket = var.data_bucket
  policy = data.aws_iam_policy_document.data_bucket.json
}

# --- Optional: the flat-rate Free plan (var.cloudfront_free_plan) ---------- #
#
# The plan costs $0 a month and includes 1M requests and 100 GB. Past that it
# never bills: delivery may slow down instead. It needs a WAF web ACL on the
# distribution, which the plan includes; off the plan, the same web ACL costs
# about $5 a month. This one has no rules and allows everything.
# docs/deploy.md, "CloudFront pricing", has what was checked on 2026-11-22.

resource "aws_wafv2_web_acl" "site" {
  count       = var.cloudfront_free_plan ? 1 : 0
  provider    = aws.us_east_1
  name        = "${local.project}-site"
  description = "Required by CloudFront's flat-rate plan; no rules"
  scope       = "CLOUDFRONT"

  default_action {
    allow {}
  }

  visibility_config {
    cloudwatch_metrics_enabled = false
    metric_name                = "${local.project}-site"
    sampled_requests_enabled   = false
  }
}

resource "aws_pricingplanmanager_subscription" "site" {
  count         = var.cloudfront_free_plan ? 1 : 0
  provider      = aws.us_east_1
  plan_family   = "CloudFront"
  plan_tier     = "FREE"
  resource_arns = [aws_cloudfront_distribution.site.arn, aws_wafv2_web_acl.site[0].arn]
}
