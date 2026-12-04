"""Working out what a treadmill can do: ranges, remote control, extras."""
from __future__ import annotations

DEFAULT_SPEED = {"min": 1.0, "max": 12.0, "step": 0.1}
DEFAULT_INCLINE = {"min": 0.0, "max": 15.0, "step": 1.0}


def _complete(limits: dict, default: dict) -> dict:
    out = {"min": float(limits["min"]), "max": float(limits["max"]),
           "step": float(limits.get("step") or default["step"])}
    return out


def resolve(cfg, profile, feature: dict | None, speed_range: dict | None,
            incline_range: dict | None, has_control_point: bool) -> dict:
    """Combine what the user set, what the profile says and what the machine reports.

    Precedence for a range: config file, then profile, then the machine's own
    report, then a conservative default. A range of None means that setting
    is not available on this treadmill.
    """
    targets = set(feature["targets"]) if feature else None      # None = the machine did not say

    def choose(configured, profiled, reported, target_name, default):
        if configured:
            return _complete(configured, default)
        if profiled:
            return _complete(profiled, default)
        if not has_control_point:
            return None
        if reported:
            return _complete(reported, default)
        if targets is not None:
            return dict(default) if target_name in targets else None
        return dict(default) if target_name == "speed" else None

    return {
        "control": bool(has_control_point),
        "speed": choose(cfg.speed_limits, profile.speed, speed_range, "speed", DEFAULT_SPEED),
        "incline": choose(cfg.incline_limits, profile.incline, incline_range, "inclination", DEFAULT_INCLINE),
        "steps": profile.steps is not None,
        "speed_step": cfg.speed_step,
    }


def clamp(value: float, limits: dict) -> float:
    """Snap a requested value onto the treadmill's grid and into its range."""
    step = limits.get("step") or 0.1
    snapped = round(round(value / step) * step, 2)
    return min(limits["max"], max(limits["min"], snapped))
