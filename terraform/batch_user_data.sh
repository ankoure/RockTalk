#!/bin/bash
# First-boot setup for the RockTalk batch runner (terraform/batch_runner.tf),
# run once as root by cloud-init on every box launched from the template. It
# only prepares the box: the scripts that run jobs (deploy/batch/*.sh) ship
# with each job's code, and rocktalk/ops/batch_run.py waits for
# /var/lib/rocktalk/bootstrap-complete.
#
# A Terraform template: batch_runner.tf fills in uv_version, idle_minutes,
# bucket and region, so bash's own braces are written $${...}. An edit reaches
# the next box launched after terraform apply.
# shellcheck disable=SC2154  # uv_version, idle_minutes, bucket, region: template variables
set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive

# Package mirrors and downloads fail now and then: retry the network steps.
for _ in 1 2 3 4 5; do
  apt-get update -y && break
  sleep 10
done
# The workstation's toolchain (Ubuntu 24.04): tippecanoe for build_tiles.py,
# tesseract for the OCR passes, ogr2ogr for .mdb conversion.
apt-get install -y --no-install-recommends -o Acquire::Retries=10 \
  ca-certificates curl gdal-bin python3 tesseract-ocr tesseract-ocr-eng tippecanoe unzip

# The aws CLI fetches jobs and stores their logs. AWS's own package, not the
# snap: snaps refuse users whose home is outside /home ("home directories
# outside of /home needs configuration"), and jobs run as rocktalk, at
# /srv/rocktalk.
work=$(mktemp -d)
curl -fsSL --retry 10 --retry-all-errors \
  https://awscli.amazonaws.com/awscli-exe-linux-aarch64.zip -o "$work/awscliv2.zip"
unzip -q "$work/awscliv2.zip" -d "$work"
"$work/aws/install" --bin-dir /usr/local/bin --install-dir /usr/local/aws-cli
aws --version

# uv, the same version as the lockfile and the Dockerfile, from its release.
curl -fsSL --retry 10 --retry-all-errors \
  "https://github.com/astral-sh/uv/releases/download/${uv_version}/uv-aarch64-unknown-linux-gnu.tar.gz" \
  | tar -xz -C /usr/local/bin --strip-components=1
uv --version

# Jobs run as this user, under /srv/rocktalk: jobs/<id>/src is each job's
# code, s3-cache the S3 cache, state/review the review/ folder every job
# shares (so extract_pdf_dmu --all resumes from its run log). review/ outlives
# the box in S3: see rocktalk-review-sync below.
useradd --system --create-home --home-dir /srv/rocktalk --shell /bin/bash rocktalk
install -d -o rocktalk -g rocktalk -m 755 /srv/rocktalk/jobs /srv/rocktalk/tmp \
  /srv/rocktalk/s3-cache /srv/rocktalk/state /srv/rocktalk/state/review /var/cache/uv
install -d -m 755 /var/lib/rocktalk
sudo -u rocktalk -H env UV_CACHE_DIR=/var/cache/uv uv python install 3.13

# Power off once no job has run for idle_minutes. The instance's shutdown
# behaviour is "terminate", so this ends it, disk and all; the next
# batch_run.py submit launches a new one.
cat > /usr/local/bin/rocktalk-idle-stop <<'EOF'
#!/bin/bash
set -euo pipefail
idle_seconds=$(( IDLE_MINUTES * 60 ))
stamp=/var/lib/rocktalk/last-active
# Into a variable, not piped to grep -q: with pipefail, a SIGPIPE would read
# as "no job running" and power off under one.
jobs=$(systemctl list-units --type=service --state=active,activating --no-legend --plain \
  'rocktalk-job-*' || true)
if [[ -n "$jobs" ]]; then
  touch "$stamp"
  exit 0
fi
# Never in the first minutes after a boot: batch_run.py started it for a job.
uptime_seconds=$(cut -d. -f1 /proc/uptime)
(( uptime_seconds < idle_seconds )) && exit 0
last=$(stat -c %Y "$stamp" 2>/dev/null || echo 0)
(( $(date +%s) - last < idle_seconds )) && exit 0
find /srv/rocktalk/jobs -mindepth 1 -maxdepth 1 -mtime +7 -exec rm -rf {} +
logger -t rocktalk-idle-stop "no job for $IDLE_MINUTES minutes: powering off (the box terminates)"
systemctl poweroff
EOF
chmod 755 /usr/local/bin/rocktalk-idle-stop

cat > /etc/systemd/system/rocktalk-idle-stop.service <<EOF
[Unit]
Description=Power off the RockTalk batch runner when no job has run for a while

[Service]
Type=oneshot
Environment=IDLE_MINUTES=${idle_minutes}
ExecStart=/usr/local/bin/rocktalk-idle-stop
EOF

cat > /etc/systemd/system/rocktalk-idle-stop.timer <<'EOF'
[Unit]
Description=Check every 5 minutes whether the RockTalk batch runner is idle

[Timer]
OnBootSec=5min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF

# review/ between boxes lives in s3://bucket/batch/state/review/. It comes
# down once at boot, before any job starts. It goes up after each job
# (deploy/batch/run-job.sh) and as the box shuts down, whether the idle timer,
# batch_run.py stop or the console ended it. Neither direction deletes, so
# nothing in S3 is ever removed. Two boxes at once (two submits racing) would
# both write there; the later copy of a file wins.
cat > /usr/local/bin/rocktalk-review-sync <<'EOF'
#!/bin/bash
# rocktalk-review-sync down|up: copy the runner's review/ from or to S3.
set -euo pipefail
here=/srv/rocktalk/state/review/
there=s3://${bucket}/batch/state/review/
case "$1" in
  down) aws s3 sync --only-show-errors --region ${region} "$there" "$here" ;;
  up)   aws s3 sync --only-show-errors --region ${region} "$here" "$there" ;;
  *)    echo "usage: rocktalk-review-sync down|up" >&2; exit 2 ;;
esac
EOF
chmod 755 /usr/local/bin/rocktalk-review-sync

cat > /etc/systemd/system/rocktalk-review.service <<'EOF'
[Unit]
Description=Bring the RockTalk batch runner's review/ folder from S3, and put it back at shutdown
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
User=rocktalk
Environment=HOME=/srv/rocktalk
ExecStart=/usr/local/bin/rocktalk-review-sync down
ExecStop=/usr/local/bin/rocktalk-review-sync up
TimeoutSec=600

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
# The timer first: if review/ can't come down, the box still powers off.
systemctl enable --now rocktalk-idle-stop.timer
systemctl enable --now rocktalk-review.service
touch /var/lib/rocktalk/last-active /var/lib/rocktalk/bootstrap-complete
