# Signed cookies for the map tiles (#184), for when exploring the map needs a
# login (#181). Off by default, and then the tiles behind CloudFront are
# public (#183).
#
# tiles_require_login = true makes:
# - an RSA key pair. Its private key sits in the state, like the database
#   password, and in Parameter Store as /<name>/tiles-signing-key, which
#   deploy/deploy.sh writes into the API's .env as TILES_SIGNING_KEY;
# - a CloudFront public key and a key group holding it. The /tiles/* behavior
#   trusts the group (trusted_key_groups = local.tiles_key_group_ids, in
#   cdn.tf), so a tile request without valid signed cookies gets 403;
# - TILES_KEY_PAIR_ID and TILES_COOKIE_RESOURCE in the API's settings, so that
#   POST /session/tiles signs cookies (rocktalk/api/tile_cookies.py).
#
# Public keys and key groups cost nothing. To rotate the key, run
#   terraform apply -replace='tls_private_key.tiles[0]'
# and deploy right after (docs/deploy.md, "Tiles behind a login").

resource "tls_private_key" "tiles" {
  count     = var.tiles_require_login ? 1 : 0
  algorithm = "RSA"
  rsa_bits  = 2048
}

resource "aws_cloudfront_public_key" "tiles" {
  count       = var.tiles_require_login ? 1 : 0
  name_prefix = "${var.name}-tiles-"
  comment     = "Checks the map tiles' signed cookies (POST /session/tiles)"
  encoded_key = tls_private_key.tiles[0].public_key_pem

  # A new key replaces this one in the key group before this one is deleted:
  # CloudFront won't delete a public key that a group still holds.
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_cloudfront_key_group" "tiles" {
  count   = var.tiles_require_login ? 1 : 0
  name    = "${var.name}-tiles"
  comment = "Signers of the map tiles' cookies; the /tiles/* behavior trusts it"
  items   = [aws_cloudfront_public_key.tiles[0].id]
}

resource "aws_ssm_parameter" "tiles_signing_key" {
  count       = var.tiles_require_login ? 1 : 0
  name        = "${local.param_prefix}/tiles-signing-key"
  description = "PEM private key that signs the map tiles' CloudFront cookies (TILES_SIGNING_KEY, base64 in .env)"
  type        = "SecureString"
  value       = tls_private_key.tiles[0].private_key_pem
}

locals {
  # For the /tiles/* behavior: empty while the tiles are public.
  tiles_key_group_ids = aws_cloudfront_key_group.tiles[*].id

  # Merged into the API's settings (params.tf).
  tiles_signing_settings = var.tiles_require_login ? {
    TILES_KEY_PAIR_ID     = aws_cloudfront_public_key.tiles[0].id
    TILES_COOKIE_RESOURCE = "https://${var.domain_name}/tiles/*"
  } : {}
}
