#!/usr/bin/env bash
# Builds the web app and uploads it to its bucket (terraform/web.tf), which
# CloudFront serves as the site. .github/workflows/web.yml runs this on pushes
# to main. By hand, with credentials that can read the parameter and write
# the bucket:
#   AWS_PROFILE=admin web/deploy.sh
#
# The build's login settings and the bucket's name come from Parameter Store
# (/rocktalk-api/web-settings), which Terraform writes, so nothing needs
# setting here.
set -euo pipefail
cd "$(dirname "$0")"

PARAM=${WEB_SETTINGS_PARAM:-/rocktalk-api/web-settings}
REGION=${AWS_REGION:-us-east-1}

settings=$(aws ssm get-parameter --region "$REGION" --name "$PARAM" \
  --query Parameter.Value --output text)
bucket=$(sed -n 's/^WEB_BUCKET=//p' <<<"$settings")
if [[ -z "$bucket" ]]; then
  echo "no WEB_BUCKET in $PARAM" >&2
  exit 1
fi
# Vite reads .env.production.local (gitignored) for `vite build`.
grep '^VITE_' <<<"$settings" > .env.production.local

npm ci --no-audit --no-fund
npm run build

s3() { aws s3 --region "$REGION" "$@"; }
YEAR='public, max-age=31536000, immutable'

# The hashed files first, cached for a year. Old ones are kept, so a tab
# still running the previous build can fetch what it needs. The map's worker
# is an .mjs module, which browsers load only as JavaScript; say so, rather
# than rely on the CLI's guess.
s3 sync dist/assets "s3://$bucket/assets" --cache-control "$YEAR" --exclude '*.mjs'
s3 sync dist/assets "s3://$bucket/assets" --cache-control "$YEAR" \
  --exclude '*' --include '*.mjs' --content-type 'text/javascript'
# Then the rest with no-cache, so CloudFront asks the bucket each time
# (cdn.tf), and index.html last, so it never names a file not uploaded yet.
s3 sync dist "s3://$bucket" --cache-control no-cache --delete \
  --exclude 'assets/*' --exclude index.html
s3 cp dist/index.html "s3://$bucket/index.html" --cache-control no-cache

echo "deployed to s3://$bucket"
