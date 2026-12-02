#!/bin/sh
# Removes the component. Unsent usage stays in the data directory.
set -eu

if [ -d /usr/data/printer_data ]; then
    CONFIG_DIR="${CONFIG_DIR:-/usr/data/printer_data/config}"
    MOONRAKER_DIR="${MOONRAKER_DIR:-/usr/data/moonraker/moonraker}"
else
    CONFIG_DIR="${CONFIG_DIR:-$HOME/printer_data/config}"
    MOONRAKER_DIR="${MOONRAKER_DIR:-$HOME/moonraker}"
fi
CONF="$CONFIG_DIR/moonraker.conf"

cp -p "$CONF" "$CONF.before-spoolman-offline-removal"
sed -i '/^\[spoolman_offline\]/,/^$/d' "$CONF"
sed -i '/^\[update_manager spoolman-offline\]/,/^$/d' "$CONF"
rm -f "$MOONRAKER_DIR/moonraker/components/spoolman_offline.py"
echo "Removed. Now restart Moonraker (when nothing is printing)."
