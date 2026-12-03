#!/bin/bash
# Run one batch job (rocktalk/ops/batch_run.py) on the runner, as user rocktalk,
# in the systemd unit start-job.sh made:
#
# 1. Write .env (mode 600) from Parameter Store: /rocktalk-batch/settings and
#    the connection string, with its host swapped for the settings' DB_HOST,
#    the one reached over the Crunchy Bridge VPC peering. There's no
#    AWS_PROFILE: the instance role reads S3.
# 2. Point review/ at the runner's shared state folder, so run logs carry over
#    between jobs (extract_pdf_dmu.py --all resumes).
# 3. uv sync, then run the job's argv from job.json, as an array, never
#    through the shell.
# 4. Keep log.txt, status.json and review.tar.gz (the review/ files the job
#    wrote) in s3://BUCKET/batch/jobs/JOB_ID/, the log every 30 seconds, and
#    copy the shared review/ to S3 so the next box has it
#    (rocktalk-review-sync, from terraform/batch_user_data.sh).
#
#   run-job.sh JOB_ID BUCKET
set -uo pipefail

job=$1 bucket=$2
dir=/srv/rocktalk/jobs/$job
src=$dir/src
log=$dir/log.txt
prefix=s3://$bucket/batch/jobs/$job
started=$(date -u +%Y-%m-%dT%H:%M:%SZ)
touch "$dir/started"

put() { aws s3 cp --only-show-errors "$1" "$prefix/$2"; }
status() {  # state, exit code (or null)
  printf '{"state": "%s", "exit_code": %s, "started_at": "%s", "finished_at": "%s"}\n' \
    "$1" "$2" "$started" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$dir/status.json"
  put "$dir/status.json" status.json
}
finish() {  # exit code
  kill "$uploader" 2>/dev/null
  rm -f "$src/.env"
  (cd "$src" && find -L review -type f -newer "$dir/started" -print0 2>/dev/null \
    | tar --null -czf "$dir/review.tar.gz" --files-from=- 2>/dev/null) \
    && put "$dir/review.tar.gz" review.tar.gz
  rocktalk-review-sync up || echo "couldn't copy review/ to S3; it's tried again at shutdown"
  echo "== exit $1 at $(date -u +%H:%M:%SZ)" >> "$log"
  put "$log" log.txt
  status "done" "$1"
  exit "$1"
}

exec >> "$log" 2>&1
echo "== job $job on $(hostname) at $started"
if ! status running null; then
  # batch_run.py follows the job through S3; without it nobody would see the
  # job's outcome. The journal has this line: batch_run.py journal JOB_ID.
  echo "can't write to $prefix, so the job isn't run"
  exit 5
fi
( while sleep 30; do put "$log" log.txt; done ) &
uploader=$!

# Both parameters, or no job: a .env without the settings would run with no
# ROCKTALK_IN_AWS and no database.
if ! settings=$(aws ssm get-parameter --name /rocktalk-batch/settings \
                  --query Parameter.Value --output text) \
   || ! conn=$(aws ssm get-parameter --name /rocktalk-batch/connection-string \
                 --with-decryption --query Parameter.Value --output text) \
   || [[ -z $settings || -z $conn ]]; then
  echo "could not read /rocktalk-batch/settings and /rocktalk-batch/connection-string" \
       "from Parameter Store (docs/deploy.md, \"Batch runner\")"
  finish 3
fi
# The parameter has the public host, for workstations (rocktalk/ops/pull_env.py).
# The runner's public address changes with every box and isn't in the Crunchy
# Bridge firewall, so it uses DB_HOST, the internal one, over the peering.
# The connection string goes through stdin, never onto a command line.
db_host=$(sed -n 's/^DB_HOST=//p' <<< "$settings")
if [[ -z $db_host ]]; then
  echo "no DB_HOST in /rocktalk-batch/settings: connecting to the connection string's own host"
elif ! conn=$(python3 "$src/rocktalk/ops/batch_run.py" replace-host "$db_host" <<< "$conn"); then
  echo "the connection string has no host to replace with DB_HOST"
  finish 3
fi
(umask 077; printf '%s\nCONNECTION_STRING=%s\n' "$settings" "$conn" > "$src/.env")
unset conn

rm -rf "$src/review"
ln -s /srv/rocktalk/state/review "$src/review"

cd "$src" || finish 3
uv sync --frozen --group ocr || finish 4

mapfile -d '' argv < <(python3 -c '
import json, sys
job = json.load(open(sys.argv[1]))
sys.stdout.write("\0".join(job["argv"]) + "\0")' "$dir/job.json")
cwd=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("cwd") or ".")' "$dir/job.json")
cd "$src/$cwd" || finish 3
echo "== in $cwd: ${argv[*]}"

uv run --frozen --group ocr --env-file "$src/.env" -- "${argv[@]}"
finish $?
