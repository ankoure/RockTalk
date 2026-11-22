#!/bin/bash
# Deploys the API on its EC2 box (docs/deploy.md). The deploy-api workflow
# copies this script, compose.yaml and deploy/Caddyfile to /opt/rocktalk over
# SSM RunCommand and runs it as root:
#
#   bash deploy/deploy.sh <aws-region> <parameter-prefix> <image>
#
# It writes .env from Parameter Store (terraform/params.tf and
# tile_signing.tf), pulls the image from ECR (signed in by the ECR credential
# helper with the instance role) and restarts the stack, failing unless the
# API's health check passes.
set -euo pipefail

region=$1 prefix=$2 image=$3

# SSM RunCommand runs without HOME, and docker finds the ECR credential helper
# through its config (user_data.sh writes /root/.docker/config.json).
export HOME=${HOME:-/root}
export DOCKER_CONFIG=${DOCKER_CONFIG:-$HOME/.docker}

cd "$(dirname "$0")/.."
[[ -e .bootstrap-complete ]] || { echo "first-boot setup (user_data.sh) hasn't finished yet" >&2; exit 1; }

param() {
  aws ssm get-parameter --region "$region" --name "$prefix/$1" --with-decryption \
    --query Parameter.Value --output text
}

# Each read on its own line, so a missing parameter stops the deploy (set -e)
# instead of writing an empty value: an empty ORIGIN_VERIFY turns off Caddy's
# check that requests come through CloudFront.
settings=$(param settings)
connection=$(param connection-string)
origin_verify=$(param origin-verify)
[[ -n $connection && -n $origin_verify ]] || { echo "empty connection-string or origin-verify parameter" >&2; exit 1; }
# The key that signs the map tiles' cookies (#184), if Terraform made one
# (tiles_require_login; off, so the tiles are public). Base64, so the PEM
# fits on one line.
tiles_signing_key=
if grep -q '^TILES_KEY_PAIR_ID=' <<<"$settings"; then
  tiles_signing_key=$(param tiles-signing-key | base64 -w0)
fi

umask 077
{
  printf '%s\n' "$settings"
  echo "CONNECTION_STRING=$connection"
  echo "ORIGIN_VERIFY=$origin_verify"
  if [[ -n $tiles_signing_key ]]; then echo "TILES_SIGNING_KEY=$tiles_signing_key"; fi
  echo "API_IMAGE=$image"
} > .env.new
mv .env.new .env

docker compose pull --quiet
docker compose up --detach --no-build --remove-orphans --wait --wait-timeout 180

# Drop this repository's older images (about 2 GB each); the running one stays.
mapfile -t old < <(docker images --format '{{.Repository}}:{{.Tag}}' "${image%:*}" | grep -vxF "$image" || true)
if (( ${#old[@]} )); then
  docker rmi "${old[@]}" || echo "kept older images that are still in use"
fi
docker compose ps
