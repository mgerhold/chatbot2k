#!/usr/bin/env bash
# Restores a backup created by backup_chatbot2k.sh.
#
#   restore_chatbot2k.sh --list            list the backups on the server and in OneDrive
#   restore_chatbot2k.sh [--yes] BACKUP    restore BACKUP: a path to a .zip.age file, or the file
#                                          name of a backup on the server or in OneDrive
#
# The script asks for the age private key (AGE-SECRET-KEY-1...). The key is never written to disk.
# Before anything is replaced, the bot is stopped and the current state is moved to
# DEPLOY_DIR/pre-restore-<timestamp>/, so a restore can be undone by hand.
set -Eeuo pipefail

# --- Config (the CHATBOT2K_* variables exist for testing; production uses the defaults) ---
DEPLOY_DIR="${CHATBOT2K_DEPLOY_DIR:-/var/www/vhosts/coder2k.net/chatbot2k}"
BACKUP_ROOT="${CHATBOT2K_BACKUP_ROOT:-/var/backups/chatbot2k}"
RCLONE_REMOTE="${CHATBOT2K_RCLONE_REMOTE:-onedrive:Strato-Server/chatbot2k_backups}"
LOCK_FILE="${CHATBOT2K_LOCK_FILE:-/var/lock/backup_chatbot2k.lock}"
# Owner of restored files when DEPLOY_DIR does not exist yet (fresh server).
DEFAULT_OWNER="${CHATBOT2K_OWNER:-deploy-chatbot2k:docker}"

# Everything a backup contains, relative to DEPLOY_DIR (manifest.txt is informational only).
# Only static/soundboard/ is mounted into the container; the rest of static/ comes from the image.
# Older backups that contain all of static/ restore fine: only their soundboard folder is used.
RESTORED_PATHS=(.env compose.yml deploy.env storage static/soundboard data)

log() { printf '[%s] %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }
usage() { die "usage: $0 --list | $0 [--yes] <backup file or name>"; }

compose() { (cd "$DEPLOY_DIR" && docker compose --env-file deploy.env "$@"); }

# --- Arguments ---
ASSUME_YES=false
BACKUP=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --list)
      log "Local backups in ${BACKUP_ROOT}:"
      find "$BACKUP_ROOT" -maxdepth 1 -type f -name 'chatbot2k-*.zip.age' -printf '  %f\n' 2>/dev/null | sort
      log "Weekly backups in ${RCLONE_REMOTE}:"
      rclone lsf --files-only --include 'chatbot2k-*.zip.age' "$RCLONE_REMOTE" | sort | sed 's/^/  /'
      log "Pre-deploy snapshots in ${RCLONE_REMOTE}/pre-deploy:"
      rclone lsf --files-only --include 'chatbot2k-*.zip.age' "${RCLONE_REMOTE}/pre-deploy" | sort | sed 's/^/  /'
      exit 0
      ;;
    --yes) ASSUME_YES=true ;;
    -*) usage ;;
    *) [[ -z "$BACKUP" ]] || usage; BACKUP="$1" ;;
  esac
  shift
done
[[ -n "$BACKUP" ]] || usage
[[ $EUID -eq 0 ]] || die "must run as root (restored files are chowned to the deployment user)"
for tool in age unzip; do
  command -v "$tool" >/dev/null || die "required tool '$tool' is not installed"
done

# --- Prep ---
umask 077
# The work dir holds the decrypted backup (including secrets): remove it on every exit.
WORK_DIR="$(mktemp -d -p "${TMPDIR:-/var/tmp}" chatbot2k-restore.XXXXXXXX)"
trap 'rm -rf "$WORK_DIR"' EXIT

exec 9>"$LOCK_FILE"
flock -n 9 || die "a backup or restore is running, try again later"

# --- Locate the backup ---
if [[ -f "$BACKUP" ]]; then
  ARCHIVE="$BACKUP"
elif [[ "$BACKUP" =~ ^chatbot2k-(backup|pre-deploy)-[0-9]{8}T[0-9]{6}Z\.zip\.age$ ]]; then
  if [[ -f "${BACKUP_ROOT}/${BACKUP}" ]]; then
    ARCHIVE="${BACKUP_ROOT}/${BACKUP}"
  else
    remote_dir="$RCLONE_REMOTE"
    [[ "${BASH_REMATCH[1]}" == "pre-deploy" ]] && remote_dir="${RCLONE_REMOTE}/pre-deploy"
    log "Downloading ${BACKUP} from ${remote_dir}"
    rclone copy -v "${remote_dir}/${BACKUP}" "$WORK_DIR"
    ARCHIVE="${WORK_DIR}/${BACKUP}"
    [[ -f "$ARCHIVE" ]] || die "${BACKUP} not found in ${remote_dir}"
  fi
