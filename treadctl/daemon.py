"""The background service: keeps the Bluetooth link, logs sessions, serves the bar."""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import os
import shlex
import shutil
import signal
import subprocess
import time

from . import __version__, caps as capsmod, config, ftms, profiles
from .session import Tracker
from .store import Store

SCAN_TIMEOUT_S = 15
RETRY_S = 5
HEARTBEAT_S = 5
COMMAND_POLL_S = 0.1
START_SETTLE_S = 1.0         # after the belt moves, before the first speed command
RAMP_GRACE_S = 3.0           # a belt that just started is not yet at a speed worth remembering
APPLY_RETRY_S = 2.0          # between checks that the machine took speed and incline
APPLY_ATTEMPTS = 8
SPEED_SETTLE_S = 20          # how long a requested speed counts as "on its way"
INCLINE_SETTLE_S = 60        # incline motors are slow


def log(*parts) -> None:
    print(*parts, flush=True)


@contextlib.asynccontextmanager
async def link(client):
    """`async with client`, except that taking the link down cannot fail.

    When the treadmill has already dropped the connection, the disconnect call
    itself can raise (BlueZ reports no such connection). The link is gone
    either way, and the error must not look like a failed session.
    """
    await client.connect()
    try:
        yield client
    finally:
        try:
            await client.disconnect()
        except Exception as exc:
            log("link was already gone:", repr(exc))


