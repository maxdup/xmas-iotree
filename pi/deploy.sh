#!/usr/bin/env bash
# Deploys your current branch to the tree's Pi.
#
#   pi/deploy.sh                    # uses the address saved by `python tree.py pull`
#   pi/deploy.sh 192.168.3.129
#
# It builds the web app here (the Pi is too slow to), makes the Pi's checkout
# match your pushed branch, copies the build over and restarts the services.
# Changes made directly to tracked files on the Pi are overwritten; uploaded
# scripts, data/ and anything else untracked are left alone.
# Settings: TREE_SSH_USER (default pi), TREE_DIR (default /var/www/xmas-iotree).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

ADDR="${1:-}"
if [[ -z "$ADDR" ]]; then
  ADDR="$(python3 -c 'import json; print(json.load(open("data/tree.json"))["url"])' 2>/dev/null || true)"
fi
ADDR="${ADDR#http://}"; ADDR="${ADDR#https://}"; ADDR="${ADDR%%/*}"
if [[ -z "$ADDR" ]]; then
  echo "Which tree? Run: pi/deploy.sh <address>   (or python tree.py pull <address> first)" >&2
  exit 1
fi
USER_AT="${TREE_SSH_USER:-pi}@$ADDR"
DIR="${TREE_DIR:-/var/www/xmas-iotree}"

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  echo "You have uncommitted changes. Commit and push them first: the Pi pulls from GitHub." >&2
  exit 1
fi
git fetch -q origin "$BRANCH" || { echo "Push $BRANCH to GitHub first: git push -u origin $BRANCH" >&2; exit 1; }
if [[ "$(git rev-parse HEAD)" != "$(git rev-parse "origin/$BRANCH")" ]]; then
  echo "$BRANCH isn't pushed yet. Run: git push" >&2
  exit 1
fi

echo "== Building the web app"
(cd webapp && { [[ -d node_modules ]] || npm ci; } && npm run build)

# One SSH connection for every step, so you type the password once.
SOCK="$(mktemp -u /tmp/tree-deploy.XXXXXX)"
ssh -fNM -S "$SOCK" -o ControlPersist=60 "$USER_AT"
trap 'ssh -S "$SOCK" -O exit "$USER_AT" 2>/dev/null' EXIT
run() { ssh -S "$SOCK" "$USER_AT" "$@"; }

echo "== Updating $DIR on $ADDR to $BRANCH"
run "cd '$DIR' && git fetch -q origin '$BRANCH' && git checkout -q -f -B '$BRANCH' 'origin/$BRANCH' && git log -1 --oneline"

echo "== Copying the web app build"
rsync -a --delete -e "ssh -S $SOCK" webapp/build/ "$USER_AT:$DIR/webapp/build/"

echo "== Restarting"
ssh -t -S "$SOCK" "$USER_AT" "sudo systemctl restart apache2 neopixel"
echo "Deployed $(git log -1 --format='%h %s') to http://$ADDR"
