#!/bin/bash
# Replace the project the local ticket runner works on. Run as root.
#
#   switch-project.sh [-b branch] [-t 'test command'] <repo-url>
#
# Clones the new project and puts the runner's own branch (--push in local.args)
# on top of the given or default branch, or continues it if the remote has it
# already. Commits the ticket board and test command there and pushes that
# branch, and only that one. Then stops the runner, deletes the old project
# (asking first if it holds work that isn't pushed) and starts the runner again.
# If anything goes wrong before the delete, the old project stays as it was.
# Files the old project's .gitignore covers are deleted without asking.
set -euo pipefail

SERVICE=pyharness@local
ARGS=/etc/pyharness/local.args
UNIT=/etc/systemd/system/pyharness@.service

die() { echo "error: $*" >&2; exit 1; }
usage() { echo "usage: $(basename "$0") [-b branch] [-t 'test command'] <repo-url>" >&2; exit 1; }

branch= test_cmd=
while getopts b:t: opt; do
    case $opt in
        b) branch=$OPTARG ;;
        t) test_cmd=$OPTARG ;;
        *) usage ;;
    esac
done
shift $((OPTIND - 1))
[ $# = 1 ] || usage
url=$1
[ "$(id -u)" = 0 ] || die "run this as root"

OWNER=$(sed -n 's/^User=//p' "$UNIT")
[ -n "$OWNER" ] || die "no User= in $UNIT"
home=$(getent passwd "$OWNER" | cut -d: -f6)

# The folder is whatever the service is set to work in.
dir=$(grep -x -A1 -e '-C' "$ARGS" | sed -n 2p) || true
[ -n "$dir" ] || die "no -C folder in $ARGS"
dir=$(realpath -m "$dir")
board=$(grep -x -A1 -e '--board' "$ARGS" | sed -n 2p) || true
[ -n "$board" ] || die "no --board folder in $ARGS"
# It gets deleted, so make sure it is a folder of the runner's own.
[[ $dir == /?*/?* ]] || die "refusing to replace $dir: it is not at least two levels deep"
[[ $home/ != "$dir"/* ]] || die "refusing to replace $dir: it contains the home folder of $OWNER"
[ ! -e "$dir" ] || [ "$(stat -c %U "$dir")" = "$OWNER" ] || die "refusing to replace $dir: it does not belong to $OWNER"

work=$(grep -x -A1 -e '--push' "$ARGS" | sed -n 2p) || true   # empty: no own branch, no push

as_owner() { runuser -u "$OWNER" -- env HOME="$home" "$@"; }   # git never runs as root

new=$(mktemp -d "$(dirname "$dir")/.new-project.XXXXXX")
restart=
cleanup() {
    rm -rf "$new"
    if [ -n "$restart" ]; then systemctl start "$SERVICE"; fi
}
trap cleanup EXIT
chown "$OWNER:$(id -gn "$OWNER")" "$new"; chmod 755 "$new"

cd /
echo "Cloning $url"
as_owner git clone ${branch:+--branch "$branch"} -- "$url" "$new"
if [ -n "$work" ]; then
    if as_owner git -C "$new" show-ref -q --verify "refs/remotes/origin/$work"; then
        echo "Continuing the existing branch $work${branch:+ (-b $branch is not used)}"
        as_owner git -C "$new" checkout -q "$work"
    else
        echo "Creating the branch $work from ${branch:-the default branch}"
        as_owner git -C "$new" checkout -q --no-track -b "$work"
    fi
fi
if [ -n "$test_cmd" ]; then
    printf '%s\n' "$test_cmd" | as_owner tee "$new/pyharness.test" >/dev/null
fi
# Git doesn't track empty folders, so each stage gets a .gitkeep.
for stage in TODO Testing Doing Done Failed; do
    as_owner mkdir -p "$new/$board/$stage"
    as_owner touch "$new/$board/$stage/.gitkeep"
done
# Paths the project's .gitignore covers are left out.
as_owner git -C "$new" add -A
if ! as_owner git -C "$new" diff --cached --quiet; then
    as_owner git -C "$new" -c core.hooksPath=/dev/null \
        -c user.name=pyharness -c user.email=pyharness@localhost \
        commit -q -m "Set up pyharness: ticket board and test command"
    echo "Committed the pyharness setup"
fi
if [ -n "$work" ]; then
    # Before anything is deleted: this also proves that the account may push.
    as_owner git -C "$new" push -q -u origin "refs/heads/$work:refs/heads/$work" ||
        die "could not push $work: does $OWNER have write access? The old project is unchanged"
    echo "Pushed $work"
fi

# "activating" is a runner waiting to be restarted, e.g. while the model server is down.
state=$(systemctl is-active "$SERVICE") || true
if [ "$state" = active ] || [ "$state" = activating ]; then
    echo "Stopping $SERVICE"
    restart=1
    systemctl stop "$SERVICE"
fi

# What would be lost? A git command that fails counts as "something".
unsaved=
if [ -e "$dir/.git" ]; then
    changes=$(as_owner git -C "$dir" status --short 2>&1) || changes="could not check: $changes"
    commits=$(as_owner git -C "$dir" log --oneline HEAD --branches --not --remotes 2>&1) || commits="could not check: $commits"
    stashes=$(as_owner git -C "$dir" stash list 2>&1) || stashes="could not check: $stashes"
    [ -z "$changes" ] || unsaved+=$'Uncommitted files, tickets included:\n'"$changes"$'\n'
    [ -z "$commits" ] || unsaved+=$'Commits that are not pushed:\n'"$commits"$'\n'
    [ -z "$stashes" ] || unsaved+=$'Stashes:\n'"$stashes"$'\n'
elif [ -d "$dir" ]; then
    files=$(find "$dir" -type f -not -path "$dir/$board/.locks/*")
    [ -z "$files" ] || unsaved=$'Files (not a git repository):\n'"$files"$'\n'
fi
if [ -n "$unsaved" ]; then
    printf '\n%s\n' "$unsaved"
    read -r -p "Delete all of this from $dir? Type yes: " answer || answer=
    [ "$answer" = yes ] || die "cancelled, the old project is unchanged"
fi

rm -rf "$dir"
mv -T "$new" "$dir"

echo "Now in $dir: $(as_owner git -C "$dir" log -1 --format='%h %s' 2>/dev/null || echo 'an empty repository')"
if [ -f "$dir/pyharness.test" ]; then
    echo "Test command: $(cat "$dir/pyharness.test")"
else
    echo "No pyharness.test in this project: the runner will not check the agent's work."
fi
[ -n "$restart" ] && echo "Starting $SERVICE" || echo "$SERVICE was not running; start it with: systemctl start $SERVICE"
echo "Tickets go in $board/TODO${work:+: commit and push them to $work, or put them in $dir/$board/TODO}"
