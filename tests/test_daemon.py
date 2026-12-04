"""The daemon end to end, against a simulated treadmill instead of Bluetooth."""
import asyncio
import csv
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

from treadctl import config, daemon, ftms

FIXTURES = Path(__file__).parent / "fixtures"


# What a real UREVO URTM024 answers when asked what it can do.
URTM024_REPORTS = {
    ftms.FEATURE: bytes.fromhex("5c16000003000000"),
    ftms.SPEED_RANGE: bytes.fromhex("640058020a00"),
    ftms.INCLINE_RANGE: bytes.fromhex("00005a000a00"),
}


class FakeTreadmill:
    """What the daemon sees through bleak: characteristics, notifications, writes."""

    def __init__(self, name="URTM024", control=True, status=True, readable=None, refuse_first=0):
        self.name, self.address = name, "00:11:22:33:44:55"
        self.readable = URTM024_REPORTS if readable is None else readable
        self.present = {ftms.TREADMILL_DATA, *self.readable}
        if control:
            self.present.add(ftms.CONTROL_POINT)
        if status:
            self.present.add(ftms.MACHINE_STATUS)
        self.writes: list[str] = []
        self.callbacks = {}
        self.refuse = refuse_first              # answer "control not permitted" this many times
        self.on_disconnect = None

    def notify(self, uuid, payload: bytes):
        self.callbacks[uuid](None, bytearray(payload))

    def drop(self):
        self.on_disconnect(None)


class FakeClient:
    def __init__(self, device, timeout=None, disconnected_callback=None):
        self.device = device
        device.on_disconnect = disconnected_callback
        self.services = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get_characteristic(self, uuid):
        return object() if uuid in self.device.present else None

    async def read_gatt_char(self, uuid):
        return self.device.readable[uuid]

    async def start_notify(self, uuid, callback):
        self.device.callbacks[uuid] = callback

    async def write_gatt_char(self, uuid, data, response=True):
        data = bytes(data)
        self.device.writes.append(data.hex())
        code = 0x01
        if data[0] != ftms.OP_REQUEST_CONTROL and self.device.refuse > 0:
            self.device.refuse -= 1
            code = 0x05
        self.device.notify(ftms.CONTROL_POINT, bytes([ftms.OP_RESPONSE, data[0], code]))


class Clock:
    now = 1_800_000_000.0

    def time(self):
        return self.now


class DaemonTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._env = {key: os.environ.get(key) for key in ("XDG_STATE_HOME", "XDG_CONFIG_HOME")}
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "state")
        os.environ["XDG_CONFIG_HOME"] = str(self.tmp / "config")
        self._bleak = sys.modules.get("bleak")
        sys.modules["bleak"] = types.SimpleNamespace(BleakClient=FakeClient)
        self.clock = Clock()
        self._time, daemon.time = daemon.time, self.clock
        self._poll, daemon.COMMAND_POLL_S = daemon.COMMAND_POLL_S, 0.01
        self._log, daemon.log = daemon.log, lambda *parts: None
        self.cfg = config.Config(data_dir=self.tmp / "data")

    def tearDown(self):
        daemon.time, daemon.COMMAND_POLL_S, daemon.log = self._time, self._poll, self._log
        if self._bleak is None:
            sys.modules.pop("bleak", None)
        else:
            sys.modules["bleak"] = self._bleak
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    async def connect(self, treadmill):
        self.daemon = daemon.Daemon(self.cfg)
        config.commands_path().touch()
        self.task = asyncio.create_task(self.daemon._connected(treadmill, treadmill.name))
        for _ in range(200):
            if self.status().get("connected"):
                return
            await asyncio.sleep(0.01)
        self.fail("daemon never reported a connection")

    def status(self) -> dict:
        try:
            return json.loads(config.status_path().read_text())
        except (OSError, ValueError):
            return {}

    async def command(self, text):
        with open(config.commands_path(), "a") as fh:
            fh.write(text + "\n")
        await asyncio.sleep(0.08)

    async def disconnect(self, treadmill):
        treadmill.drop()
        await asyncio.wait_for(self.task, 2)

    def sessions(self):
        path = self.cfg.sessions_csv
        if not path.exists():
            return []
        with open(path, newline="") as fh:
            return list(csv.DictReader(fh))

    async def test_a_whole_walk_on_the_urevo(self):
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        status = self.status()
        self.assertEqual(status["device"]["profile"], "urevo-urtm024")
        self.assertEqual(status["caps"]["speed"], {"min": 1.0, "max": 6.0, "step": 0.1})
        self.assertEqual(status["caps"]["incline"]["max"], 9.0)
        self.assertTrue(status["caps"]["control"] and status["caps"]["steps"])
        self.assertEqual(treadmill.writes, ["00"])                       # asked for control once

        await self.command("start")
        self.assertEqual(treadmill.writes[-1], "07")

        packets = [json.loads(line) for line in (FIXTURES / "urevo-urtm024-walk.jsonl").read_text().splitlines()]
        start = self.clock.now
        for packet in packets[:400]:
            self.clock.now = start + packet["t"]
            treadmill.notify(ftms.TREADMILL_DATA, bytes.fromhex(packet["raw"]))
        live = self.status()
        self.assertTrue(live["moving"])
        self.assertEqual(live["session"]["elapsed_s"], live["today"]["elapsed_s"])   # today includes the live walk
        self.assertEqual(live["today"]["sessions"], 1)
        self.assertEqual(live["week"][-1]["distance_m"], live["session"]["distance_m"])

        await self.command("speed 9")                                    # above the limit: clamped to 6.0
        self.assertEqual(treadmill.writes[-1], ftms.cmd_set_speed(6.0).hex())
        await self.command("incline 3,5")                                # snapped to the 1% grid
        self.assertEqual(treadmill.writes[-1], ftms.cmd_set_incline(4).hex())
        await self.command("nonsense")
        await self.command("speed abc")                                  # ignored, daemon keeps running
        self.assertFalse(self.task.done())

        for packet in packets[400:]:
            self.clock.now = start + packet["t"]
            treadmill.notify(ftms.TREADMILL_DATA, bytes.fromhex(packet["raw"]))
        treadmill.notify(ftms.MACHINE_STATUS, bytes.fromhex("0201"))     # stopped by user
        self.clock.now += 1
        treadmill.notify(ftms.TREADMILL_DATA, bytes.fromhex(packets[-1]["raw"]))

        rows = self.sessions()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["distance_m"], rows[0]["duration_s"], rows[0]["steps"], rows[0]["kcal"]),
                         ("760", "692", "1049", "71"))
        self.assertEqual((rows[0]["incline"], rows[0]["source"]), ("6.0", "treadmill"))
        after = self.status()
        self.assertIsNone(after["session"])
        self.assertEqual((after["today"]["distance_m"], after["today"]["steps"]), (760, 1049))
        self.assertEqual(after["recent"][0]["distance_m"], 760)

        details = list((self.cfg.details_dir).glob("*.csv"))
        self.assertEqual(len(details), 1)
        with open(details[0], newline="") as fh:
            detail_rows = list(csv.DictReader(fh))
        self.assertEqual(detail_rows[-1]["steps"], "1049")
        self.assertEqual(detail_rows[0]["raw"], packets[0]["raw"])       # raw packet kept for re-decoding

        sent = len(treadmill.writes)
        await self.command("speed +")                                    # belt is still: nothing sent
        self.assertEqual(len(treadmill.writes), sent)
        await self.disconnect(treadmill)

    async def test_walk_is_saved_when_the_link_drops(self):
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        start = self.clock.now
        for second in range(1, 301):
            self.clock.now = start + second
            treadmill.notify(ftms.TREADMILL_DATA, ftms.encode_treadmill_data(
                speed=3.6, distance_m=second, elapsed_s=second, trailing=(second * 2).to_bytes(3, "little")))
        await self.disconnect(treadmill)
        rows = self.sessions()
        self.assertEqual((rows[0]["distance_m"], rows[0]["steps"]), ("300", "600"))
        memory = json.loads((config.state_dir() / "memory.json").read_text())
        self.assertEqual(memory["last_end"]["distance_m"], 300)          # remembered for a reconnect

    async def test_unknown_treadmill_uses_what_it_reports(self):
        feature = (0b1100).to_bytes(4, "little") + (0b01).to_bytes(4, "little")      # speed target only
        treadmill = FakeTreadmill(name="WalkPad-9", readable={
            ftms.FEATURE: feature, ftms.SPEED_RANGE: bytes.fromhex("3200" "4006" "0a00")})   # 0.5-16.0
        await self.connect(treadmill)
        status = self.status()
        self.assertEqual(status["device"]["profile"], "generic")
        self.assertEqual(status["caps"]["speed"], {"min": 0.5, "max": 16.0, "step": 0.1})
        self.assertIsNone(status["caps"]["incline"])
        self.assertFalse(status["caps"]["steps"])
        await self.command("incline 5")                                  # no incline: nothing is sent
        self.assertEqual(treadmill.writes, ["00"])
        # trailing bytes from an unknown vendor are not mistaken for steps
        self.clock.now += 1
        treadmill.notify(ftms.TREADMILL_DATA, ftms.encode_treadmill_data(speed=4.0, trailing=b"\x99\x99\x99"))
        self.assertIsNone(self.status()["session"]["steps"])
        await self.disconnect(treadmill)

    async def test_read_only_treadmill(self):
        treadmill = FakeTreadmill(name="LegacyMill", control=False, status=False, readable={})
        await self.connect(treadmill)
        self.assertFalse(self.status()["caps"]["control"])
        await self.command("start")
        await self.command("speed 3")
        self.assertEqual(treadmill.writes, [])
        await self.disconnect(treadmill)

    async def test_control_taken_back_after_refusal(self):
        treadmill = FakeTreadmill(refuse_first=1)
        await self.connect(treadmill)
        await self.command("stop")
        # refused once, asked for control again, then repeated the command
        self.assertEqual(treadmill.writes, ["00", "0801", "00", "0801"])
        await self.disconnect(treadmill)

    async def moving(self, treadmill, speed, incline=0.0, elapsed=10):
        self.clock.now += 1
        treadmill.notify(ftms.TREADMILL_DATA, ftms.encode_treadmill_data(
            speed=speed, distance_m=elapsed, incline=incline, elapsed_s=elapsed))

    async def test_start_restores_last_speed_and_incline_when_enabled(self):
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        self.daemon.last_settings = {"speed": 3.5, "incline": 6.0}
        self.assertEqual(self.status()["resume"], None)          # status not rewritten yet
        await self.command("start")
        await self.moving(treadmill, 1.0, elapsed=1)             # belt starts at its minimum
        await asyncio.sleep(0.6)
        self.assertEqual(treadmill.writes, ["00", "07", "025e01", "033c00"])
        await self.moving(treadmill, 3.5, 6.0, elapsed=2)        # the machine took the speed
        await asyncio.sleep(2.8)
        self.assertEqual(treadmill.writes, ["00", "07", "025e01", "033c00"], "no repeat once the speed arrived")
        await self.disconnect(treadmill)

    async def test_start_repeats_the_speed_if_the_machine_ignored_it(self):
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        self.daemon.last_settings = {"speed": 3.5, "incline": 0.0}
        await self.command("start")
        await self.moving(treadmill, 1.0, elapsed=1)
        await asyncio.sleep(3.3)                                 # still crawling at 1 km/h
        self.assertEqual(treadmill.writes, ["00", "07", "025e01", "025e01"])
        await self.disconnect(treadmill)

    async def test_start_does_not_override_a_speed_the_user_just_chose(self):
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        self.daemon.last_settings = {"speed": 5.0, "incline": 0.0}
        await self.command("start")
        await self.moving(treadmill, 1.0, elapsed=1)
        await self.command("speed 2")                            # typed during the ramp-up
        await asyncio.sleep(0.5)
        self.assertNotIn(ftms.cmd_set_speed(5.0).hex(), treadmill.writes)
        self.assertEqual(treadmill.writes[-1], ftms.cmd_set_speed(2.0).hex())
        await self.disconnect(treadmill)

    async def test_requested_speed_is_reported_until_the_belt_reaches_it(self):
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        await self.moving(treadmill, 3.0)
        await self.command("speed 4.2")
        await self.moving(treadmill, 3.2)                        # belt on its way
        self.assertEqual(self.status()["targets"], {"speed": 4.2, "incline": None})
        await self.command("speed +")                            # a step is taken from the target, not the lagging belt
        self.assertEqual(treadmill.writes[-1], ftms.cmd_set_speed(4.7).hex())
        await self.moving(treadmill, 4.7)
        self.assertEqual(self.status()["targets"]["speed"], None)
        await self.command("incline 5")
        await self.moving(treadmill, 4.7, incline=2.0)
        self.assertEqual(self.status()["targets"]["incline"], 5.0)
        await self.moving(treadmill, 4.7, incline=5.0)
        self.assertEqual(self.status()["targets"]["incline"], None)
        await self.disconnect(treadmill)

    async def test_target_is_dropped_when_the_belt_stops(self):
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        await self.moving(treadmill, 3.0)
        await self.command("speed 5")
        treadmill.notify(ftms.MACHINE_STATUS, bytes.fromhex("0201"))
        await self.moving(treadmill, 0.0)
        self.assertEqual(self.status()["targets"]["speed"], None)
        await self.disconnect(treadmill)

    async def test_speed_set_while_standing_presets_the_next_start(self):
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        await self.command("speed 3.4")
        self.assertEqual(treadmill.writes, ["00"], "nothing is sent to a belt that stands still")
        self.assertEqual(self.status()["resume"]["speed"], 3.4)
        await self.command("speed +")
        self.assertEqual(self.status()["resume"]["speed"], 3.9)
        await self.command("speed 99")
        self.assertEqual(self.status()["resume"]["speed"], 6.0)
        memory = json.loads((config.state_dir() / "memory.json").read_text())
        self.assertEqual(memory["last_settings"]["speed"], 6.0)      # survives a daemon restart
        await self.disconnect(treadmill)

    async def test_without_restore_a_standing_belt_ignores_steps(self):
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        await self.command("speed +")
        self.assertEqual(treadmill.writes, ["00"])
        self.assertIsNone(self.status()["resume"])
        await self.disconnect(treadmill)

    async def test_slowing_down_does_not_overwrite_the_remembered_speed(self):
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        await self.moving(treadmill, 4.0, elapsed=10)
        await self.command("stop")
        await self.moving(treadmill, 2.5, elapsed=11)            # belt running down
        await self.moving(treadmill, 1.0, elapsed=12)
        await self.moving(treadmill, 0.0, elapsed=12)
        self.assertEqual(self.daemon.last_settings["speed"], 4.0)
        await self.disconnect(treadmill)

    def test_target_events_from_the_machine_carry_their_value(self):
        self.assertEqual(ftms.parse_machine_status(bytes.fromhex("055e01"))["value"], 3.5)
        self.assertEqual(ftms.parse_machine_status(bytes.fromhex("063c00"))["value"], 6.0)

if __name__ == "__main__":
    unittest.main()
