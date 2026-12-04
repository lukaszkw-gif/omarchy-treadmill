"""The background service: keeps the Bluetooth link, logs sessions, serves the bar."""
from __future__ import annotations

import asyncio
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
COMMAND_POLL_S = 0.3


def log(*parts) -> None:
    print(*parts, flush=True)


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
        self.last_settings = {"speed": 0.0, "incline": 0.0}   # while the belt was last moving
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
        tmp.write_text(json.dumps({"last_end": self.tracker.last_end, "caps": self.caps, "device": self.device}),
                       encoding="utf-8")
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
            "ui": {"language": self.cfg.language},
            "data_dir": str(self.cfg.data_dir),
        }
        path = config.status_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(status), encoding="utf-8")
        tmp.replace(path)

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
        async with BleakClient(device, timeout=20, disconnected_callback=lambda _: gone.set()) as client:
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
                    if speed > 0:
                        self.last_settings = {"speed": speed, "incline": sample.get("incline") or 0.0}
                    self.tracker.feed(time.time(), sample)
                    self.live = {"connected": True, "state": "connected", "moving": speed > 0, "speed": speed,
                                 "incline": sample.get("incline"), "heart_rate": sample.get("heart_rate")}
                    self.write_status()
                except Exception as exc:                       # never let one bad packet kill the link
                    log("bad data packet:", exc)

            def on_status(_, payload):
                event = ftms.parse_machine_status(bytes(payload))
                log(f"machine status: {event['event']} ({event['raw']})")
                self.tracker.machine_event(event["event"])
                if event["event"] == "control_lost":
                    self._control_granted = False

            def on_response(_, payload):
                response = ftms.parse_control_response(bytes(payload))
                if response:
                    self._responses[response["request"]] = response
                    if not response["ok"]:
                        log(f"treadmill answered '{response['result']}' to request 0x{response['request']:02x}")

            await client.start_notify(ftms.TREADMILL_DATA, on_data)
            if services.get_characteristic(ftms.MACHINE_STATUS) is not None:
                await client.start_notify(ftms.MACHINE_STATUS, on_status)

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

            if has_cp:
                await client.start_notify(ftms.CONTROL_POINT, on_response)
                if not await take_control():
                    log("treadmill did not grant remote control; logging only")
                self.caps["control"] = self._control_granted
                self._save_memory()

            self.live = {"connected": True, "state": "connected"}
            self.write_status()

            async def start_belt():
                if not await command(ftms.cmd_start()) or not self.cfg.restore_after_start:
                    return
                for _ in range(20):                            # wait for the belt to actually move
                    await asyncio.sleep(0.5)
                    if (latest.get("speed") or 0) > 0:
                        break
                await asyncio.sleep(1)
                remembered = dict(self.last_settings)
                if self.caps["speed"] and remembered["speed"] > self.caps["speed"]["min"]:
                    await command(ftms.cmd_set_speed(capsmod.clamp(remembered["speed"], self.caps["speed"])))
                if self.caps["incline"] and remembered["incline"] > self.caps["incline"]["min"]:
                    await command(ftms.cmd_set_incline(capsmod.clamp(remembered["incline"], self.caps["incline"])))

            async def handle(words: list[str]):
                verb = words[0]
                speed = latest.get("speed") or 0.0
                if not has_cp:
                    log("this treadmill has no control point; ignoring", verb)
                elif verb == "start":
                    asyncio.create_task(start_belt())
                elif verb == "stop":
                    await command(ftms.cmd_stop())
                elif verb == "pause":
                    await command(ftms.cmd_pause())
                elif verb == "toggle":
                    if speed > 0:
                        await command(ftms.cmd_stop())
                    else:
                        asyncio.create_task(start_belt())
                elif verb == "speed" and len(words) > 1 and self.caps["speed"]:
                    if words[1] in ("+", "-"):
                        if speed <= 0:
                            return
                        target = speed + (self.cfg.speed_step if words[1] == "+" else -self.cfg.speed_step)
                    else:
                        target = float(words[1].replace(",", "."))
                    await command(ftms.cmd_set_speed(capsmod.clamp(target, self.caps["speed"])))
                elif verb == "incline" and len(words) > 1 and self.caps["incline"]:
                    limits = self.caps["incline"]
                    if words[1] in ("+", "-"):
                        target = (latest.get("incline") or 0.0) + (limits["step"] if words[1] == "+" else -limits["step"])
                    else:
                        target = float(words[1].replace(",", "."))
                    await command(ftms.cmd_set_incline(capsmod.clamp(target, limits)))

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
        uuids = {uuid.lower() for uuid in (adv.service_uuids or [])}
        profile = next((p for p in known if p.matches(name)), None)
        if ftms.SERVICE in uuids or profile:
            found.append({"device": device, "address": device.address, "name": name or "",
                          "rssi": adv.rssi, "ftms": ftms.SERVICE in uuids,
                          "profile": profile.id if profile else "generic"})
    return sorted(found, key=lambda item: -(item["rssi"] or -999))


def run(cfg: config.Config) -> None:
    asyncio.run(Daemon(cfg).run())