class Daemon:
    def __init__(self, cfg: config.Config):
        self.cfg = cfg
        self.store = Store(cfg.sessions_csv, cfg.details_dir)
        self.state_dir = config.state_dir()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._memory_path = self.state_dir / "memory.json"
        memory = self._read_json(self._memory_path)
        self.tracker = Tracker(self, cfg.idle_end_s, cfg.min_distance_m, memory.get("last_end"))
        self.caps = memory.get("caps")              # last known, so the bar can draw controls while offline
        self.device = memory.get("device")
        # speed and incline while the belt was last moving; Start returns to them when enabled
        remembered = memory.get("last_settings") or {}
        self.last_settings = {"speed": float(remembered.get("speed") or 0.0),
                              "incline": float(remembered.get("incline") or 0.0)}
        # values we asked for that the belt has not reached yet: {"speed": (value, since), ...}
        self.targets: dict = {}
        self._speed_requests = 0
        self._stopping = False                      # belt is slowing down after a stop or pause
        self._paused = False                        # the machine paused the belt (walker stepped off)
        self._moving_since = 0.0
        self._explicit_preset = False               # the user chose values while the belt stood still
        self._apply_task = None                     # at most one loop pushes speed and incline
        self.phase = None                           # what a start is waiting for, for the panel
        self.live: dict = {"connected": False, "state": "starting"}
        self._detail = None
        self._responses: dict[int, dict] = {}
        self._control_granted = False

    # ---------- small helpers ----------

    @staticmethod
    def _read_json(path) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_memory(self) -> None:
        tmp = self._memory_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"last_end": self.tracker.last_end, "caps": self.caps, "device": self.device,
                                   "last_settings": self.last_settings}), encoding="utf-8")
        tmp.replace(self._memory_path)

    def write_status(self) -> None:
        today = dt.date.fromtimestamp(time.time())
        session = self.tracker.session.values if self.tracker.session else None
        current = dict(session) if session else None
        status = {
            "version": __version__,
            "updated": time.time(),
            "connected": False, "moving": False, "speed": 0.0, "incline": None, "heart_rate": None,
            **self.live,
            "session": session,
            "today": self.store.day_summary(today.isoformat(), current),
            "week": self.store.week(today, current),
            "recent": self.store.recent(),
            "device": self.device,
            "caps": self.caps,
            # what the sliders should show: a value on its way, and where Start will return to
            "targets": {key: (self.targets[key][0] if key in self.targets else None) for key in ("speed", "incline")},
            "resume": self._resume(),
            "phase": self.phase,
            "ui": {"language": self.cfg.language},
            "data_dir": str(self.cfg.data_dir),
        }
        path = config.status_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(status), encoding="utf-8")
        tmp.replace(path)

    def _wants_restore(self) -> bool:
        """Whether a start should go back to remembered values: by setting, or
        because the user picked them while the belt stood still."""
        return self.cfg.restore_after_start or self._explicit_preset

    def _resume(self) -> dict | None:
        """What the next start returns to, for the sliders of a standing belt."""
        if not self._wants_restore():
            return None
        if self.last_settings["speed"] <= 0 and self.last_settings["incline"] <= 0:
            return None
        return dict(self.last_settings)

    def _set_phase(self, phase: dict | None) -> None:
        if phase != self.phase:
            self.phase = phase
            self.write_status()

    def _settle_targets(self, speed: float, incline: float | None) -> None:
        """Forget a requested value once the belt has reached it, or clearly never will."""
        now = time.time()
        if "speed" in self.targets:
            value, since = self.targets["speed"]
            if abs(speed - value) < 0.05 or now - since > SPEED_SETTLE_S or (speed <= 0 and now - since > 8):
                del self.targets["speed"]
        if "incline" in self.targets:
            value, since = self.targets["incline"]
            if (incline is not None and abs(incline - value) < 0.25) or now - since > INCLINE_SETTLE_S:
                del self.targets["incline"]

    # ---------- tracker sink ----------

    def on_start(self, session) -> None:
        self._detail = self.store.detail_writer(session.start)
        log("session started")

    def on_sample(self, session, ts, sample) -> None:
        if self._detail:
            self._detail.write(ts, session.values, sample)

    def on_end(self, session, record, keep, reason) -> None:
        if self._detail:
            self._detail.close(keep)
            self._detail = None
        self.targets.clear()
        self._save_memory()
        if not keep:
            log(f"session dropped ({reason}): only {record['distance_m']} m")
            return
        self.store.append(record)
        log(f"session saved ({reason}): {record['distance_m']} m in {record['duration_s']} s")
        self._run_hook(record)

    def _run_hook(self, record) -> None:
        if not self.cfg.session_end_hook:
            return
        env = dict(os.environ)
        for key, value in record.items():
            env["TREADCTL_" + key.upper()] = "" if value is None else str(value)
        try:
            subprocess.Popen(shlex.split(self.cfg.session_end_hook), env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except (OSError, ValueError) as exc:
            log("session_end hook failed to start:", exc)

    # ---------- finding the treadmill ----------

    async def _find(self):
        from bleak import BleakScanner
        if self.cfg.address:
            if shutil.which("bluetoothctl"):
                # Free a stale connection left by a crash; a still-connected machine does not advertise.
                proc = await asyncio.create_subprocess_exec(
                    "bluetoothctl", "disconnect", self.cfg.address,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                await proc.wait()
                await asyncio.sleep(1)
            device = await BleakScanner.find_device_by_address(self.cfg.address, timeout=SCAN_TIMEOUT_S)
            return device, (device.name if device else None)
        found = await discover(SCAN_TIMEOUT_S)
        if len(found) == 1:
            log(f"using the only treadmill in range: {found[0]['name'] or found[0]['address']}")
            return found[0]["device"], found[0]["name"]
        if len(found) > 1:
            log("several treadmills in range; choose one with: treadctl setup")
            self.live = {"connected": False, "state": "setup-needed"}
        return None, None

    # ---------- one connection ----------

    async def _connected(self, device, name: str | None) -> None:
        from bleak import BleakClient
        gone = asyncio.Event()
        up = []

        def on_disconnect(_):
            # bleak reports every connection attempt BlueZ aborts before the one
            # that works; only a disconnect of an established link ends the session
            if up:
                gone.set()

        async with link(BleakClient(device, timeout=20, disconnected_callback=on_disconnect)) as client:
            up.append(True)
            self._paused = False
            self._apply_task = None
            profile = profiles.pick(name or self.cfg.device_name, self.cfg.profile)
            services = client.services

            async def read(uuid):
                if services.get_characteristic(uuid) is None:
                    return None
                try:
                    return bytes(await client.read_gatt_char(uuid))
                except Exception as exc:
                    log(f"could not read {uuid[4:8]}: {exc}")
                    return None

            feature_raw = await read(ftms.FEATURE)
            speed_raw = await read(ftms.SPEED_RANGE)
            incline_raw = await read(ftms.INCLINE_RANGE)
            has_cp = services.get_characteristic(ftms.CONTROL_POINT) is not None
            self.caps = capsmod.resolve(
                self.cfg, profile,
                ftms.parse_feature(feature_raw) if feature_raw else None,
                ftms.parse_speed_range(speed_raw) if speed_raw else None,
                ftms.parse_incline_range(incline_raw) if incline_raw else None,
                has_cp)
            self.device = {"name": name or self.cfg.device_name or "", "profile": profile.id,
                           "profile_name": profile.name}
            self._save_memory()
            log(f"connected to {self.device['name'] or 'treadmill'} using profile '{profile.id}'")
            for label, limits, unit in (("speed", self.caps["speed"], "km/h"), ("incline", self.caps["incline"], "%")):
                log(f"  {label}: " + (f"{limits['min']:g}-{limits['max']:g} {unit}, step {limits['step']:g}"
                                      if limits else "not adjustable"))

            latest: dict = {}

            def on_data(_, payload):
                try:
                    raw = bytes(payload)
                    sample = ftms.parse_treadmill_data(raw)
                    sample.update(profile.decode_extras(sample.get("trailing", b"")))
                    sample["raw"] = raw
                    latest.clear()
                    latest.update(sample)
                    speed = sample.get("speed") or 0.0
                    now = time.time()
                    if speed <= 0:
                        self._stopping = False
                        self._moving_since = 0.0
                    else:
                        self._moving_since = self._moving_since or now
                        if not self._stopping:
                            resume_if_paused()                 # for machines that send no "started" event
                        driving = self._apply_task is not None and not self._apply_task.done()
                        cruising = now - self._moving_since >= RAMP_GRACE_S
                        # A belt slowing down, spinning up, or being driven to a
                        # remembered speed is not showing a setting worth keeping.
                        if cruising and not driving and not self._stopping:
                            self.last_settings = {"speed": speed, "incline": sample.get("incline") or 0.0}
                    self._settle_targets(speed, sample.get("incline"))
                    self.tracker.feed(time.time(), sample)
                    self.live = {"connected": True, "state": "connected", "moving": speed > 0, "speed": speed,
                                 "incline": sample.get("incline"), "heart_rate": sample.get("heart_rate")}
                    self.write_status()
                except Exception as exc:                       # never let one bad packet kill the link
                    log("bad data packet:", exc)

            def resume_if_paused():
                # Stepping back on a paused belt resumes it at the machine's own
                # minimum. Put the walker's speed and incline back, as the vendor
                # app does.
                if not self._paused:
                    return
                self._paused = False
                if has_cp and self._wants_restore():
                    kick_apply(dict(self.last_settings))

            def on_status(_, payload):
                try:
                    handle_status(bytes(payload))
                except Exception as exc:
                    log("bad status packet:", exc)

            def handle_status(payload: bytes):
                event = ftms.parse_machine_status(payload)
                log(f"machine status: {event['event']} ({event['raw']})")
                self.tracker.machine_event(event["event"])
                if event["event"] == "control_lost":
                    self._control_granted = False
                elif event["event"] in ("stopped", "paused", "stopped_or_paused", "safety_stop", "reset"):
                    self.targets.clear()
                    self._stopping = True
                    self._paused = event["event"] == "paused"
                elif event["event"] == "started":
                    self._stopping = False
                    resume_if_paused()
                elif event["event"] == "target_speed_changed" and "value" in event:
                    self.targets["speed"] = (event["value"], time.time())      # changed on the machine itself
                elif event["event"] == "target_incline_changed" and "value" in event:
                    self.targets["incline"] = (event["value"], time.time())

            def on_response(_, payload):
                response = ftms.parse_control_response(bytes(payload))
                if response:
                    self._responses[response["request"]] = response
                    if not response["ok"]:
                        log(f"treadmill answered '{response['result']}' to request 0x{response['request']:02x}")

            async def send(packet: bytes) -> bool:
                self._responses.pop(packet[0], None)
                try:
                    await client.write_gatt_char(ftms.CONTROL_POINT, packet, response=True)
                except Exception as exc:
                    log(f"command {packet.hex()} was not delivered: {exc}")
                    return False
                for _ in range(20):                            # wait up to 2 s for the indication
                    if packet[0] in self._responses:
                        return self._responses[packet[0]]["ok"]
                    await asyncio.sleep(0.1)
                return True                                    # no answer; the write itself succeeded

            async def take_control() -> bool:
                self._control_granted = await send(ftms.cmd_request_control())
                return self._control_granted

            async def command(packet: bytes) -> bool:
                if not self._control_granted and not await take_control():
                    return False
                if await send(packet):
                    return True
                response = self._responses.get(packet[0])
                if response and response["code"] == 0x05 and await take_control():   # control not permitted
                    return await send(packet)
                return False

            async def set_speed(value: float) -> bool:
                value = capsmod.clamp(value, self.caps["speed"])
                self.targets["speed"] = (value, time.time())
                return await command(ftms.cmd_set_speed(value))

            async def set_incline(value: float) -> bool:
                value = capsmod.clamp(value, self.caps["incline"])
                self.targets["incline"] = (value, time.time())
                return await command(ftms.cmd_set_incline(value))

            def kick_apply(wanted: dict) -> None:
                if self._apply_task is not None and not self._apply_task.done():
                    return                                    # a start is already taking care of it
                self._apply_task = asyncio.create_task(apply_settings(wanted, self._speed_requests))

            async def start_belt():
                requests = self._speed_requests
                wanted = dict(self.last_settings) if self._wants_restore() else None
                self._explicit_preset = False
                self._set_phase({"name": "starting", "since": time.time()})
                try:
                    if not await command(ftms.cmd_start()):
                        return
                    for _ in range(150):                      # the machine counts down before the belt moves
                        await asyncio.sleep(0.1)
                        if (latest.get("speed") or 0) > 0:
                            break
                    else:
                        return
                finally:
                    if self.phase and self.phase.get("name") == "starting":
                        self._set_phase(None)
                if wanted:
                    await apply_settings(wanted, requests)

            async def apply_settings(wanted: dict, requests: int):
                """Bring the belt back to a remembered speed and incline.

                Some treadmills drop, without any reply, a speed or incline sent
                while the belt is still spinning up (seen on the UREVO SpaceWalk
                3S). So nothing is assumed: each value is sent again until the
                machine's own reading shows it. Speed goes first, incline after.
                """
                speed_limits, incline_limits = self.caps["speed"], self.caps["incline"]
                speed = capsmod.clamp(wanted["speed"], speed_limits) if speed_limits else None
                if speed is not None and speed <= speed_limits["min"]:
                    speed = None                              # the belt starts at its minimum anyway
                incline = capsmod.clamp(wanted["incline"], incline_limits) if incline_limits else None
                if incline is not None and incline <= incline_limits["min"]:
                    incline = None
                if speed is None and incline is None:
                    return
                seen_incline = None
                self._set_phase({"name": "setting", "since": time.time(), "speed": speed, "incline": incline})
                try:
                    await asyncio.sleep(START_SETTLE_S)
                    for _ in range(APPLY_ATTEMPTS):
                        if gone.is_set() or self._speed_requests != requests:
                            return                            # link lost, or the user chose a speed themselves
                        now_speed, now_incline = latest.get("speed") or 0.0, latest.get("incline")
                        if now_speed <= 0:
                            return                            # the belt stopped again
                        if speed is not None and abs(now_speed - speed) >= 0.05:
                            await set_speed(speed)
                        elif incline is not None and now_incline is not None and abs(now_incline - incline) >= 0.25:
                            if now_incline == seen_incline or seen_incline is None:
                                await set_incline(incline)    # not moving towards it: ask (again)
                            seen_incline = now_incline
                        else:
                            return                            # both in place
                        await asyncio.sleep(APPLY_RETRY_S)
                finally:
                    if self.phase and self.phase.get("name") == "setting":
                        self._set_phase(None)

            async def handle(words: list[str]):
                verb = words[0]
                speed = latest.get("speed") or 0.0
                if not has_cp:
                    log("this treadmill has no control point; ignoring", verb)
                elif verb == "start":
                    self._apply_task = asyncio.create_task(start_belt())
                elif verb == "stop":
                    self._stopping = speed > 0
                    await command(ftms.cmd_stop())
                elif verb == "pause":
                    self._stopping = speed > 0
                    await command(ftms.cmd_pause())
                elif verb == "toggle":
                    if speed > 0:
                        self._stopping = True
                        await command(ftms.cmd_stop())
                    else:
                        self._apply_task = asyncio.create_task(start_belt())
                elif verb == "speed" and len(words) > 1 and self.caps["speed"]:
                    limits = self.caps["speed"]
                    standing = speed <= 0
                    if standing:
                        base = self.last_settings["speed"] or limits["min"]
                    else:
                        # a step is taken from a value still on its way, else from the current one
                        base = self.targets["speed"][0] if "speed" in self.targets else speed
                    if words[1] in ("+", "-"):
                        target = base + (self.cfg.speed_step if words[1] == "+" else -self.cfg.speed_step)
                    else:
                        target = float(words[1].replace(",", "."))
                    self._speed_requests += 1
                    if standing:
                        preset("speed", capsmod.clamp(target, limits))
                    else:
                        await set_speed(target)
                elif verb == "incline" and len(words) > 1 and self.caps["incline"]:
                    limits = self.caps["incline"]
                    standing = speed <= 0
                    if standing:
                        base = self.last_settings["incline"]
                    else:
                        base = self.targets["incline"][0] if "incline" in self.targets else (latest.get("incline") or 0.0)
                    if words[1] in ("+", "-"):
                        target = base + (limits["step"] if words[1] == "+" else -limits["step"])
                    else:
                        target = float(words[1].replace(",", "."))
                    if standing:
                        preset("incline", capsmod.clamp(target, limits))
                    else:
                        await set_incline(target)

            def preset(key: str, value: float) -> None:
                """A belt that stands still takes neither speed nor incline (and a
                speed sent to it must never be what sets it moving). The value is
                kept and applied after the next start."""
                self.last_settings[key] = value
                self._explicit_preset = True
                self._save_memory()
                self.write_status()

            # Subscribe only now: the callbacks use the helpers defined above.
            await client.start_notify(ftms.TREADMILL_DATA, on_data)
            if services.get_characteristic(ftms.MACHINE_STATUS) is not None:
                await client.start_notify(ftms.MACHINE_STATUS, on_status)
            if has_cp:
                await client.start_notify(ftms.CONTROL_POINT, on_response)
                if not await take_control():
                    log("treadmill did not grant remote control; logging only")
                self.caps["control"] = self._control_granted
                self._save_memory()

            self.live = {"connected": True, "state": "connected"}
            self.write_status()

            commands = config.commands_path()
            commands.write_text("")                           # never replay clicks made while offline
            try:
                while not gone.is_set():
                    await asyncio.sleep(COMMAND_POLL_S)
                    text = commands.read_text().strip()
                    if not text:
                        continue
                    commands.write_text("")
                    for line in text.splitlines():
                        words = line.split()
                        if not words:
                            continue
                        log("command:", " ".join(words[:2]))
                        try:
                            await handle(words)
                        except ValueError:
                            log("ignored malformed command:", line)
            finally:
                self.tracker.close()                          # save the walk if the link drops or we shut down

    # ---------- main loop ----------

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            if not self.live.get("connected"):
                self.write_status()

    async def _loop(self) -> None:
        config.commands_path().touch()
        while True:
            self.live = {"connected": False, "state": "searching"}
            self.write_status()
            try:
                device, name = await self._find()
                if device is None:
                    await asyncio.sleep(RETRY_S)
                    continue
                await self._connected(device, name)
                log("disconnected")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log("connection problem:", exc)
                await asyncio.sleep(RETRY_S)

    async def run(self) -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(signum, stop.set)
        tasks = [asyncio.create_task(self._loop()), asyncio.create_task(self._heartbeat())]
        await stop.wait()
        log("shutting down")
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tracker.close()
        self.live = {"connected": False, "state": "stopped"}
        self.write_status()


async def discover(timeout: float = 10.0) -> list[dict]:
    """Treadmills in range: anything advertising FTMS, or whose name matches a profile."""
    from bleak import BleakScanner
    known, _ = profiles.load_all()
    found = []
    for device, adv in (await BleakScanner.discover(timeout=timeout, return_adv=True)).values():
        name = adv.local_name or device.name
        # FTMS requires the service in the advertisement's service data; some
        # machines list it among their service UUIDs as well, some only there.
        uuids = {uuid.lower() for uuid in (adv.service_uuids or [])}
        uuids |= {uuid.lower() for uuid in (adv.service_data or {})}
        profile = next((p for p in known if p.matches(name)), None)
        if ftms.SERVICE in uuids or profile:
            found.append({"device": device, "address": device.address, "name": name or "",
                          "rssi": adv.rssi, "ftms": ftms.SERVICE in uuids,
                          "profile": profile.id if profile else "generic"})
    return sorted(found, key=lambda item: -(item["rssi"] or -999))


def run(cfg: config.Config) -> None:
    asyncio.run(Daemon(cfg).run())
