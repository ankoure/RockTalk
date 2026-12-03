#!/bin/bash
# Start a batch job on the runner (terraform/batch_runner.tf). rocktalk/ops/batch_run.py
# sends this through SSM, as root, after copying the job's code to
# /srv/rocktalk/jobs/<id>/src. It runs run-job.sh as user rocktalk in a
# transient systemd unit, rocktalk-job-<id>, so the job outlives the SSM
# command and the idle timer sees it.
#
#   start-job.sh JOB_ID BUCKET REGION MAX_HOURS
set -euo pipefail

job=$1 bucket=$2 region=$3 max_hours=$4
[[ $job =~ ^[0-9]{8}T[0-9]{6}Z-[a-z0-9-]{1,40}-[a-z0-9]{4}$ ]] || { echo "bad job id: $job" >&2; exit 2; }
[[ $bucket =~ ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ ]] || { echo "bad bucket: $bucket" >&2; exit 2; }
[[ $region =~ ^[a-z]{2}-[a-z]+-[0-9]$ ]] || { echo "bad region: $region" >&2; exit 2; }
[[ $max_hours =~ ^[0-9]{1,3}$ ]] || { echo "bad max hours: $max_hours" >&2; exit 2; }

touch /var/lib/rocktalk/last-active
dir=/srv/rocktalk/jobs/$job
chown -R rocktalk:rocktalk "$dir"

systemd-run --unit="rocktalk-job-$job" --uid=rocktalk --gid=rocktalk \
  --working-directory="$dir" \
  --property=RuntimeMaxSec="${max_hours}h" \
  --setenv=HOME=/srv/rocktalk --setenv=UV_CACHE_DIR=/var/cache/uv \
  --setenv=TMPDIR=/srv/rocktalk/tmp --setenv=AWS_DEFAULT_REGION="$region" \
  /bin/bash "$dir/src/deploy/batch/run-job.sh" "$job" "$bucket"
echo "started rocktalk-job-$job"
