import csv
import datetime as dt
import tempfile
import unittest
from pathlib import Path

from treadctl import caps, config, profiles
from treadctl.store import SESSION_FIELDS, Store


def record(start, distance, duration, steps=None, kcal=None):
    return {"start": start, "end": start, "duration_s": duration, "distance_m": distance, "kcal": kcal,
            "steps": steps, "avg_kmh": 3.0, "max_kmh": 3.5, "incline": 6.0, "source": "treadmill"}


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.store = Store(self.dir / "sessions.csv", self.dir / "details")

    def test_day_totals(self):
        self.store.append(record("2026-12-03T14:00:19", 3260, 3916, 5039, 308))
        self.store.append(record("2026-12-03T15:07:01", 760, 692, 1049, 71))
        self.store.append(record("2026-12-04T09:00:00", 100, 90))
        self.assertEqual(self.store.day_summary("2026-12-03"),
                         {"elapsed_s": 4608, "distance_m": 4020, "kcal": 379, "steps": 6088, "sessions": 2})
        live = self.store.day_summary("2026-12-03", {"elapsed_s": 10, "distance_m": 8, "kcal": None, "steps": 12})
        self.assertEqual((live["sessions"], live["distance_m"], live["steps"]), (3, 4028, 6100))
        self.assertEqual(self.store.day_summary("2026-12-05")["sessions"], 0)

    def test_week_and_recent(self):
        self.store.append(record("2026-11-20T08:00:00", 999, 600))         # older than a week
        self.store.append(record("2026-12-01T08:00:00", 1000, 600))
        self.store.append(record("2026-12-04T08:00:00", 2000, 1200, 2500))
        week = self.store.week(dt.date(2026, 12, 4), {"elapsed_s": 5, "distance_m": 10, "kcal": 0, "steps": 3})
        self.assertEqual([d["day"] for d in week][0], "2026-11-28")
        self.assertEqual(week[-1], {"day": "2026-12-04", "distance_m": 2010, "kcal": 0, "steps": 2503, "elapsed_s": 1205})
        self.assertEqual(sum(d["distance_m"] for d in week), 3010)
        self.assertEqual([r["start"] for r in self.store.recent(2)], ["2026-12-04T08:00:00", "2026-12-01T08:00:00"])

    def test_manual_entry(self):
        self.store.add_manual(dt.date(2026, 12, 3), 2500, 3000, steps=3773, kcal=236)
        summary = self.store.day_summary("2026-12-03")
        self.assertEqual((summary["distance_m"], summary["elapsed_s"], summary["steps"]), (2500, 3000, 3773))
        self.assertEqual(self.store.recent()[0]["source"], "manual")

    def test_missing_values_stay_empty_not_zero(self):
        self.store.append(record("2026-12-04T09:00:00", 100, 90))
        with open(self.dir / "sessions.csv", newline="") as fh:
            row = next(csv.DictReader(fh))
        self.assertEqual((row["steps"], row["kcal"]), ("", ""))

    def test_file_from_an_older_version_is_upgraded(self):
        path = self.dir / "sessions.csv"
        path.write_text("start,end,duration_s,distance_m,source\n2026-12-01T08:00:00,2026-12-01T08:10:00,600,500,treadmill\n")
        self.store.append(record("2026-12-04T09:00:00", 100, 90))
        with open(path, newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(list(rows[0].keys()), SESSION_FIELDS)
        self.assertEqual([r["distance_m"] for r in rows], ["500", "100"])

    def test_detail_file_is_removed_for_dropped_sessions(self):
        writer = self.store.detail_writer(dt.datetime(2026, 12, 4, 9, 0, 0))
        values = {"elapsed_s": 1, "distance_m": 0, "kcal": None, "steps": None}
        writer.write(1_800_000_000.0, values, {"speed": 1.0, "raw": b"\x84\x04"})
        self.assertTrue(writer.path.exists())
        self.assertIn("8404", writer.path.read_text())
        writer.close(keep=False)
        self.assertFalse(writer.path.exists())


class CapsTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config.Config()
        self.urevo = profiles.load_file(profiles.BUILTIN_DIR / "urevo-urtm024.toml")

    def profile_with_limits(self):
        path = Path(tempfile.mkdtemp()) / "odd-pad.toml"
        path.write_text('name = "Odd Pad"\n[match]\nnames = ["ODD*"]\n'
                        '[limits.speed]\nmin = 1.0\nmax = 6.0\n[limits.incline]\nmin = 0\nmax = 9\n')
        return profiles.load_file(path)

    def test_profile_limits_beat_what_the_machine_reports(self):
        wrong = {"min": 0.0, "max": 25.0, "step": 0.1}
        got = caps.resolve(self.cfg, self.profile_with_limits(), None, wrong, None, True)
        self.assertEqual(got["speed"], {"min": 1.0, "max": 6.0, "step": 0.1})
        self.assertEqual(got["incline"], {"min": 0.0, "max": 9.0, "step": 1.0})

    def test_urevo_takes_ranges_from_the_machine_and_steps_from_the_profile(self):
        got = caps.resolve(self.cfg, self.urevo, {"features": [], "targets": ["speed", "inclination"]},
                           {"min": 1.0, "max": 6.0, "step": 0.1}, {"min": 0.0, "max": 9.0, "step": 1.0}, True)
        self.assertEqual((got["speed"]["max"], got["incline"]["max"]), (6.0, 9.0))
        self.assertTrue(got["steps"] and got["control"])

    def test_machine_ranges_for_unknown_model(self):
        got = caps.resolve(self.cfg, profiles.GENERIC, {"features": [], "targets": ["speed", "inclination"]},
                           {"min": 0.8, "max": 16.0, "step": 0.1}, {"min": 0.0, "max": 12.0, "step": 0.5}, True)
        self.assertEqual((got["speed"]["max"], got["incline"]["max"], got["steps"]), (16.0, 12.0, False))

    def test_no_incline_when_the_machine_has_none(self):
        got = caps.resolve(self.cfg, profiles.GENERIC, {"features": [], "targets": ["speed"]}, None, None, True)
        self.assertIsNone(got["incline"])
        self.assertEqual(got["speed"], caps.DEFAULT_SPEED)

    def test_silent_machine_gets_speed_but_not_incline(self):
        got = caps.resolve(self.cfg, profiles.GENERIC, None, None, None, True)
        self.assertEqual((got["speed"], got["incline"]), (caps.DEFAULT_SPEED, None))

    def test_read_only_machine(self):
        got = caps.resolve(self.cfg, profiles.GENERIC, None, None, None, False)
        self.assertEqual((got["control"], got["speed"], got["incline"]), (False, None, None))

    def test_config_beats_profile(self):
        self.cfg.speed_limits = {"min": 1.0, "max": 4.0}
        got = caps.resolve(self.cfg, self.profile_with_limits(), None, None, None, True)
        self.assertEqual(got["speed"], {"min": 1.0, "max": 4.0, "step": 0.1})

    def test_clamp(self):
        limits = {"min": 1.0, "max": 6.0, "step": 0.1}
        self.assertEqual(caps.clamp(3.54, limits), 3.5)
        self.assertEqual(caps.clamp(9, limits), 6.0)
        self.assertEqual(caps.clamp(0.2, limits), 1.0)
        self.assertEqual(caps.clamp(4.4, {"min": 0, "max": 9, "step": 1}), 4)


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "config.toml"

    def test_defaults_without_a_file(self):
        cfg = config.load(self.path)
        self.assertEqual((cfg.address, cfg.profile, cfg.idle_end_s, cfg.restore_after_start), ("", "auto", 300, False))

    def test_example_is_valid_and_matches_defaults(self):
        self.path.write_text(config.EXAMPLE)
        cfg = config.load(self.path)
        self.assertEqual((cfg.min_distance_m, cfg.speed_step, cfg.session_end_hook), (20, 0.5, ""))

    def test_setup_keeps_the_rest_of_the_file(self):
        self.path.write_text('# mine\n[device]\naddress = ""\nprofile = "auto"\n\n[data]\ndir = "~/walks"\n')
        config.save_device("aa:bb:cc:dd:ee:ff", "MyPad", self.path)
        text = self.path.read_text()
        self.assertIn("# mine", text)
        cfg = config.load(self.path)
        self.assertEqual((cfg.address, cfg.device_name, cfg.profile), ("AA:BB:CC:DD:EE:FF", "MyPad", "auto"))
        self.assertEqual(cfg.data_dir, Path("~/walks").expanduser())

    def test_setup_creates_the_file(self):
        config.save_device("AA:BB:CC:DD:EE:FF", "MyPad", self.path)
        self.assertEqual(config.load(self.path).address, "AA:BB:CC:DD:EE:FF")

    def test_language_pin_accepts_only_language_codes(self):
        self.path.write_text('[ui]\nlanguage = "pl"\n')
        self.assertEqual(config.load(self.path).language, "pl")
        self.path.write_text('[ui]\nlanguage = "../../etc/passwd"\n')
        self.assertEqual(config.load(self.path).language, "")

    def test_broken_file_is_an_error_not_silent_defaults(self):
        self.path.write_text("[device\n")
        with self.assertRaises(ValueError):
            config.load(self.path)


if __name__ == "__main__":
    unittest.main()
