#!/usr/bin/env bash
# Creates an encrypted backup of the deployed chatbot2k instance and uploads it to OneDrive.
#
#   backup_chatbot2k.sh                 weekly backup (run by cron)
#   backup_chatbot2k.sh --pre-deploy    snapshot taken by the deploy script before pulling a new image
#
# The archive is a plain ZIP file, encrypted with age for AGE_RECIPIENT. Only the holder of the
# matching private key can decrypt it (see restore_chatbot2k.sh). Installation: see README.md.
set -Eeuo pipefail

# --- Config (the CHATBOT2K_* variables exist for testing; production uses the defaults) ---
DEPLOY_DIR="${CHATBOT2K_DEPLOY_DIR:-/var/www/vhosts/coder2k.net/chatbot2k}"
BACKUP_ROOT="${CHATBOT2K_BACKUP_ROOT:-/var/backups/chatbot2k}"
RCLONE_REMOTE="${CHATBOT2K_RCLONE_REMOTE:-onedrive:Strato-Server/chatbot2k_backups}"
SEND_ONEDRIVE="${CHATBOT2K_SEND_ONEDRIVE:-true}"
LOCK_FILE="${CHATBOT2K_LOCK_FILE:-/var/lock/backup_chatbot2k.lock}"
# Public key only; the private key is kept offline.
AGE_RECIPIENT="age1xqx88sh70jppskqnv5lmneu5g0krazka4qjyz7k3aeuz07vv6ytqna2v9x"

KEEP_LOCAL=5                # per kind (weekly / pre-deploy), on the server
PRE_DEPLOY_REMOTE_MAX_AGE="90d"  # weekly backups are never deleted from OneDrive

# Paths relative to DEPLOY_DIR. The database is not listed: it is snapshotted separately.
DB_RELATIVE_PATH="storage/database.sqlite"
# Only static/soundboard/ is mounted into the container; the rest of static/ comes from the image.
OPTIONAL_PATHS=(compose.yml deploy.env static/soundboard data)

log() { printf '[%s] %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }

# --- Arguments ---
case "${1:-}" in
  "")           KIND="backup";     REMOTE_DIR="$RCLONE_REMOTE" ;;
  --pre-deploy) KIND="pre-deploy"; REMOTE_DIR="${RCLONE_REMOTE}/pre-deploy" ;;
  *)            die "usage: $0 [--pre-deploy]" ;;
