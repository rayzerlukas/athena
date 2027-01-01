#!/bin/sh
# Database backups for athena (backup service: athena-backup locally, backup on Umbrel;
# image postgres:17-alpine).
#
#   backup.sh loop     back up now, then every BACKUP_INTERVAL_HOURS (default 24)
#   backup.sh once [label]  one backup + rotation; a label (e.g. pre-0.2.0) gives its own file
#   backup.sh rotate   only delete old backups
#
# Backups: $BACKUP_DIR/athena-YYYY-MM-DD[-label].dump (pg_dump custom format; a second run
# on the same day replaces that day's file). Kept: every backup of the last 7 days and the
# Sunday backups of the last 35 days. Each run records its outcome as the heartbeat
# `backup` in the database, which the status page reads.
# With $FILES_DIR (athena's data directory) the user's uploads are copied to
# $BACKUP_DIR/uploads too: unlike downloads, they can't be crawled again. A file deleted
# in athena stays in the copy.
# Connection: the usual libpq variables (PGHOST, PGUSER, PGPASSWORD, PGDATABASE).
# Restore: see docs/setup.md#backups-and-restore.
set -u

BACKUP_DIR="${BACKUP_DIR:-/backups}"
FILES_DIR="${FILES_DIR:-}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-7}"
KEEP_WEEKLY_DAYS="${BACKUP_KEEP_WEEKLY_DAYS:-35}"

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) backup: $*"; }

days_between() {  # days from $1 to $2 (YYYY-MM-DD)
  echo $(( ($(date -d "$2" +%s) - $(date -d "$1" +%s)) / 86400 ))
}

rotate() {
  TODAY="${BACKUP_TODAY:-$(date +%Y-%m-%d)}"  # per run: the loop runs for days; override in tests
  for file in "$BACKUP_DIR"/athena-*.dump; do
    [ -e "$file" ] || continue
    day=$(basename "$file" .dump | sed 's/^athena-//' | cut -c1-10)  # without a label
    age=$(days_between "$day" "$TODAY" 2>/dev/null) || { log "skipping $file"; continue; }
    weekday=$(date -d "$day" +%u)
    if [ "$age" -gt "$KEEP_DAYS" ] && { [ "$weekday" != 7 ] || [ "$age" -gt "$KEEP_WEEKLY_DAYS" ]; }; then
      rm -f "$file" && log "deleted $file"
    fi
  done
}

record() {  # record() ok|failed <detail json fields>
  if [ "$1" = ok ]; then
    data="jsonb_build_object('ok', true, 'last_success', now()) || '$2'::jsonb"
  else
    data="jsonb_build_object('ok', false, 'last_success',
          (SELECT data->'last_success' FROM heartbeats WHERE component = 'backup')) || '$2'::jsonb"
  fi
  psql -q -v ON_ERROR_STOP=1 -c "
    INSERT INTO heartbeats (component, at, data) VALUES ('backup', now(), $data)
    ON CONFLICT (component) DO UPDATE SET at = excluded.at, data = excluded.data" \
    || log "could not record the result in the database"
}

copy_uploads() {
  [ -n "$FILES_DIR" ] && [ -d "$FILES_DIR/_uploads" ] || return 0
  mkdir -p "$BACKUP_DIR/uploads" && cp -R -p "$FILES_DIR/_uploads/." "$BACKUP_DIR/uploads/"
}

backup() {  # backup [label]
  TODAY="${BACKUP_TODAY:-$(date +%Y-%m-%d)}"
  mkdir -p "$BACKUP_DIR"
  label=$(printf %s "${1:-}" | tr -c "A-Za-z0-9._-" "_")
  target="$BACKUP_DIR/athena-$TODAY${label:+-$label}.dump"
  if pg_dump --format=custom --file="$target.tmp" 2>"$BACKUP_DIR/.error"; then
    mv "$target.tmp" "$target"
    size=$(wc -c < "$target" | tr -d ' ')
    log "wrote $target ($size bytes)"
    if ! copy_uploads; then
      log "could not copy the uploads"
      record failed "{\"error\": \"could not copy the uploaded files\"}"
      return 1
    fi
    record ok "{\"file\": \"$(basename "$target")\", \"bytes\": $size}"
    rotate
  else
    error=$(head -c 300 "$BACKUP_DIR/.error" | tr '\n"\\'"'" '    ')
    rm -f "$target.tmp"
    log "pg_dump failed: $error"
    record failed "{\"error\": \"$error\"}"
    return 1
  fi
}

case "${1:-loop}" in
  once) backup "${2:-}" ;;
  rotate) rotate ;;
  loop)
    while true; do
      backup
      sleep $(( ${BACKUP_INTERVAL_HOURS:-24} * 3600 ))
    done
    ;;
  *) echo "usage: $0 loop|once|rotate" >&2; exit 2 ;;
esac
