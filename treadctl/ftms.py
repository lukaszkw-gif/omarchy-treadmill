"""Bluetooth Fitness Machine Service (FTMS) encoding and decoding.

Pure functions, no I/O, so everything here can be tested against recorded
packets. Field layouts follow the FTMS 1.0 specification.
"""
from __future__ import annotations

SERVICE = "00001826-0000-1000-8000-00805f9b34fb"
FEATURE = "00002acc-0000-1000-8000-00805f9b34fb"
TREADMILL_DATA = "00002acd-0000-1000-8000-00805f9b34fb"
TRAINING_STATUS = "00002ad3-0000-1000-8000-00805f9b34fb"
SPEED_RANGE = "00002ad4-0000-1000-8000-00805f9b34fb"
INCLINE_RANGE = "00002ad5-0000-1000-8000-00805f9b34fb"
CONTROL_POINT = "00002ad9-0000-1000-8000-00805f9b34fb"
MACHINE_STATUS = "00002ada-0000-1000-8000-00805f9b34fb"

# Treadmill Data flag bits
_MORE_DATA = 0x0001          # 0 = instantaneous speed present
_AVG_SPEED = 0x0002
_TOTAL_DISTANCE = 0x0004
_INCLINATION = 0x0008        # inclination + ramp angle setting
_ELEVATION_GAIN = 0x0010     # positive + negative
_INST_PACE = 0x0020
_AVG_PACE = 0x0040
_ENERGY = 0x0080             # total + per hour + per minute
_HEART_RATE = 0x0100
_MET = 0x0200
_ELAPSED = 0x0400
_REMAINING = 0x0800
_FORCE_POWER = 0x1000


def parse_treadmill_data(data: bytes) -> dict:
    """Decode one Treadmill Data notification.

    Returns only the fields the machine actually sent. Bytes left over after
    the standard fields are returned as ``trailing`` - vendors use that space
    for extras such as a step counter, which a profile can then decode.
    A packet that ends early is decoded as far as it goes and flagged with
    ``truncated``; this never raises.
    """
    out: dict = {}
    if len(data) < 2:
        out["truncated"] = True
        return out
    flags = int.from_bytes(data[0:2], "little")
    out["flags"] = flags
    pos = 2

    class _Short(Exception):
        pass

    def take(size: int, signed: bool = False) -> int:
        nonlocal pos
        if pos + size > len(data):
            raise _Short
        value = int.from_bytes(data[pos:pos + size], "little", signed=signed)
        pos += size
        return value

    try:
        if not flags & _MORE_DATA:
            out["speed"] = take(2) / 100                       # km/h
        if flags & _AVG_SPEED:
            out["avg_speed"] = take(2) / 100
        if flags & _TOTAL_DISTANCE:
            out["distance_m"] = take(3)
        if flags & _INCLINATION:
            out["incline"] = take(2, signed=True) / 10         # percent
            out["ramp_angle"] = take(2, signed=True) / 10      # degrees
        if flags & _ELEVATION_GAIN:
            out["elevation_gain_m"] = take(2) / 10
            out["elevation_loss_m"] = take(2) / 10
        if flags & _INST_PACE:
            take(1)
        if flags & _AVG_PACE:
            take(1)
        if flags & _ENERGY:
            total = take(2)
            take(2)
            take(1)
            if total != 0xFFFF:                                # 0xFFFF = not available
                out["kcal"] = total
        if flags & _HEART_RATE:
            bpm = take(1)
            if bpm:
                out["heart_rate"] = bpm
        if flags & _MET:
            take(1)
        if flags & _ELAPSED:
            out["elapsed_s"] = take(2)
        if flags & _REMAINING:
            take(2)
        if flags & _FORCE_POWER:
            take(2, signed=True)
            take(2, signed=True)
    except _Short:
        out["truncated"] = True
        return out
    out["trailing"] = bytes(data[pos:])
    return out


def encode_treadmill_data(speed=None, distance_m=None, incline=None, elevation=None, kcal=None,
                          heart_rate=None, elapsed_s=None, trailing: bytes = b"", extra_flags: int = 0) -> bytes:
    """Build a Treadmill Data packet. Used by tests and for replaying recordings.

    ``extra_flags`` sets bits this encoder has no field for, such as the
    reserved bit 13 some vendors raise alongside their trailing bytes.
    """
    flags = extra_flags
    body = b""
    if speed is None:
        flags |= _MORE_DATA
    else:
        body += round(speed * 100).to_bytes(2, "little")
    if distance_m is not None:
        flags |= _TOTAL_DISTANCE
        body += int(distance_m).to_bytes(3, "little")
    if incline is not None:
        flags |= _INCLINATION
        body += round(incline * 10).to_bytes(2, "little", signed=True) + b"\x00\x00"
    if elevation is not None:
        flags |= _ELEVATION_GAIN
        body += round(elevation[0] * 10).to_bytes(2, "little") + round(elevation[1] * 10).to_bytes(2, "little")
    if kcal is not None:
        flags |= _ENERGY
        body += int(kcal).to_bytes(2, "little") + b"\xff\xff\xff"
    if heart_rate is not None:
        flags |= _HEART_RATE
        body += int(heart_rate).to_bytes(1, "little")
    if elapsed_s is not None:
        flags |= _ELAPSED
        body += int(elapsed_s).to_bytes(2, "little")
    return flags.to_bytes(2, "little") + body + trailing


