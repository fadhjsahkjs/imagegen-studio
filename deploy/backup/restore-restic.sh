#!/usr/bin/env bash
set -euo pipefail
umask 077

: "${RESTIC_REPOSITORY:?Set RESTIC_REPOSITORY}"
if [[ $# -ne 2 ]]; then
  echo "Usage: $0 <snapshot-id|latest> <isolated-data-directory>" >&2
  exit 2
fi
python_bin=${STUDIO_BACKUP_PYTHON:-python}
work=$(mktemp -d "${STUDIO_BACKUP_TMPDIR:-${TMPDIR:-/tmp}}/imagegen-studio-restore.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT

restic restore --tag imagegen-studio --target "$work" -- "$1"
"$python_bin" -m imagegen_studio.backup restore-verify "$work/snapshot" "$2"
