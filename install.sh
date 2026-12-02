#!/bin/sh
# Installs the spoolman_offline Moonraker component on the printer.
set -eu

# Creality keeps everything under /usr/data, other Klipper hosts (RatOS) under $HOME
if [ -d /usr/data/printer_data ]; then
    CONFIG_DIR="${CONFIG_DIR:-/usr/data/printer_data/config}"
    MOONRAKER_DIR="${MOONRAKER_DIR:-/usr/data/moonraker/moonraker}"
else
    CONFIG_DIR="${CONFIG_DIR:-$HOME/printer_data/config}"
    MOONRAKER_DIR="${MOONRAKER_DIR:-$HOME/moonraker}"
fi
API="${API:-http://127.0.0.1:7125}"
SELF_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
CONF="$CONFIG_DIR/moonraker.conf"
TARGET="$MOONRAKER_DIR/moonraker/components/spoolman_offline.py"

fail() { echo "ERROR: $*" >&2; exit 1; }

[ -f "$CONF" ] || fail "Cannot find $CONF"
[ -d "$MOONRAKER_DIR/moonraker/components" ] || fail "Cannot find Moonraker in $MOONRAKER_DIR"
grep -q '^\[spoolman\]' "$CONF" || fail "[spoolman] is not configured in $CONF"

STATE="$(wget -qO- "$API/printer/objects/query?print_stats" 2>/dev/null || true)"
case "$STATE" in
    *'"state": "printing"'*|*'"state":"printing"'*|*'"state": "paused"'*|*'"state":"paused"'*)
        fail "A print is running; install later" ;;
esac

BACKUP_DIR="$CONFIG_DIR/spoolman-offline-backup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP_DIR"
cp -p "$CONF" "$BACKUP_DIR/moonraker.conf"

ln -sf "$SELF_DIR/component/spoolman_offline.py" "$TARGET"

# keep Moonraker's own checkout clean for its update manager
EXCLUDE="$MOONRAKER_DIR/.git/info/exclude"
if [ -f "$EXCLUDE" ] && ! grep -qx 'moonraker/components/spoolman_offline.py' "$EXCLUDE"; then
    echo 'moonraker/components/spoolman_offline.py' >> "$EXCLUDE"
fi

if ! grep -q '^\[spoolman_offline\]' "$CONF"; then
    printf '\n[spoolman_offline]\ninterval: 60\n' >> "$CONF"
fi

# a git checkout can be updated from Fluidd/Mainsail
if [ -d "$SELF_DIR/.git" ] && ! grep -q '^\[update_manager spoolman-offline\]' "$CONF"; then
    cat >> "$CONF" <<EOT

[update_manager spoolman-offline]
type: git_repo
channel: dev
path: $SELF_DIR
origin: https://github.com/jigurdas/spoolman-offline.git
primary_branch: main
managed_services: moonraker
EOT
fi

# Creality's "restart" can race and leave Moonraker down: stop, wait, start
INIT=/etc/init.d/S56moonraker_service
if [ -x "$INIT" ]; then
    "$INIT" stop || true
    tries=0
    while [ -f /var/run/moonraker.pid ] && kill -0 "$(cat /var/run/moonraker.pid)" 2>/dev/null; do
        tries=$((tries + 1))
        [ "$tries" -le 30 ] || fail "Moonraker did not stop"
        sleep 1
    done
    "$INIT" start
elif command -v systemctl >/dev/null 2>&1; then
    sudo systemctl restart moonraker
else
    echo "Restart Moonraker manually"
fi

echo "Installed. Backup: $BACKUP_DIR"
