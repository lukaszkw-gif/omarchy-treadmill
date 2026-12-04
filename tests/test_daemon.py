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

    def __init__(self, name="URTM024", control=True, status=True, readable=None, refuse_first=0,
                 aborted_attempts=0, disconnect_fails=False):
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
        self.aborted_attempts = aborted_attempts
        self.disconnect_fails = disconnect_fails

    def notify(self, uuid, payload: bytes):
        self.callbacks[uuid](None, bytearray(payload))

    def drop(self):
        self.on_disconnect(None)


class FakeClient:
    def __init__(self, device, timeout=None, disconnected_callback=None):
        self.device = device
        device.on_disconnect = disconnected_callback
        self.services = self

    async def connect(self):
        for _ in range(self.device.aborted_attempts):     # BlueZ aborted attempts, reported as disconnects
            self.device.on_disconnect(self)

    async def disconnect(self):
        if self.device.disconnect_fails:
            raise EOFError                                # what dbus-fast raises when the link is already gone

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
        self._pace = (daemon.START_SETTLE_S, daemon.APPLY_RETRY_S)
        daemon.START_SETTLE_S, daemon.APPLY_RETRY_S = 0.05, 0.15      # same sequence, test speed
        self.cfg = config.Config(data_dir=self.tmp / "data")

    def tearDown(self):
        daemon.time, daemon.COMMAND_POLL_S, daemon.log = self._time, self._poll, self._log
        daemon.START_SETTLE_S, daemon.APPLY_RETRY_S = self._pace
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

    async def cruising(self, treadmill, speed, incline=0.0):
        """Long enough at one speed for it to count as the walker's setting."""
        for second in range(5):
            await self.moving(treadmill, speed, incline, elapsed=10 + second)

    async def until(self, condition, what, timeout=2.0):
        for _ in range(int(timeout / 0.01)):
            if condition():
                return
            await asyncio.sleep(0.01)
        self.fail(f"never happened: {what}")

    async def test_start_restores_last_speed_and_incline_when_enabled(self):
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        self.daemon.last_settings = {"speed": 3.5, "incline": 6.0}
        await self.command("start")
        await self.moving(treadmill, 1.0, elapsed=1)             # belt starts at its minimum
        await self.until(lambda: "025e01" in treadmill.writes, "speed sent")
        self.assertNotIn("033c00", treadmill.writes, "speed goes first")
        await self.moving(treadmill, 3.5, 0.0, elapsed=2)        # the machine took the speed
        await self.until(lambda: "033c00" in treadmill.writes, "incline sent")
        await self.moving(treadmill, 3.5, 2.0, elapsed=3)        # incline motor on its way
        await asyncio.sleep(0.2)
        await self.moving(treadmill, 3.5, 6.0, elapsed=4)
        await asyncio.sleep(0.4)
        self.assertEqual(treadmill.writes, ["00", "07", "025e01", "033c00"], "nothing repeated once it moved")
        await self.disconnect(treadmill)

    async def test_start_keeps_sending_until_the_machine_shows_the_speed(self):
        # The UREVO SpaceWalk 3S drops commands sent while the belt spins up.
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        self.daemon.last_settings = {"speed": 3.5, "incline": 0.0}
        await self.command("start")
        await self.moving(treadmill, 1.0, elapsed=1)
        await asyncio.sleep(0.6)                                 # still crawling at 1 km/h
        repeats = treadmill.writes.count("025e01")
        self.assertGreaterEqual(repeats, 3)
        await self.moving(treadmill, 3.5, elapsed=5)             # finally accepted
        await asyncio.sleep(0.4)
        self.assertLessEqual(treadmill.writes.count("025e01"), repeats + 1, "stops once the reading matches")
        await self.disconnect(treadmill)

    async def test_start_gives_up_after_a_bounded_number_of_tries(self):
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        self.daemon.last_settings = {"speed": 3.5, "incline": 0.0}
        await self.command("start")
        await self.moving(treadmill, 1.0, elapsed=1)
        await asyncio.sleep(2.0)
        self.assertEqual(treadmill.writes.count("025e01"), daemon.APPLY_ATTEMPTS)
        await self.disconnect(treadmill)

    async def test_restore_stops_when_the_belt_stops(self):
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        self.daemon.last_settings = {"speed": 3.5, "incline": 0.0}
        await self.command("start")
        await self.moving(treadmill, 1.0, elapsed=1)
        await asyncio.sleep(0.25)
        await self.moving(treadmill, 0.0, elapsed=1)             # stepped off, belt stopped
        sent = len(treadmill.writes)
        await asyncio.sleep(0.5)
        self.assertEqual(len(treadmill.writes), sent)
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

    async def test_values_chosen_while_standing_apply_once_even_without_restore(self):
        treadmill = FakeTreadmill()                              # restore_after_start is off
        await self.connect(treadmill)
        self.assertIsNone(self.status()["resume"])
        await self.command("speed 2.5")
        await self.command("incline 3")
        self.assertEqual(treadmill.writes, ["00"], "a standing belt is sent neither speed nor incline")
        self.assertEqual(self.status()["resume"], {"speed": 2.5, "incline": 3.0})
        await self.command("start")
        await self.moving(treadmill, 1.0, elapsed=1)
        await self.until(lambda: ftms.cmd_set_speed(2.5).hex() in treadmill.writes, "preset speed sent")
        await self.moving(treadmill, 2.5, 0.0, elapsed=2)
        await self.until(lambda: ftms.cmd_set_incline(3).hex() in treadmill.writes, "preset incline sent")
        await self.moving(treadmill, 2.5, 3.0, elapsed=3)
        await asyncio.sleep(0.3)
        # the choice was for that start only: with restore off, nothing is remembered after it
        self.assertIsNone(self.status()["resume"])
        await self.disconnect(treadmill)

    async def test_stepping_back_on_a_paused_belt_restores_speed_and_incline(self):
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        await self.cruising(treadmill, 3.0, 6.0)
        treadmill.notify(ftms.MACHINE_STATUS, bytes.fromhex("0202"))     # machine paused: nobody on the belt
        await self.moving(treadmill, 1.5, 6.0)                   # running down
        await self.moving(treadmill, 0.0, 0.0)
        self.assertEqual(self.daemon.last_settings, {"speed": 3.0, "incline": 6.0})
        sent = len(treadmill.writes)
        treadmill.notify(ftms.MACHINE_STATUS, bytes.fromhex("04"))       # walker stepped back on
        await self.moving(treadmill, 1.0, 0.0)
        await self.until(lambda: ftms.cmd_set_speed(3.0).hex() in treadmill.writes[sent:], "speed restored")
        self.assertEqual(self.status()["phase"]["name"], "setting")
        await self.moving(treadmill, 3.0, 0.0)
        await self.until(lambda: ftms.cmd_set_incline(6).hex() in treadmill.writes[sent:], "incline restored")
        await self.moving(treadmill, 3.0, 6.0)
        await asyncio.sleep(0.3)
        self.assertIsNone(self.status()["phase"])
        self.assertNotIn("07", treadmill.writes, "a resume never sends a start of its own")
        await self.disconnect(treadmill)

    async def test_resume_is_noticed_without_a_started_event(self):
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        await self.cruising(treadmill, 4.0)
        treadmill.notify(ftms.MACHINE_STATUS, bytes.fromhex("0202"))
        await self.moving(treadmill, 0.0)
        await self.moving(treadmill, 1.0)                        # belt moves again, no status event
        await self.until(lambda: ftms.cmd_set_speed(4.0).hex() in treadmill.writes, "speed restored")
        await self.moving(treadmill, 4.0)
        await self.disconnect(treadmill)

    async def test_a_stop_is_not_a_pause(self):
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        await self.cruising(treadmill, 4.0)
        treadmill.notify(ftms.MACHINE_STATUS, bytes.fromhex("0201"))     # stopped, not paused
        await self.moving(treadmill, 0.0)
        sent = len(treadmill.writes)
        treadmill.notify(ftms.MACHINE_STATUS, bytes.fromhex("04"))       # started on the machine itself
        await self.moving(treadmill, 1.0)
        await asyncio.sleep(0.5)
        self.assertEqual(len(treadmill.writes), sent, "only our own start, or a resume, pushes a speed")
        await self.disconnect(treadmill)

    async def test_start_shows_its_progress(self):
        self.cfg.restore_after_start = True
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        self.daemon.last_settings = {"speed": 3.5, "incline": 0.0}
        await self.command("start")
        self.assertEqual(self.status()["phase"]["name"], "starting")
        await self.moving(treadmill, 1.0, elapsed=1)
        await self.until(lambda: (self.status().get("phase") or {}).get("name") == "setting", "setting phase")
        self.assertEqual(self.status()["phase"]["speed"], 3.5)
        await self.moving(treadmill, 3.5, elapsed=2)
        await self.until(lambda: self.status().get("phase") is None, "phase cleared")
        await self.disconnect(treadmill)

    async def test_aborted_connection_attempts_do_not_end_the_session(self):
        treadmill = FakeTreadmill(aborted_attempts=3)
        await self.connect(treadmill)
        await asyncio.sleep(0.2)
        self.assertFalse(self.task.done(), "disconnects reported before the link is up must be ignored")
        await self.disconnect(treadmill)

    async def test_failing_disconnect_is_not_an_error(self):
        treadmill = FakeTreadmill(disconnect_fails=True)
        await self.connect(treadmill)
        for second in range(1, 61):
            self.clock.now += 1
            treadmill.notify(ftms.TREADMILL_DATA, ftms.encode_treadmill_data(speed=3.6, distance_m=second, elapsed_s=second))
        await self.disconnect(treadmill)                         # must not raise
        self.assertEqual(self.sessions()[0]["distance_m"], "60")

    async def test_slowing_down_does_not_overwrite_the_remembered_speed(self):
        treadmill = FakeTreadmill()
        await self.connect(treadmill)
        await self.cruising(treadmill, 4.0)
        await self.command("stop")
        await self.moving(treadmill, 2.5, elapsed=11)            # belt running down
        await self.moving(treadmill, 1.0, elapsed=12)
        await self.moving(treadmill, 0.0, elapsed=12)
        self.assertEqual(self.daemon.last_settings["speed"], 4.0)
        await self.disconnect(treadmill)

    def test_target_events_from_the_machine_carry_their_value(self):
        self.assertEqual(ftms.parse_machine_status(bytes.fromhex("055e01"))["value"], 3.5)
        self.assertEqual(ftms.parse_machine_status(bytes.fromhex("063c00"))["value"], 6.0)

class DiscoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_finds_ftms_in_service_uuids_service_data_or_by_profile_name(self):
        def advert(name, uuids=(), data=None, rssi=-60):
            return types.SimpleNamespace(local_name=name, service_uuids=list(uuids), service_data=data or {}, rssi=rssi)

        def device(address, name=None):
            return types.SimpleNamespace(address=address, name=name)

        seen = {
            "A": (device("AA:00:00:00:00:01"), advert("ListsService", uuids=[ftms.SERVICE], rssi=-50)),
            "B": (device("AA:00:00:00:00:02"), advert("ServiceDataOnly", data={ftms.SERVICE: b"\x01\x01\x00"}, rssi=-55)),
            "C": (device("AA:00:00:00:00:03"), advert("URTM024", rssi=-70)),
            "D": (device("AA:00:00:00:00:04"), advert("Headphones", uuids=["0000110b-0000-1000-8000-00805f9b34fb"])),
        }

        class Scanner:
            @staticmethod
            async def discover(timeout=10, return_adv=True):
                return seen

        previous = sys.modules.get("bleak")
        sys.modules["bleak"] = types.SimpleNamespace(BleakScanner=Scanner)
        try:
            found = await daemon.discover(1)
        finally:
            if previous is None:
                sys.modules.pop("bleak", None)
            else:
                sys.modules["bleak"] = previous
        self.assertEqual([item["name"] for item in found], ["ListsService", "ServiceDataOnly", "URTM024"])
        self.assertEqual([item["ftms"] for item in found], [True, True, False])
        self.assertEqual(found[2]["profile"], "urevo-urtm024")


if __name__ == "__main__":
    unittest.main()
