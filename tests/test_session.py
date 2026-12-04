import json
import unittest
from pathlib import Path

from treadctl import ftms, profiles
from treadctl.session import Tracker

FIXTURES = Path(__file__).parent / "fixtures"
T0 = 1_800_000_000.0


class Sink:
    def __init__(self):
        self.started, self.samples, self.ended = 0, 0, []

    def on_start(self, session):
        self.started += 1

    def on_sample(self, session, ts, sample):
        self.samples += 1

    def on_end(self, session, record, keep, reason):
        self.ended.append((record, keep, reason))


def walk(tracker, start, seconds, speed, first=None, **fixed):
    """Feed one sample per second; elapsed and distance count up like a real machine."""
    elapsed, distance = first or (0, 0.0)
    for second in range(seconds):
        if speed > 0:
            elapsed += 1
            distance += speed / 3.6
        tracker.feed(start + second, {"speed": speed, "elapsed_s": elapsed, "distance_m": int(distance), **fixed})
    return elapsed, distance


class RecordedWalks(unittest.TestCase):
    """Every recording in tests/fixtures must give the totals its treadmill displayed.

    Adding support for a treadmill means adding two files there: the packets
    (<name>.jsonl) and what the machine showed (<name>.expected.json).
    """

    def test_every_recording(self):
        recordings = sorted(FIXTURES.glob("*.jsonl"))
        self.assertTrue(recordings)
        for path in recordings:
            expected = json.loads(path.with_suffix("").with_suffix(".expected.json").read_text())
            with self.subTest(path.name):
                profile = profiles.pick(expected["bluetooth_name"], user_dir=FIXTURES / "no-user-profiles")
                self.assertEqual(profile.id, expected["profile"])
                sink = Sink()
                tracker = Tracker(sink)
                for line in path.read_text().splitlines():
                    packet = json.loads(line)
                    sample = ftms.parse_treadmill_data(bytes.fromhex(packet["raw"]))
                    sample.update(profile.decode_extras(sample.get("trailing", b"")))
                    tracker.feed(T0 + packet["t"], sample)
                tracker.close()
                kept = [record for record, keep, _ in sink.ended if keep]
                self.assertEqual(len(kept), len(expected["sessions"]))
                for record, want in zip(kept, expected["sessions"]):
                    for key, value in want.items():
                        self.assertEqual(record[key], value, key)
                    self.assertEqual(record["source"], "treadmill")


class Boundaries(unittest.TestCase):
    def setUp(self):
        self.sink = Sink()
        self.tracker = Tracker(self.sink, idle_end_s=300, min_distance_m=20)

    def test_nothing_happens_while_the_belt_stands(self):
        walk(self.tracker, T0, 600, 0.0)
        self.assertEqual((self.sink.started, self.sink.ended), (0, []))

    def test_counter_reset_ends_the_session(self):
        walk(self.tracker, T0, 120, 3.6)
        self.tracker.feed(T0 + 120, {"speed": 0.0, "elapsed_s": 0, "distance_m": 0})
        record, keep, reason = self.sink.ended[0]
        self.assertEqual((reason, keep, record["duration_s"], record["distance_m"]), ("reset", True, 120, 120))

    def test_stop_event_ends_it_once_the_belt_is_still(self):
        elapsed, distance = walk(self.tracker, T0, 100, 3.0)
        self.tracker.machine_event("stopped")
        self.tracker.feed(T0 + 100, {"speed": 1.2, "elapsed_s": elapsed, "distance_m": int(distance)})   # slowing down
        self.assertEqual(self.sink.ended, [])
        self.tracker.feed(T0 + 101, {"speed": 0.0, "elapsed_s": elapsed, "distance_m": int(distance)})
        self.assertEqual(self.sink.ended[0][2], "stopped")

    def test_pause_keeps_the_session_until_idle_timeout(self):
        elapsed, distance = walk(self.tracker, T0, 100, 3.0)
        self.tracker.machine_event("paused")
        walk(self.tracker, T0 + 100, 200, 0.0, first=(elapsed, distance))
        self.assertEqual(self.sink.ended, [])
        walk(self.tracker, T0 + 300, 120, 0.0, first=(elapsed, distance))
        self.assertEqual(self.sink.ended[0][2], "idle")
        # the session ends when walking stopped, not five minutes later
        self.assertEqual(self.sink.ended[0][0]["duration_s"], 100)

    def test_accidental_start_is_dropped(self):
        walk(self.tracker, T0, 10, 2.0)
        self.tracker.close()
        record, keep, reason = self.sink.ended[0]
        self.assertEqual((keep, reason), (False, "disconnect"))
        self.assertLess(record["distance_m"], 20)

    def test_resume_after_stop_request_cancels_it(self):
        elapsed, distance = walk(self.tracker, T0, 60, 3.0)
        self.tracker.machine_event("stopped")
        self.tracker.machine_event("started")
        elapsed, distance = walk(self.tracker, T0 + 60, 60, 3.0, first=(elapsed, distance))
        self.tracker.feed(T0 + 120, {"speed": 0.0, "elapsed_s": elapsed, "distance_m": int(distance)})
        self.assertEqual(self.sink.ended, [])


