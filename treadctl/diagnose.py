"""`treadctl diagnose`: describe a treadmill well enough to support it without owning one.

The report lists what the machine exposes, what it claims to support, and a
short recording of raw packets. Attach it to a bug report or a new profile.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import time
from pathlib import Path

from . import __version__, ftms, profiles

DEVICE_INFO = {
    "manufacturer": "00002a29-0000-1000-8000-00805f9b34fb",
    "model": "00002a24-0000-1000-8000-00805f9b34fb",
    "firmware": "00002a26-0000-1000-8000-00805f9b34fb",
    "hardware": "00002a27-0000-1000-8000-00805f9b34fb",
    "software": "00002a28-0000-1000-8000-00805f9b34fb",
}


def mask(address: str) -> str:
    """Keep the vendor half of a Bluetooth address, hide the half that identifies the unit."""
    parts = address.split(":")
    return ":".join(parts[:3] + ["XX"] * (len(parts) - 3)) if len(parts) == 6 else "hidden"


def summarize_trailing(packets: list[dict]) -> dict:
    """Describe the bytes after the standard fields - the usual home of vendor extras."""
    lengths = sorted({len(p["trailing"]) // 2 for p in packets})
    values = [p["trailing"] for p in packets if p["trailing"]]
    return {
        "lengths": lengths,
        "changes_over_time": len(set(values)) > 1,
        "first": values[0] if values else "",
        "last": values[-1] if values else "",
        "hint": ("Bytes that grow while you walk are often a step counter. "
                 "Walk a known number of steps and compare first and last.") if values else "",
    }


async def collect(device, name: str | None, seconds: float) -> dict:
    from bleak import BleakClient
    report: dict = {"treadctl": __version__, "created": dt.datetime.now().isoformat(timespec="seconds"),
                    "name": name or "", "address": mask(device.address)}
    async with BleakClient(device, timeout=20) as client:
        report["services"] = [
            {"uuid": service.uuid,
             "characteristics": [{"uuid": char.uuid, "properties": sorted(char.properties)}
                                 for char in service.characteristics]}
            for service in client.services]

        async def read(uuid):
            if client.services.get_characteristic(uuid) is None:
                return None
            try:
                return bytes(await client.read_gatt_char(uuid))
            except Exception as exc:
                return f"read failed: {exc}"

        info = {}
        for label, uuid in DEVICE_INFO.items():
            value = await read(uuid)
            if isinstance(value, bytes):
                info[label] = value.decode("utf-8", "replace").strip("\x00 ")
        report["device_information"] = info

        def decoded(value, parser):
            if not isinstance(value, bytes):
                return {"raw": None, "note": value or "characteristic not present"}
            return {"raw": value.hex(), "decoded": parser(value)}

        report["feature"] = decoded(await read(ftms.FEATURE), ftms.parse_feature)
        report["speed_range"] = decoded(await read(ftms.SPEED_RANGE), ftms.parse_speed_range)
        report["incline_range"] = decoded(await read(ftms.INCLINE_RANGE), ftms.parse_incline_range)
        report["control_point"] = client.services.get_characteristic(ftms.CONTROL_POINT) is not None

        profile = profiles.pick(name)
        report["profile"] = profile.id
        packets, events = [], []
        started = time.monotonic()

        def on_data(_, payload):
            raw = bytes(payload)
            sample = ftms.parse_treadmill_data(raw)
            trailing = sample.pop("trailing", b"")
            sample.update(profile.decode_extras(trailing))
            packets.append({"t": round(time.monotonic() - started, 2), "raw": raw.hex(),
                            "trailing": trailing.hex(), "decoded": sample})

        def on_status(_, payload):
            event = ftms.parse_machine_status(bytes(payload))
            events.append({"t": round(time.monotonic() - started, 2), **event})

        await client.start_notify(ftms.TREADMILL_DATA, on_data)
        if client.services.get_characteristic(ftms.MACHINE_STATUS) is not None:
            await client.start_notify(ftms.MACHINE_STATUS, on_status)
        await asyncio.sleep(seconds)

    report["packets"] = packets
    report["machine_status"] = events
    report["trailing_bytes"] = summarize_trailing(packets)
    return report


def summary(report: dict) -> str:
    lines = [f"Treadmill: {report['name'] or '(no name)'}  [{report['address']}]"]
    info = report.get("device_information") or {}
    if info:
        lines.append("  " + ", ".join(f"{k}: {v}" for k, v in info.items()))
    feature = (report["feature"].get("decoded") or {})
    lines.append(f"Measures: {', '.join(feature.get('features', [])) or 'not reported'}")
    lines.append(f"Accepts targets: {', '.join(feature.get('targets', [])) or 'not reported'}")
    for label, key, unit in (("Speed range", "speed_range", "km/h"), ("Incline range", "incline_range", "%")):
        rng = report[key].get("decoded")
        lines.append(f"{label}: " + (f"{rng['min']}-{rng['max']} {unit}, step {rng['step']}" if rng else "not reported"))
    lines.append(f"Remote control: {'control point present' if report['control_point'] else 'not available'}")
    lines.append(f"Profile matched: {report['profile']}")
    lines.append(f"Recorded {len(report['packets'])} data packets, {len(report['machine_status'])} status events")
    trailing = report["trailing_bytes"]
    if trailing["first"]:
        lines.append(f"Extra bytes after the standard fields: {trailing['first']} -> {trailing['last']}"
                     f" ({'changing' if trailing['changes_over_time'] else 'constant'})")
        if report["profile"] == "generic":
            lines.append("  " + trailing["hint"])
    return "\n".join(lines)


def write(report: dict, path: Path) -> Path:
    path.write_text(json.dumps(report, indent=1), encoding="utf-8")
    return path
