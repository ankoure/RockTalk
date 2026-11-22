#!/bin/bash
# First-boot setup for the RockTalk API box (terraform/instance.tf), run once
# as root by cloud-init. It only prepares the box. The deploy-api workflow's
# first run writes compose.yaml, the Caddyfile and .env to /opt/rocktalk and
# starts the stack (deploy/deploy.sh).
#
# A Terraform template: instance.tf fills in compose_version and ecr_registry.
# Edits reach a new box only (instance.tf ignores user_data drift).
# shellcheck disable=SC2154  # compose_version, ecr_registry: template variables
set -euxo pipefail

# The Elastic IP is attached seconds after launch, which changes the public
# address under any download in flight, so retry the network steps.
dnf install -y --setopt=retries=10 docker amazon-ecr-credential-helper
systemctl enable --now docker

# AL2023's docker package ships the engine without the compose v2 plugin.
mkdir -p /usr/libexec/docker/cli-plugins
curl -fsSL --retry 10 --retry-all-errors --retry-delay 3 \
  "https://github.com/docker/compose/releases/download/${compose_version}/docker-compose-linux-aarch64" \
  -o /usr/libexec/docker/cli-plugins/docker-compose
chmod +x /usr/libexec/docker/cli-plugins/docker-compose
docker compose version

# Pull from ECR with the instance role: the credential helper signs in on
# demand, so there's no docker login to expire. deploy.sh runs docker as root
# with DOCKER_CONFIG=/root/.docker.
mkdir -p /root/.docker
printf '{"credHelpers": {"%s": "ecr-login"}}\n' "${ecr_registry}" > /root/.docker/config.json

# 2 GiB of swap as a safety net under the API container's memory cap.
dd if=/dev/zero of=/swapfile bs=1M count=2048
chmod 600 /swapfile
mkswap /swapfile
swapon /swapfile
echo "/swapfile none swap sw 0 0" >> /etc/fstab
echo "vm.swappiness=10" > /etc/sysctl.d/99-swappiness.conf
sysctl --system

mkdir -p /opt/rocktalk/deploy
touch /opt/rocktalk/.bootstrap-complete
