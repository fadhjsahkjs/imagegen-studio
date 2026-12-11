#!/usr/bin/env bash
set -euo pipefail
umask 077

: "${STUDIO_DATA_DIR:?Set STUDIO_DATA_DIR}"
: "${RESTIC_REPOSITORY:?Set RESTIC_REPOSITORY to independent storage}"
python_bin=${STUDIO_BACKUP_PYTHON:-python}
work=$(mktemp -d "${STUDIO_BACKUP_TMPDIR:-${TMPDIR:-/tmp}}/imagegen-studio.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT

snapshot_args=(snapshot "$STUDIO_DATA_DIR" "$work/snapshot")
if [[ -n ${STUDIO_BACKUP_GIT_REPO:-} ]]; then
  snapshot_args+=(--git-repo-dir "$STUDIO_BACKUP_GIT_REPO")
fi
"$python_bin" -m imagegen_studio.backup "${snapshot_args[@]}" >/dev/null

cd "$work"
backup_args=(--tag imagegen-studio)
backup_help=$(restic backup --help)
if [[ $backup_help == *--group-by* ]]; then
  backup_args+=(--group-by host,tags)
fi
restic backup "${backup_args[@]}" snapshot