else
  die "'${BACKUP}' is neither a file nor a backup name (see --list)"
fi
log "Using ${ARCHIVE}"

# --- Decrypt (the key only ever lives in this shell's memory and an anonymous pipe) ---
read -r -s -p "Paste the age private key (AGE-SECRET-KEY-1...): " AGE_KEY
echo >&2
[[ "$AGE_KEY" == AGE-SECRET-KEY-1* ]] || die "that does not look like an age private key"
log "Decrypting"
age --decrypt --identity <(printf '%s\n' "$AGE_KEY") --output "${WORK_DIR}/backup.zip" "$ARCHIVE"
unset AGE_KEY

log "Verifying and extracting ZIP"
unzip -tq "${WORK_DIR}/backup.zip" >/dev/null
EXTRACTED="${WORK_DIR}/extracted"
mkdir "$EXTRACTED"
unzip -q "${WORK_DIR}/backup.zip" -d "$EXTRACTED"
for required in .env storage/database.sqlite manifest.txt; do
  [[ -f "${EXTRACTED}/${required}" ]] || die "the backup does not contain ${required}"
done

echo "--- manifest.txt ---"
cat "${EXTRACTED}/manifest.txt"
echo "--------------------"

# --- Confirm ---
ASIDE_DIR="${DEPLOY_DIR}/pre-restore-$(date -u +'%Y%m%dT%H%M%SZ')"
if [[ "$ASSUME_YES" != "true" ]]; then
  echo "This stops chatbot2k and replaces ${RESTORED_PATHS[*]} in ${DEPLOY_DIR}."
  echo "The current state is moved to ${ASIDE_DIR}."
  read -r -p "Type 'restore' to continue: " answer
  [[ "$answer" == "restore" ]] || die "aborted, nothing was changed"
fi

# --- Stop the bot ---
if [[ -f "${DEPLOY_DIR}/compose.yml" ]]; then
  log "Stopping chatbot2k"
  compose down
fi

# From here on, tell how to recover if anything fails.
trap 'log "ERROR: restore failed. The previous state is in ${ASIDE_DIR}; move it back by hand."' ERR

# --- Move the current state aside ---
if [[ -d "$DEPLOY_DIR" ]]; then
  OWNER="$(stat -c '%U:%G' "$DEPLOY_DIR")"
else
  OWNER="$DEFAULT_OWNER"
  mkdir -p "$DEPLOY_DIR"
  chown "$OWNER" "$DEPLOY_DIR"
  chmod 755 "$DEPLOY_DIR"
fi
mkdir -p "$ASIDE_DIR"
for path in "${RESTORED_PATHS[@]}"; do
  if [[ -e "${DEPLOY_DIR}/${path}" ]]; then
    log "Moving ${path} to ${ASIDE_DIR}/"
    mkdir -p "$(dirname "${ASIDE_DIR}/${path}")"
    mv "${DEPLOY_DIR}/${path}" "${ASIDE_DIR}/${path}"
  fi
done

# --- Put the backup in place ---
for path in "${RESTORED_PATHS[@]}"; do
  if [[ -e "${EXTRACTED}/${path}" ]]; then
    log "Restoring ${path}"
    parent="$(dirname "${DEPLOY_DIR}/${path}")"
    if [[ ! -d "$parent" ]]; then
      install -d -m 755 -o "${OWNER%%:*}" -g "${OWNER##*:}" "$parent"
    fi
    mv "${EXTRACTED}/${path}" "${DEPLOY_DIR}/${path}"
    chown -R "$OWNER" "${DEPLOY_DIR}/${path}"
  fi
done
# The secrets are only read by docker compose (as the owner or root), whatever mode the backup has.
chmod 600 "${DEPLOY_DIR}/.env"
trap - ERR

# --- Start the bot (the entrypoint migrates an older database to the current schema) ---
if [[ -f "${DEPLOY_DIR}/compose.yml" ]]; then
  log "Starting chatbot2k"
  compose up -d --wait
fi

log "Restore finished."
if rmdir "$ASIDE_DIR" 2>/dev/null; then
  log "There was no previous state to move aside."
else
  log "The previous state is in ${ASIDE_DIR} (it contains secrets). Delete it once everything works."
fi
