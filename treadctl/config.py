"""Paths and the user configuration file (~/.config/treadctl/config.toml)."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


def _xdg(variable: str, fallback: str) -> Path:
    value = os.environ.get(variable)
    return Path(value) if value else Path.home() / fallback


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "treadctl"


def state_dir() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state") / "treadctl"


def default_data_dir() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share") / "treadctl" / "data"


def config_path() -> Path:
    return config_dir() / "config.toml"


def status_path() -> Path:
    return state_dir() / "status.json"


def commands_path() -> Path:
    return state_dir() / "commands"


@dataclass
class Config:
    address: str = ""                 # Bluetooth address; empty = find the only FTMS treadmill nearby
    device_name: str = ""             # informational, written by `treadctl setup`
    profile: str = "auto"             # profile id, or "auto" to match by Bluetooth name
    data_dir: Path = field(default_factory=default_data_dir)
    min_distance_m: int = 20          # shorter sessions are accidental starts and are dropped
    idle_end_s: int = 300             # standing still this long ends the session
    speed_step: float = 0.5           # step of the scroll wheel and `treadctl speed +`
    restore_after_start: bool = False  # after start, return to the last speed and incline
    speed_limits: dict | None = None  # {"min","max","step"}: overrides profile and machine
    incline_limits: dict | None = None
    session_end_hook: str = ""        # command to run after a session is saved
    language: str = ""                # pin the bar widget to one language; empty = follow the desktop

    @property
    def sessions_csv(self) -> Path:
        return self.data_dir / "sessions.csv"

    @property
    def details_dir(self) -> Path:
        return self.data_dir / "details"


def _limits(table) -> dict | None:
    if not isinstance(table, dict) or "min" not in table or "max" not in table:
        return None
    out = {"min": float(table["min"]), "max": float(table["max"])}
    if "step" in table:
        out["step"] = float(table["step"])
    return out if out["max"] > out["min"] else None


def load(path: Path | None = None) -> Config:
    """Read the config file. A missing file means defaults; a broken one raises ValueError."""
    path = path or config_path()
    cfg = Config()
    if not path.exists():
        return cfg
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path}: not valid TOML: {exc}") from exc
    device = raw.get("device", {})
    cfg.address = str(device.get("address", "")).strip().upper()
    cfg.device_name = str(device.get("name", ""))
    cfg.profile = str(device.get("profile", "auto")) or "auto"
    data = raw.get("data", {})
    if data.get("dir"):
        cfg.data_dir = Path(str(data["dir"])).expanduser()
    session = raw.get("session", {})
    cfg.min_distance_m = int(session.get("min_distance_m", cfg.min_distance_m))
    cfg.idle_end_s = int(session.get("idle_end_s", cfg.idle_end_s))
    control = raw.get("control", {})
    cfg.speed_step = float(control.get("speed_step", cfg.speed_step))
    cfg.restore_after_start = bool(control.get("restore_after_start", cfg.restore_after_start))
    limits = raw.get("limits", {})
    cfg.speed_limits = _limits(limits.get("speed"))
    cfg.incline_limits = _limits(limits.get("incline"))
    cfg.session_end_hook = str(raw.get("hooks", {}).get("session_end", ""))
    language = str(raw.get("ui", {}).get("language", "")).strip()
    cfg.language = language if re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]{2})?", language) else ""
    return cfg


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def save_device(address: str, name: str, path: Path | None = None) -> Path:
    """Store the chosen treadmill, keeping every other line of an existing config."""
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    out, in_device, done = [], False, set()
    wanted = {"address": _quote(address.upper()), "name": _quote(name)}

    def flush_missing():
        for key, value in wanted.items():
            if key not in done:
                out.append(f"{key} = {value}")
                done.add(key)

    saw_device = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            if in_device:
                flush_missing()
            in_device = stripped == "[device]"
            saw_device = saw_device or in_device
        elif in_device and "=" in stripped and not stripped.startswith("#"):
            key = stripped.split("=", 1)[0].strip()
            if key in wanted:
                out.append(f"{key} = {wanted[key]}")
                done.add(key)
                continue
        out.append(line)
    if in_device:
        flush_missing()
    if not saw_device:
        if out and out[-1].strip():
            out.append("")
        out.append("[device]")
        flush_missing()
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path


EXAMPLE = """\
# treadctl configuration. Every setting is optional.

[device]
# Written by `treadctl setup`. Leave empty to use the only FTMS treadmill in range.
address = ""
name = ""
# "auto" picks a profile by Bluetooth name. Or name one from `treadctl profiles`.
profile = "auto"

[data]
# Where sessions.csv and the per-second detail files are kept.
# dir = "~/treadmill"

[session]
min_distance_m = 20      # shorter sessions are treated as accidental starts
idle_end_s = 300         # standing still this long ends the session

[control]
speed_step = 0.5         # step of the scroll wheel and `treadctl speed +`, km/h
# After a start, and when you step back on a belt the machine paused, go back
# to the last speed and incline instead of the minimum. The belt accelerates
# on its own, so turn this on only if you want that.
restore_after_start = false

# Limits normally come from the treadmill or its profile. Set them here only
# when both are wrong.
# [limits.speed]
# min = 1.0
# max = 6.0
# step = 0.1
# [limits.incline]
# min = 0
# max = 9
# step = 1

[hooks]
# Command to run after each saved session, for example to sync it somewhere.
# The session is passed in TREADCTL_START, TREADCTL_DISTANCE_M, TREADCTL_STEPS, ...
# session_end = "/home/me/bin/after-walk"

[ui]
# The bar widget follows the desktop language. Set a code such as "pl" to pin
# it to one language without changing the rest of the desktop.
# language = "pl"
"""
