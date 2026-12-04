"""Treadmill profiles: small TOML files describing what is non-standard about a model.

A treadmill that follows FTMS needs no profile at all. A profile is for the
extras and the quirks: a step counter the vendor appends to the standard
packet, speed limits the machine reports wrongly, and so on.

Profiles are looked up in two places, user files first:

    ~/.config/treadctl/profiles/*.toml      your own, never touched by updates
    <package>/profiles/*.toml               shipped with treadctl
"""
from __future__ import annotations

import fnmatch
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import config

BUILTIN_DIR = Path(__file__).parent / "profiles"


class ProfileError(ValueError):
    pass


@dataclass
class Steps:
    """Where the session step count sits in the bytes after the standard fields."""
    offset: int = 0
    length: int = 3
    byteorder: str = "little"

    def decode(self, trailing: bytes) -> int | None:
        chunk = trailing[self.offset:self.offset + self.length]
        if len(chunk) < self.length:
            return None
        return int.from_bytes(chunk, self.byteorder)


@dataclass
class Profile:
    id: str
    name: str
    names: list[str] = field(default_factory=list)      # glob patterns for the Bluetooth name
    steps: Steps | None = None
    speed: dict | None = None                            # {"min","max","step"} overriding the machine
    incline: dict | None = None
    notes: str = ""
    source: str = "builtin"                              # "builtin" or "user"

    def matches(self, device_name: str | None) -> bool:
        if not device_name:
            return False
        low = device_name.lower()
        return any(fnmatch.fnmatchcase(low, pattern.lower()) for pattern in self.names)

    def decode_extras(self, trailing: bytes) -> dict:
        """Vendor extras found after the standard FTMS fields."""
        out = {}
        if self.steps is not None:
            steps = self.steps.decode(trailing)
            if steps is not None:
                out["steps"] = steps
        return out


GENERIC = Profile(id="generic", name="Generic FTMS treadmill")

_RANGE_KEYS = {"min", "max", "step"}


def _range(table, what: str, path: Path) -> dict | None:
    if table is None:
        return None
    if not isinstance(table, dict) or not set(table) <= _RANGE_KEYS or not {"min", "max"} <= set(table):
        raise ProfileError(f"{path.name}: [limits.{what}] needs min and max (and optionally step)")
    values = {key: float(value) for key, value in table.items()}
    if values["max"] <= values["min"]:
        raise ProfileError(f"{path.name}: [limits.{what}] max must be greater than min")
    values.setdefault("step", 0.1 if what == "speed" else 1.0)
    if values["step"] <= 0:
        raise ProfileError(f"{path.name}: [limits.{what}] step must be positive")
    return values


def load_file(path: Path, source: str = "builtin") -> Profile:
    """Read and validate one profile. Raises ProfileError with a readable message."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError(f"{path.name}: not valid TOML: {exc}") from exc
    known = {"name", "notes", "match", "steps", "limits"}
    unknown = set(raw) - known
    if unknown:
        raise ProfileError(f"{path.name}: unknown key(s): {', '.join(sorted(unknown))}")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ProfileError(f"{path.name}: 'name' is required")
    names = (raw.get("match") or {}).get("names")
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
        raise ProfileError(f"{path.name}: [match] names must be a non-empty list of Bluetooth name patterns")
    if any(n.strip("*?") == "" for n in names):
        raise ProfileError(f"{path.name}: a pattern made only of wildcards would match every treadmill")

    steps = None
    if "steps" in raw:
        table = raw["steps"]
        if not isinstance(table, dict) or set(table) - {"offset", "length", "byteorder"}:
            raise ProfileError(f"{path.name}: [steps] accepts offset, length and byteorder")
        steps = Steps(offset=int(table.get("offset", 0)), length=int(table.get("length", 3)),
                      byteorder=str(table.get("byteorder", "little")))
        if steps.offset < 0 or not 1 <= steps.length <= 4 or steps.byteorder not in ("little", "big"):
            raise ProfileError(f"{path.name}: [steps] offset >= 0, length 1-4, byteorder little or big")

    limits = raw.get("limits") or {}
    if not isinstance(limits, dict) or set(limits) - {"speed", "incline"}:
        raise ProfileError(f"{path.name}: [limits] accepts speed and incline tables")
    return Profile(id=path.stem, name=name.strip(), names=names, steps=steps,
                   speed=_range(limits.get("speed"), "speed", path),
                   incline=_range(limits.get("incline"), "incline", path),
                   notes=str(raw.get("notes", "")).strip(), source=source)


def load_all(user_dir: Path | None = None) -> tuple[list[Profile], list[str]]:
    """All usable profiles, user ones first, plus messages for files that failed to load."""
    user_dir = user_dir if user_dir is not None else config.config_dir() / "profiles"
    profiles: list[Profile] = []
    errors: list[str] = []
    seen: set[str] = set()
    for directory, source in ((user_dir, "user"), (BUILTIN_DIR, "builtin")):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.toml")):
            if path.stem in seen:
                continue                                  # a user file replaces the builtin of the same name
            try:
                profiles.append(load_file(path, source))
                seen.add(path.stem)
            except (ProfileError, OSError) as exc:
                errors.append(str(exc))
    return profiles, errors


def pick(device_name: str | None, wanted: str = "auto", user_dir: Path | None = None) -> Profile:
    """The profile for a treadmill: the one named in the config, else matched by Bluetooth name."""
    profiles, _ = load_all(user_dir)
    if wanted and wanted != "auto":
        for profile in profiles:
            if profile.id == wanted:
                return profile
        return GENERIC
    for profile in profiles:
        if profile.matches(device_name):
            return profile
    return GENERIC
