#!/bin/bash
# Removes the daemon, the command and the Python environment.
# Your settings and recorded walks are kept.
set -euo pipefail
data="${XDG_DATA_HOME:-$HOME/.local/share}/treadctl"
config="${XDG_CONFIG_HOME:-$HOME/.config}"

if grep -q '"moving": true' "${XDG_STATE_HOME:-$HOME/.local/state}/treadctl/status.json" 2>/dev/null &&
   systemctl --user --quiet is-active treadctl.service; then
  echo "The treadmill is moving. Stop walking first, then run this again." >&2
  exit 1
fi
systemctl --user disable --now treadctl.service 2>/dev/null || true
rm -f "$config/systemd/user/treadctl.service" "$HOME/.local/bin/treadctl"
systemctl --user daemon-reload
rm -rf "$data/venv"
echo "Removed. Kept: $config/treadctl (settings, your profiles) and your recorded walks."
echo "The bar widget is removed with: omarchy plugin remove lukaszkw.treadmill"