esac
[[ $# -le 1 ]] || die "usage: $0 [--pre-deploy]"

# --- Prep ---
umask 077
[[ -f "${DEPLOY_DIR}/.env" ]] || die "${DEPLOY_DIR}/.env not found"
[[ -f "${DEPLOY_DIR}/${DB_RELATIVE_PATH}" ]] || die "${DEPLOY_DIR}/${DB_RELATIVE_PATH} not found"
for tool in age python3 unzip zip; do
  command -v "$tool" >/dev/null || die "required tool '$tool' is not installed"
done

mkdir -p "$BACKUP_ROOT"
DATE="$(date -u +'%Y%m%dT%H%M%SZ')"
NAME="chatbot2k-${KIND}-${DATE}.zip.age"
ARCHIVE="${BACKUP_ROOT}/${NAME}"

# The work dir holds the unencrypted ZIP (including secrets): remove it on every exit.
WORK_DIR="$(mktemp -d -p "${TMPDIR:-/var/tmp}" chatbot2k-backup.XXXXXXXX)"
trap 'rm -rf "$WORK_DIR" "${ARCHIVE}.partial"' EXIT

# Backups and restores must not overlap. A pre-deploy snapshot waits for a running weekly backup.
exec 9>"$LOCK_FILE"
flock -w 600 9 || die "another backup or restore is still running"

log "Starting ${KIND} of ${DEPLOY_DIR}"

# --- Snapshot the database (SQLite online backup API; safe while the bot is writing) ---
STAGE_DIR="${WORK_DIR}/stage"
mkdir -p "${STAGE_DIR}/$(dirname "$DB_RELATIVE_PATH")"
log "Snapshotting database ${DB_RELATIVE_PATH}"
ALEMBIC_REVISION="$(python3 - "${DEPLOY_DIR}/${DB_RELATIVE_PATH}" "${STAGE_DIR}/${DB_RELATIVE_PATH}" <<'PY'
import pathlib
import sqlite3
import sys

source_uri = pathlib.Path(sys.argv[1]).resolve().as_uri() + "?mode=ro"
source = sqlite3.connect(source_uri, uri=True, timeout=60)
target = sqlite3.connect(sys.argv[2])
source.backup(target)
source.close()

result = target.execute("PRAGMA integrity_check").fetchone()[0]
if result != "ok":
    sys.exit(f"integrity check of the snapshot failed: {result}")
try:
    print(target.execute("SELECT version_num FROM alembic_version").fetchone()[0])
except sqlite3.Error:
    print("unknown")
target.close()
PY
)"
# Keep the original permissions (the umask above would make them 0700/0600 on restore).
chmod --reference="${DEPLOY_DIR}/$(dirname "$DB_RELATIVE_PATH")" "${STAGE_DIR}/$(dirname "$DB_RELATIVE_PATH")"
chmod --reference="${DEPLOY_DIR}/${DB_RELATIVE_PATH}" "${STAGE_DIR}/${DB_RELATIVE_PATH}"

# --- Manifest (no secrets) ---
IMAGE="unknown"
if command -v docker >/dev/null; then
  container_id="$(cd "$DEPLOY_DIR" && docker compose --env-file deploy.env ps -q chatbot2k 2>/dev/null || true)"
  if [[ -n "$container_id" ]]; then
    IMAGE="$(docker inspect --format '{{.Config.Image}} ({{.Image}})' "$container_id" 2>/dev/null || echo unknown)"
  fi
fi
{
  echo "kind: ${KIND}"
  echo "timestamp_utc: ${DATE}"
  echo "host: $(hostname)"
  echo "deploy_dir: ${DEPLOY_DIR}"
  echo "image: ${IMAGE}"
  echo "alembic_revision: ${ALEMBIC_REVISION}"
} > "${STAGE_DIR}/manifest.txt"

# --- Build the ZIP: files straight from the deployment dir, plus the snapshot and manifest ---
ZIP="${WORK_DIR}/backup.zip"
included=(.env)
for path in "${OPTIONAL_PATHS[@]}"; do
  if [[ -e "${DEPLOY_DIR}/${path}" ]]; then
    included+=("$path")
  else
    log "Note: ${path} does not exist, skipping"
  fi
done
log "Creating ZIP with: ${included[*]} ${DB_RELATIVE_PATH} manifest.txt"
(cd "$DEPLOY_DIR" && zip -r -q "$ZIP" "${included[@]}")
(cd "$STAGE_DIR" && zip -r -q "$ZIP" "$(dirname "$DB_RELATIVE_PATH")" manifest.txt)

log "Verifying ZIP"
unzip -tq "$ZIP" >/dev/null

# --- Encrypt ---
log "Encrypting to ${ARCHIVE}"
age --encrypt --recipient "$AGE_RECIPIENT" --output "${ARCHIVE}.partial" "$ZIP"
mv "${ARCHIVE}.partial" "$ARCHIVE"
log "Archive size: $(du -h "$ARCHIVE" | cut -f1)"

# --- Upload ---
if [[ "$SEND_ONEDRIVE" == "true" ]]; then
  log "Uploading to ${REMOTE_DIR}"
  if [[ "$KIND" == "pre-deploy" ]]; then
    # An OneDrive outage must not block a deploy: the local snapshot is enough for a rollback.
    rclone copy -v "$ARCHIVE" "$REMOTE_DIR" || log "WARNING: upload failed, the snapshot is only stored locally"
    log "Deleting pre-deploy snapshots older than ${PRE_DEPLOY_REMOTE_MAX_AGE} from ${REMOTE_DIR}"
    rclone delete -v --min-age "$PRE_DEPLOY_REMOTE_MAX_AGE" --include 'chatbot2k-pre-deploy-*.zip.age' "$REMOTE_DIR" \
      || log "WARNING: deleting old pre-deploy snapshots from OneDrive failed"
  else
    rclone copy -v "$ARCHIVE" "$REMOTE_DIR"
  fi
fi

# --- Local retention (only after a successful upload, so failed runs keep older copies) ---
mapfile -t outdated < <(
  find "$BACKUP_ROOT" -maxdepth 1 -type f -name "chatbot2k-${KIND}-*.zip.age" -printf '%f\n' \
    | sort -r | tail -n +"$((KEEP_LOCAL + 1))"
)
for file in "${outdated[@]}"; do
  log "Deleting old local copy ${file}"
  rm -f -- "${BACKUP_ROOT}/${file}"
done

log "Done: ${NAME}"
