#!/bin/sh
# Install or update pyharness and its ticket-runner services. Run as root.
#
#   install.sh --url http://<model server>:<port> [--user name] [--dir folder]
#   install.sh                  update an existing installation
#
#   --url    the llama-server the local runner uses
#   --user   the account the agent works as (default: pyharness, created if missing)
#   --dir    the folder it works in (default: workspace in that account's home)
#
# Needs pyharness.pyz next to this script or in ../dist (made by build.py).
# Safe to re-run: existing files in /etc/pyharness are kept.
set -eu
cd "$(dirname "$0")"
die() { echo "error: $*" >&2; exit 1; }

url='' user='' dir=''
while [ $# -gt 0 ]; do
    case $1 in
        --url|--user|--dir) [ $# -ge 2 ] || die "$1 needs a value" ;;
        *) sed -n '2,12s/^# \{0,1\}//p' "$0" >&2; exit 1 ;;
    esac
    case $1 in
        --url) url=$2 ;;
        --user) user=$2 ;;
        --dir) dir=$2 ;;
    esac
    shift 2
done
[ "$(id -u)" = 0 ] || die "run this as root"

pyz=pyharness.pyz
[ -f "$pyz" ] || pyz=../dist/pyharness.pyz
[ -f "$pyz" ] || die "no pyharness.pyz; run python3 build.py first"
python3 "$pyz" --help >/dev/null || die "$pyz does not run"

unit=/etc/systemd/system/pyharness@.service
args=/etc/pyharness/local.args
value() { grep -x -A1 -e "$1" "$args" | sed -n 2p; }    # the line after an option

# An existing installation keeps its settings; they are read back from its files.
[ -n "$user" ] || [ ! -e "$unit" ] || user=$(sed -n 's/^User=//p' "$unit")
if [ -e "$args" ]; then
    [ -z "$url$dir" ] || die "already configured; change --url and -C in $args instead"
    url=$(value --url)
    dir=$(value -C)
    board=$(value --board)
    [ -n "$dir" ] && [ -n "$board" ] || die "no -C or --board in $args"
else
    [ -n "$url" ] || die "--url is required, e.g. --url http://192.168.1.10:8080"
    board=tickets
fi
user=${user:-pyharness}
if ! id "$user" >/dev/null 2>&1; then
    [ "$user" = pyharness ] || die "user '$user' does not exist"
    useradd --system --create-home --shell /bin/bash pyharness
fi
home=$(getent passwd "$user" | cut -d: -f6)
dir=$(realpath -m "${dir:-$home/workspace}")

# Everything in the folder is handed to the user, so it must not be a shared one.
case $dir in
    /usr/*|/etc/*|/bin/*|/sbin/*|/lib*|/boot/*|/dev/*|/proc/*|/sys/*|/run/*|/root/*)
        die "refusing to use the system folder $dir" ;;
    /*/*) ;;
    *) die "refusing to use $dir: choose a folder at least two levels deep" ;;
esac
case $home/ in "$dir"/*) die "refusing to use $dir: it contains the home folder of $user" ;; esac
case $url$dir$home in *[\|\&\\]*) die "| & and \\ are not supported in the URL or folders" ;; esac

missing=
command -v bwrap >/dev/null || missing="$missing bubblewrap"
command -v git >/dev/null || missing="$missing git"
if [ -n "$missing" ]; then
    command -v apt-get >/dev/null || die "install these first:$missing"
    apt-get update -q
    # shellcheck disable=SC2086
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q $missing
fi

# render <mode> <template> <target>: fill in the @NAME@ placeholders.
render() {
    install -m "$1" /dev/null "$3"
    sed -e "s|@USER@|$user|g" -e "s|@HOME@|$home|g" -e "s|@DIR@|$dir|g" \
        -e "s|@URL@|$url|g" -e "s|@BOARD@|$board|g" "$2" > "$3"
}

install -d -m 755 /opt/pyharness /etc/pyharness
# Coming from a version without --push: turn it on in the existing settings, once.
add_sync=
if [ -e /opt/pyharness/pyharness.pyz ] && ! python3 /opt/pyharness/pyharness.pyz --help | grep -q -e '--push'; then
    add_sync=1
fi
install -m 755 "$pyz" /opt/pyharness/pyharness.pyz
install -m 755 switch-project.sh /opt/pyharness/switch-project.sh
render 644 README-pyharness.md /opt/README-pyharness.md
render 644 pyharness@.service "$unit"
for f in local.args cloud.args cloud.env; do
    if [ -e "/etc/pyharness/$f" ]; then
        echo "kept /etc/pyharness/$f"
    else
        case $f in *.env) mode=600 ;; *) mode=644 ;; esac
        render "$mode" "$f" "/etc/pyharness/$f"
    fi
done

# The test command moved from the service into each project (pyharness.test).
# Drop the old option and its value, which this version no longer accepts.
for f in /etc/pyharness/*.args; do
    if grep -qx -e '--test-cmd' "$f"; then
        sed -i '/^--test-cmd$/,+1d' "$f"
        echo "removed --test-cmd from $f"
    fi
    if [ -n "$add_sync" ] && ! grep -qx -e '--pull' -e '--push' "$f"; then
        printf '%s\n' --pull --push ticket-runner-dev >> "$f"
        echo "added --pull and --push ticket-runner-dev to $f"
    fi
done

# The agent must be able to write everything in its own folder.
install -d "$dir"
chown -R "$user:$(id -gn "$user")" "$dir"

systemctl daemon-reload
systemctl enable pyharness@local
systemctl restart pyharness@local
systemctl try-restart pyharness@cloud    # only if you have turned it on
sleep 8

echo
for name in local cloud; do
    echo "$name: $(systemctl is-enabled "pyharness@$name" || true), $(systemctl is-active "pyharness@$name" || true)"
done
journalctl -u pyharness@local -n 8 --no-pager || true
echo "Next: /opt/README-pyharness.md"
