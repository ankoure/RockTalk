# Login for RockTalk users (#188): an Amazon Cognito user pool with its
# managed login pages (sign-up, login, password reset, email verification),
# and Google sign-in once google_client_id is set. The API checks the pool's
# access tokens (rocktalk/api/auth.py); params.tf gives it AUTH_ISSUER and
# AUTH_AUDIENCE. docs/deploy.md, "Login", has the steps and the reasons for
# choosing Cognito.
#
# Cost: the Essentials tier is free up to 10,000 monthly active users per
# account, Google sign-ins included, then $0.015 per MAU. Lite is cheaper past
# that ($0.0055) but gets only the classic hosted UI; user_pool_tier can be
# changed in place.

locals {
  google_login = var.google_client_id != ""
  # The managed login pages, and the token and userinfo endpoints.
  auth_domain_url = "https://${aws_cognito_user_pool_domain.users.domain}.auth.${var.region}.amazoncognito.com"
  # The web app (web.tf) on the site: Cognito sends people back to /callback
  # after login or sign-up, and to / after logout. The same goes for each
  # other host that serves it (var.web_other_origins: Vercel, web/vercel.json).
  web_url     = "https://${var.domain_name}"
  web_origins = distinct(concat([local.web_url], var.web_other_origins))
}

resource "aws_cognito_user_pool" "users" {
  name           = "rocktalk-users"
  user_pool_tier = "ESSENTIALS"
  # Deleting the pool deletes every account in it, and passwords can't be exported.
  deletion_protection = "ACTIVE"

  # People sign in with their email address, which is verified at sign-up.
  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]
  username_configuration {
    case_sensitive = false
  }
  # A changed email stays unconfirmed, and the old one keeps working, until
  # the new one is verified.
  user_attribute_update_settings {
    attributes_require_verification_before_update = ["email"]
  }

  # Anyone may sign up; #189 decides what a new account may do.
  admin_create_user_config {
    allow_admin_create_user_only = false
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }

  # NIST 800-63B: length over character classes.
  password_policy {
    minimum_length                   = 12
    require_lowercase                = false
    require_uppercase                = false
    require_numbers                  = false
    require_symbols                  = false
    temporary_password_validity_days = 7
  }

  # Cognito's own sender allows 50 emails a day: plenty until there are
  # users. Past that, verify a domain in SES and switch to DEVELOPER.
  email_configuration {
    email_sending_account = "COGNITO_DEFAULT"
  }
}

# The managed login pages at <prefix>.auth.<region>.amazoncognito.com. A
# custom domain (auth.rocktalk.gtfscast.com) would need an ACM certificate;
# not worth it before the web app (#191).
resource "aws_cognito_user_pool_domain" "users" {
  domain                = var.auth_domain_prefix
  user_pool_id          = aws_cognito_user_pool.users.id
  managed_login_version = 2 # the newer managed login, not the classic hosted UI
}

resource "aws_cognito_identity_provider" "google" {
  count         = local.google_login ? 1 : 0
  user_pool_id  = aws_cognito_user_pool.users.id
  provider_name = "Google"
  provider_type = "Google"

  provider_details = {
    client_id        = var.google_client_id
    client_secret    = var.google_client_secret
    authorize_scopes = "openid email profile"
  }

  attribute_mapping = {
    email          = "email"
    email_verified = "email_verified"
    username       = "sub"
  }

  # Cognito fills in Google's endpoints itself; don't fight it over them.
  lifecycle {
    ignore_changes = [
      provider_details["attributes_url"],
      provider_details["attributes_url_add_attributes"],
      provider_details["authorize_url"],
      provider_details["oidc_issuer"],
      provider_details["token_request_method"],
      provider_details["token_url"],
    ]
  }
}

# One public client (no secret) for everything that logs people in: the web
# app (#191) and rocktalk/ops/login.py, both with the authorization code flow
# and PKCE. The API accepts its access tokens (AUTH_AUDIENCE). The site's
# own URLs and var.web_other_origins' are always allowed; the variables add
# login.py's and the web app's dev server's.
resource "aws_cognito_user_pool_client" "web" {
  name         = "rocktalk-web"
  user_pool_id = aws_cognito_user_pool.users.id

  generate_secret                      = false
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", "email"]
  supported_identity_providers         = concat(["COGNITO"], aws_cognito_identity_provider.google[*].provider_name)
  callback_urls                        = distinct(concat(var.auth_callback_urls, [for o in local.web_origins : "${o}/callback"]))
  logout_urls                          = distinct(concat(var.auth_logout_urls, [for o in local.web_origins : "${o}/"]))

  # Logins go through the managed pages; the API-based flows stay off except
  # SRP (the console's default, which never sends the password) and refresh.
  explicit_auth_flows           = ["ALLOW_USER_SRP_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true

  access_token_validity  = 60
  id_token_validity      = 60
  refresh_token_validity = 30
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }
}

# Managed login shows an error page to a client with no branding style; this
# one is Cognito's default look.
resource "aws_cognito_managed_login_branding" "web" {
  user_pool_id                = aws_cognito_user_pool.users.id
  client_id                   = aws_cognito_user_pool_client.web.id
  use_cognito_provided_values = true
}
