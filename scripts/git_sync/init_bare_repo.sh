#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    echo "Usage: sh init_bare_repo.sh /absolute/private/path/imagegen-studio.git" >&2
    exit 2
fi
case "$1" in
    /*.git) repo=$1 ;;
    *) echo "Expected an absolute path ending in .git" >&2; exit 2 ;;
esac

if [ -e "$repo" ] || [ -L "$repo" ]; then
    echo "Repository path already exists: $repo" >&2
    exit 1
fi

umask 077
mkdir -p -- "$(dirname -- "$repo")"
mkdir -m 700 -- "$repo"
git init --bare --initial-branch=main -- "$repo"
git --git-dir="$repo" config receive.denyNonFastForwards true
git --git-dir="$repo" config receive.denyDeletes true
