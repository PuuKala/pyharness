#!/bin/sh
# Run one small ticket through a throwaway board with the real model. Run as the
# runner's account. The URL defaults to the installed local runner's.
# Usage: smoke-test.sh [pyz] [model url]
set -eu
pyz=${1:-/opt/pyharness/pyharness.pyz}
url=${2:-$(grep -x -A1 -e '--url' /etc/pyharness/local.args | sed -n 2p)}
export GIT_AUTHOR_NAME=pyharness GIT_AUTHOR_EMAIL=pyharness@localhost
export GIT_COMMITTER_NAME=pyharness GIT_COMMITTER_EMAIL=pyharness@localhost
dir=$(mktemp -d "$HOME/pyharness-smoke.XXXXXX")
git init -q "$dir"
mkdir -p "$dir/tickets/TODO"
echo 'python3 -m unittest -q' > "$dir/pyharness.test"
echo 'Create slug.py with slugify(text): lowercase, runs of non-alphanumerics become one "-", no leading or trailing "-".' \
    > "$dir/tickets/TODO/001-slugify.md"
start=$(date +%s)
python3 "$pyz" -C "$dir" --board tickets --url "$url" \
    --max-steps 40 --runner-id smoke --once 2> "$dir.log" || true
echo "took $(( $(date +%s) - start )) s; log: $dir.log"
python3 "$pyz" -C "$dir" --board tickets --status
git -C "$dir" log --oneline || true
[ -f "$dir/tickets/Done/001-slugify.md" ] && echo "SMOKE TEST PASSED" || { echo "SMOKE TEST FAILED"; tail -5 "$dir.log"; exit 1; }