# ---------- capabilities ----------

FEATURE_BITS = {
    0: "average_speed", 1: "cadence", 2: "total_distance", 3: "inclination",
    4: "elevation_gain", 5: "pace", 6: "step_count", 7: "resistance_level",
    8: "stride_count", 9: "expended_energy", 10: "heart_rate", 11: "metabolic_equivalent",
    12: "elapsed_time", 13: "remaining_time", 14: "power_measurement",
    15: "force_on_belt", 16: "user_data_retention",
}
TARGET_BITS = {
    0: "speed", 1: "inclination", 2: "resistance", 3: "power", 4: "heart_rate",
    5: "expended_energy", 6: "step_number", 7: "stride_number", 8: "distance",
    9: "training_time",
}


def parse_feature(data: bytes) -> dict | None:
    """Fitness Machine Feature: what the machine measures and which targets it accepts."""
    if len(data) < 8:
        return None
    features = int.from_bytes(data[0:4], "little")
    targets = int.from_bytes(data[4:8], "little")
    return {
        "features": [name for bit, name in FEATURE_BITS.items() if features >> bit & 1],
        "targets": [name for bit, name in TARGET_BITS.items() if targets >> bit & 1],
        "raw": data.hex(),
    }


def parse_speed_range(data: bytes) -> dict | None:
    """Supported Speed Range in km/h, or None when the value is unusable."""
    if len(data) < 6:
        return None
    low, high, step = (int.from_bytes(data[i:i + 2], "little") / 100 for i in (0, 2, 4))
    if high <= low:
        return None
    return {"min": low, "max": high, "step": step or 0.1}


def parse_incline_range(data: bytes) -> dict | None:
    """Supported Inclination Range in percent, or None when the value is unusable."""
    if len(data) < 6:
        return None
    low = int.from_bytes(data[0:2], "little", signed=True) / 10
    high = int.from_bytes(data[2:4], "little", signed=True) / 10
    step = int.from_bytes(data[4:6], "little") / 10
    if high <= low:
        return None
    return {"min": low, "max": high, "step": step or 1.0}


# ---------- control point ----------

OP_REQUEST_CONTROL = 0x00
OP_RESET = 0x01
OP_SET_SPEED = 0x02
OP_SET_INCLINE = 0x03
OP_START = 0x07
OP_STOP_PAUSE = 0x08
OP_RESPONSE = 0x80

RESULTS = {
    0x01: "success", 0x02: "not supported", 0x03: "invalid parameter",
    0x04: "operation failed", 0x05: "control not permitted",
}


def cmd_request_control() -> bytes:
    return bytes([OP_REQUEST_CONTROL])


def cmd_start() -> bytes:
    return bytes([OP_START])


def cmd_stop() -> bytes:
    return bytes([OP_STOP_PAUSE, 0x01])


def cmd_pause() -> bytes:
    return bytes([OP_STOP_PAUSE, 0x02])


def cmd_set_speed(kmh: float) -> bytes:
    return bytes([OP_SET_SPEED]) + round(kmh * 100).to_bytes(2, "little")


def cmd_set_incline(percent: float) -> bytes:
    return bytes([OP_SET_INCLINE]) + round(percent * 10).to_bytes(2, "little", signed=True)


def parse_control_response(data: bytes) -> dict | None:
    """Control Point indication: which request it answers and how it went."""
    if len(data) < 3 or data[0] != OP_RESPONSE:
        return None
    return {"request": data[1], "code": data[2], "result": RESULTS.get(data[2], f"unknown 0x{data[2]:02x}"),
            "ok": data[2] == 0x01}


# ---------- machine status ----------

def parse_machine_status(data: bytes) -> dict:
    """Fitness Machine Status notification, reduced to the events treadctl cares about."""
    if not data:
        return {"event": "unknown", "raw": ""}
    op = data[0]
    event = "other"
    if op == 0x01:
        event = "reset"
    elif op == 0x02:
        param = data[1] if len(data) > 1 else 0
        event = "stopped" if param == 0x01 else "paused" if param == 0x02 else "stopped_or_paused"
    elif op == 0x03:
        event = "safety_stop"
    elif op == 0x04:
        event = "started"
    elif op == 0x05:
        event = "target_speed_changed"
        if len(data) >= 3:
            return {"event": event, "raw": data.hex(), "value": int.from_bytes(data[1:3], "little") / 100}
    elif op == 0x06:
        event = "target_incline_changed"
        if len(data) >= 3:
            return {"event": event, "raw": data.hex(), "value": int.from_bytes(data[1:3], "little", signed=True) / 10}
    elif op == 0xFF:
        event = "control_lost"
    return {"event": event, "raw": data.hex()}
