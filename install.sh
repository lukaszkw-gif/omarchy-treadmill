#!/bin/bash
# Sets up the treadctl daemon: a Python environment with the Bluetooth library,
# the `treadctl` command, and a user service. Safe to run again after an update.
set -euo pipefail

src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
data="${XDG_DATA_HOME:-$HOME/.local/share}/treadctl"
bin="$HOME/.local/bin"
units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
state="${XDG_STATE_HOME:-$HOME/.local/state}/treadctl"
plugin_id="lukaszkw.treadmill"
enable_widget=1
[[ ${1:-} == --no-widget ]] && enable_widget=0

command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
  { echo "Python 3.11 or newer is required" >&2; exit 1; }

echo "==> Python environment in $data/venv"
mkdir -p "$data" "$bin" "$units"
[[ -x $data/venv/bin/python ]] || python3 -m venv "$data/venv"
"$data/venv/bin/python" -m pip install --quiet --upgrade pip
"$data/venv/bin/python" -m pip install --quiet --upgrade 'bleak>=0.22'

echo "==> Command $bin/treadctl"
cat >"$bin/treadctl" <<WRAPPER
#!/bin/sh
PYTHONPATH="$src" exec "$data/venv/bin/python" -P -m treadctl "\$@"
WRAPPER
chmod +x "$bin/treadctl"

echo "==> User service treadctl.service"
cat >"$units/treadctl.service" <<UNIT
[Unit]
Description=treadctl - Bluetooth treadmill control and logging
After=bluetooth.target

[Service]
Environment=PYTHONPATH=$src
Environment=PYTHONUNBUFFERED=1
ExecStart=$data/venv/bin/python -P -m treadctl daemon
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --quiet treadctl.service

# Restarting drops the Bluetooth link, and some treadmills stop the belt when
# that happens. Never do it under someone who is walking.
if grep -q '"moving": true' "$state/status.json" 2>/dev/null &&
   systemctl --user --quiet is-active treadctl.service; then
  echo "!!  The treadmill is moving, so the running service was left alone."
  echo "    When you have stopped: systemctl --user restart treadctl"
else
  systemctl --user restart treadctl.service
fi

if (( enable_widget )) && command -v omarchy >/dev/null &&
   [[ $src == "${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins/$plugin_id" ]]; then
  echo "==> Omarchy bar widget"
  omarchy-shell -q shell rescanPlugins || true
  omarchy plugin enable "$plugin_id" || echo "    Enable it yourself with: omarchy plugin enable $plugin_id"
fi

case ":$PATH:" in *":$bin:"*) ;; *) echo "Note: $bin is not on your PATH." ;; esac
cat <<DONE

Done. Switch the treadmill on, close the vendor's phone app, and run:
  treadctl status
If more than one treadmill is in range: treadctl setup
Logs: journalctl --user -u treadctl -f
DONE
