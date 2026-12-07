#!/usr/bin/env bash
# Back up and restore the Label Studio project (#244; docs/nlp/labelstudio.md).
#
#   rocktalk/nlp/ls_backup.sh                         # back up, keep a copy here, copy it to S3
#   rocktalk/nlp/ls_backup.sh --local                 # the same, without S3
#   rocktalk/nlp/ls_backup.sh restore <backup> [--force]
#
# A backup is a directory named for its UTC time, holding:
#
#   labelstudio.dump      pg_dump (custom format) of Label Studio's database:
#                         projects, tasks, predictions, annotations, users.
#                         This is the backup, and restore reads it.
#   project-<id>.json.gz  each project's JSON export, every task: readable
#                         without Label Studio, and by ls_tasks.py's --export
#                         once unzipped.
#
# The last $LS_BACKUP_KEEP (default 14) stay in $LS_BACKUP_DIR (default
# ~/.local/share/rocktalk-labelstudio-backups). S3 keeps every one, under
# s3://$BUCKET_NAME/nlp/labelstudio/<time>/.
#
# restore's <backup> is a backup directory, a labelstudio.dump, or
# s3://<bucket>/nlp/labelstudio/<time>/. It goes into the stack that
# COMPOSE_PROJECT_NAME names (default rocktalk-labelstudio). If that stack's database
# already holds Label Studio's tables, restore refuses without --force, which
# replaces them. Test a restore on a second stack instead:
#
#   COMPOSE_PROJECT_NAME=labelstudio-restore LS_PORT=8081 rocktalk/nlp/ls_backup.sh restore s3://...
#
# Reads BUCKET_NAME, AWS_PROFILE, AWS_REGION, LABEL_STUDIO_URL and
# LABEL_STUDIO_API_KEY from the environment, else from the repo's .env.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
compose=(docker compose -f "$repo/deploy/labelstudio/compose.yaml")
stack=${COMPOSE_PROJECT_NAME:-rocktalk-labelstudio}
backups=${LS_BACKUP_DIR:-$HOME/.local/share/$stack-backups}
keep=${LS_BACKUP_KEEP:-14}

die() { echo "ls_backup: $*" >&2; exit 1; }

# A directory to remove on exit: a backup not finished, a downloaded dump.
cleanup=
trap 'if [[ -n $cleanup ]]; then rm -rf "$cleanup"; fi' EXIT

# The environment's value, else the last NAME= line of the repo's .env.
env_value() {
  local v=${!1:-}
  if [[ -z $v && -f $repo/.env ]]; then
    v=$(sed -n "s/^$1=//p" "$repo/.env" | tail -n1)
    v=${v%\"}; v=${v#\"}; v=${v%\'}; v=${v#\'}
  fi
  printf '%s' "$v"
}

aws_env() {
  local name value
  for name in AWS_PROFILE AWS_REGION; do
    value=$(env_value "$name")
    if [[ -n $value ]]; then export "$name=$value"; fi
  done
}

running() { "${compose[@]}" ps --status running --services 2>/dev/null | grep -qx "$1"; }

psql_() { "${compose[@]}" exec -T db psql -U labelstudio -d labelstudio -XAtq "$@"; }

counts() {
  psql_ -c "select (select count(*) from project) || ' projects, '
    || (select count(*) from task) || ' tasks, '
    || (select count(*) from task_completion) || ' annotations, '
    || (select count(*) from prediction) || ' predictions'"
}

backup() {
  local upload=1 bucket=
  case ${1:-} in
    --local) upload= ;;
    "") ;;
    *) die "unknown option $1" ;;
  esac
  if [[ -n $upload ]]; then
    bucket=$(env_value BUCKET_NAME)
    [[ -n $bucket ]] || die "BUCKET_NAME isn't set (environment or .env). --local backs up without S3."
    command -v aws > /dev/null || die "no aws CLI. --local backs up without S3."
  fi

  local stamp dir part
  stamp=$(date -u +%Y-%m-%dT%H%M%SZ)
  dir=$backups/$stamp
  part=$dir.part
  mkdir -p "$part"
  cleanup=$part

  local started_db=
  if ! running db; then
    echo "starting the database for the dump"
    "${compose[@]}" up -d --wait db
    started_db=1
  fi
  "${compose[@]}" exec -T db pg_dump -U labelstudio -d labelstudio -Fc > "$part/labelstudio.dump"
  # pg_restore reads the whole archive: a cut-off dump fails here
  "${compose[@]}" exec -T db pg_restore --list < "$part/labelstudio.dump" > /dev/null
  echo "dump: $(du -h "$part/labelstudio.dump" | cut -f1); $(counts)"
  if [[ -n $started_db ]]; then "${compose[@]}" stop db; fi

  local warning=
  if ! running app; then
    warning="Label Studio isn't running, so there's no JSON export"
  elif (cd "$repo" && uv run --quiet python rocktalk/nlp/ls_tasks.py export --out "$part"); then
    find "$part" -maxdepth 1 -name 'project-*.json' -exec gzip {} +
  else
    warning="the JSON export failed"
  fi

  mv "$part" "$dir"
  cleanup=
  echo "-> $dir"

  if [[ -n $upload ]]; then
    aws_env
    aws s3 cp --recursive --only-show-errors "$dir" "s3://$bucket/nlp/labelstudio/$stamp/"
    echo "-> s3://$bucket/nlp/labelstudio/$stamp/"
  fi

  find "$backups" -mindepth 1 -maxdepth 1 -type d -name '20*Z' | sort | head -n -"$keep" \
    | xargs -r rm -rf --

  if [[ -n $warning ]]; then
    echo "ls_backup: warning: $warning. The dump is backed up." >&2
    exit 2
  fi
}

restore() {
  local src= force=
  while (($#)); do
    case $1 in
      --force) force=1 ;;
      -*) die "unknown option $1" ;;
      *) src=$1 ;;
    esac
    shift
  done
  [[ -n $src ]] || die "restore needs a backup: a directory, a labelstudio.dump, or s3://.../nlp/labelstudio/<time>/"

  local tmp dump
  tmp=$(mktemp -d)
  cleanup=$tmp
  case $src in
    s3://*)
      aws_env
      aws s3 cp --only-show-errors "${src%/}/labelstudio.dump" "$tmp/labelstudio.dump"
      dump=$tmp/labelstudio.dump
      ;;
    *)
      if [[ -d $src ]]; then dump=$src/labelstudio.dump; else dump=$src; fi
      [[ -f $dump ]] || die "no dump at $dump"
      ;;
  esac

  "${compose[@]}" up -d --wait db
  local tables
  tables=$(psql_ -c "select count(*) from information_schema.tables where table_schema = 'public'")
  if ((tables > 0)) && [[ -z $force ]]; then
    die "the $stack stack's database isn't empty ($(counts)). Restoring replaces it: pass --force," \
      "or restore into a second stack (COMPOSE_PROJECT_NAME=labelstudio-restore LS_PORT=8081)."
  fi
  "${compose[@]}" stop app
  # One transaction: if any of it fails, the database is left as it was.
  "${compose[@]}" exec -T db pg_restore -U labelstudio -d labelstudio \
    --clean --if-exists --no-owner --single-transaction < "$dump"
  "${compose[@]}" up -d --wait app
  echo "restored $src into the $stack stack: $(counts)"
  echo "open http://localhost:${LS_PORT:-8080} and sign in as before; access tokens from another stack don't work here"
}

case ${1:-} in
  restore) shift; restore "$@" ;;
  -h|--help) sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//;p}' "${BASH_SOURCE[0]}" ;;
  *) backup "$@" ;;
esac