class MachinesThatDiffer(unittest.TestCase):
    def test_counters_kept_after_stop_are_not_counted_twice(self):
        # This treadmill keeps showing time and distance after a stop and
        # carries on from them at the next start.
        sink = Sink()
        tracker = Tracker(sink, idle_end_s=300)
        elapsed, distance = walk(tracker, T0, 600, 3.6)                     # 600 m
        walk(tracker, T0 + 600, 400, 0.0, first=(elapsed, distance))        # idle, counters stay
        self.assertEqual(len(sink.ended), 1)
        self.assertEqual(sink.started, 1, "standing with non-zero counters must not start a session")
        walk(tracker, T0 + 1000, 300, 3.6, first=(elapsed, distance))       # 300 m more
        tracker.close()
        first, second = sink.ended[0][0], sink.ended[1][0]
        self.assertEqual((first["distance_m"], first["duration_s"]), (600, 600))
        self.assertEqual((second["distance_m"], second["duration_s"]), (300, 300))

    def test_reconnect_mid_walk_counts_only_the_rest(self):
        sink = Sink()
        tracker = Tracker(sink)
        elapsed, distance = walk(tracker, T0, 300, 3.6)
        tracker.close()                                                     # Bluetooth dropped
        remembered = tracker.last_end
        sink2 = Sink()
        tracker2 = Tracker(sink2, last_end=remembered)                      # daemon restarted
        walk(tracker2, T0 + 320, 200, 3.6, first=(elapsed, distance))
        tracker2.close()
        self.assertEqual(sink.ended[0][0]["distance_m"], 300)
        self.assertEqual(sink2.ended[0][0]["distance_m"], 200)
        self.assertEqual(sink2.ended[0][0]["duration_s"], 200)

    def test_fresh_counters_after_power_cycle_are_counted_in_full(self):
        sink = Sink()
        tracker = Tracker(sink, last_end={"ts": T0 - 60, "elapsed_s": 3916, "distance_m": 3260, "kcal": 308, "steps": 5039})
        walk(tracker, T0, 120, 3.0, steps=0)
        tracker.close()
        self.assertEqual(sink.ended[0][0]["duration_s"], 120)

    def test_old_memory_is_ignored(self):
        sink = Sink()
        tracker = Tracker(sink, last_end={"ts": T0 - 86400, "elapsed_s": 50, "distance_m": 40})
        walk(tracker, T0, 120, 3.0, first=(60, 50.0))
        tracker.close()
        self.assertEqual(sink.ended[0][0]["duration_s"], 180)

    def test_machine_without_time_or_distance(self):
        sink = Sink()
        tracker = Tracker(sink)
        for second in range(361):
            tracker.feed(T0 + second, {"speed": 5.0})
        tracker.close()
        record = sink.ended[0][0]
        self.assertEqual(record["duration_s"], 360)
        self.assertEqual(record["distance_m"], 500)
        self.assertIsNone(record["kcal"])
        self.assertIsNone(record["steps"])
        self.assertIsNone(record["incline"])

    def test_gaps_in_the_stream_are_not_walking_time(self):
        sink = Sink()
        tracker = Tracker(sink)
        tracker.feed(T0, {"speed": 3.6})
        tracker.feed(T0 + 1, {"speed": 3.6})
        tracker.feed(T0 + 3600, {"speed": 3.6})       # an hour of silence counts as one second
        tracker.feed(T0 + 3601, {"speed": 3.6})
        tracker.close()
        self.assertEqual(sink.ended[0][0]["duration_s"], 3)


if __name__ == "__main__":
    unittest.main()
