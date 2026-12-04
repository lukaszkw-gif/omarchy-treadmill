import unittest

from treadctl import ftms


class TreadmillData(unittest.TestCase):
    def test_round_trip(self):
        raw = ftms.encode_treadmill_data(speed=3.5, distance_m=1234, incline=6.0, kcal=88,
                                         heart_rate=101, elapsed_s=900, trailing=b"\x35\x07\x00")
        sample = ftms.parse_treadmill_data(raw)
        self.assertEqual(sample["speed"], 3.5)
        self.assertEqual(sample["distance_m"], 1234)
        self.assertEqual(sample["incline"], 6.0)
        self.assertEqual(sample["kcal"], 88)
        self.assertEqual(sample["heart_rate"], 101)
        self.assertEqual(sample["elapsed_s"], 900)
        self.assertEqual(sample["trailing"], b"\x35\x07\x00")

    def test_only_reports_what_was_sent(self):
        sample = ftms.parse_treadmill_data(ftms.encode_treadmill_data(speed=2.0))
        self.assertEqual(sample["speed"], 2.0)
        for absent in ("distance_m", "incline", "kcal", "elapsed_s", "heart_rate"):
            self.assertNotIn(absent, sample)
        self.assertEqual(sample["trailing"], b"")

    def test_real_idle_packet_from_urevo_urtm024(self):
        # Captured from the machine with `treadctl diagnose`. Flags 0x259c: it sets
        # bit 13, reserved in FTMS, and appends three bytes.
        sample = ftms.parse_treadmill_data(bytes.fromhex("9c25" + "00" * 24))
        self.assertNotIn("truncated", sample)
        for key in ("speed", "distance_m", "incline", "kcal", "elapsed_s"):
            self.assertEqual(sample[key], 0, key)
        self.assertNotIn("heart_rate", sample)                 # zero means no heart-rate strap
        self.assertEqual(sample["trailing"], b"\x00\x00\x00")
        rebuilt = ftms.encode_treadmill_data(speed=0, distance_m=0, incline=0, elevation=(0, 0), kcal=0,
                                             heart_rate=0, elapsed_s=0, trailing=b"\x00\x00\x00", extra_flags=0x2000)
        self.assertEqual(rebuilt[:2].hex(), "9c25")
        self.assertEqual(len(rebuilt), 26)

    def test_negative_incline(self):
        sample = ftms.parse_treadmill_data(ftms.encode_treadmill_data(speed=5.0, incline=-2.5))
        self.assertEqual(sample["incline"], -2.5)

    def test_energy_not_available(self):
        # flags: energy only; total energy 0xFFFF means "not available"
        sample = ftms.parse_treadmill_data(bytes.fromhex("8000" "6400" "ffff" "ffff" "ff"))
        self.assertNotIn("kcal", sample)

    def test_truncated_packet_does_not_raise(self):
        raw = ftms.encode_treadmill_data(speed=3.0, distance_m=500, elapsed_s=60)
        for cut in range(len(raw)):
            sample = ftms.parse_treadmill_data(raw[:cut])
            self.assertTrue(sample.get("truncated"), f"cut at {cut}")

    def test_every_optional_field_is_skipped_correctly(self):
        # all thirteen flag bits set, each field filled with a distinct byte pattern
        flags = 0x1FFE
        body = (b"\x2c\x01"            # speed 3.00
                b"\x90\x01"            # avg speed
                b"\x10\x27\x00"        # distance 10000
                b"\x1e\x00\x0a\x00"    # incline 3.0, ramp 1.0
                b"\x01\x00\x02\x00"    # elevation gain
                b"\x05" b"\x06"        # paces
                b"\x40\x00\x00\x01\x05"  # energy 64
                b"\x78"                # heart rate 120
                b"\x23"                # MET
                b"\x58\x02"            # elapsed 600
                b"\x10\x00"            # remaining
                b"\x01\x00\x02\x00")   # force, power
        sample = ftms.parse_treadmill_data(flags.to_bytes(2, "little") + body + b"\xaa\xbb")
        self.assertEqual((sample["speed"], sample["distance_m"], sample["incline"]), (3.0, 10000, 3.0))
        self.assertEqual((sample["kcal"], sample["heart_rate"], sample["elapsed_s"]), (64, 120, 600))
        self.assertEqual(sample["trailing"], b"\xaa\xbb")


class ControlPoint(unittest.TestCase):
    def test_commands_match_bytes_proven_on_hardware(self):
        # These exact packets were accepted by a UREVO URTM024.
        self.assertEqual(ftms.cmd_request_control().hex(), "00")
        self.assertEqual(ftms.cmd_start().hex(), "07")
        self.assertEqual(ftms.cmd_stop().hex(), "0801")
        self.assertEqual(ftms.cmd_pause().hex(), "0802")
        self.assertEqual(ftms.cmd_set_speed(3.0).hex(), "022c01")
        self.assertEqual(ftms.cmd_set_speed(3.5).hex(), "025e01")
        self.assertEqual(ftms.cmd_set_speed(4.0).hex(), "029001")
        self.assertEqual(ftms.cmd_set_incline(6).hex(), "033c00")
        self.assertEqual(ftms.cmd_set_incline(8).hex(), "035000")

    def test_response(self):
        ok = ftms.parse_control_response(bytes.fromhex("800201"))
        self.assertEqual((ok["request"], ok["ok"]), (0x02, True))
        refused = ftms.parse_control_response(bytes.fromhex("800705"))
        self.assertEqual((refused["ok"], refused["result"]), (False, "control not permitted"))
        self.assertIsNone(ftms.parse_control_response(b"\x01\x02"))

    def test_machine_status(self):
        self.assertEqual(ftms.parse_machine_status(bytes.fromhex("0201"))["event"], "stopped")
        self.assertEqual(ftms.parse_machine_status(bytes.fromhex("0202"))["event"], "paused")
        self.assertEqual(ftms.parse_machine_status(bytes.fromhex("04"))["event"], "started")
        self.assertEqual(ftms.parse_machine_status(bytes.fromhex("01"))["event"], "reset")
        self.assertEqual(ftms.parse_machine_status(b"")["event"], "unknown")


class Capabilities(unittest.TestCase):
    def test_feature(self):
        # measures total distance (bit 2), inclination (3), energy (9), elapsed time (12);
        # accepts speed (bit 0) and inclination (bit 1) targets
        raw = (0b1_0010_0000_1100).to_bytes(4, "little") + (0b11).to_bytes(4, "little")
        feature = ftms.parse_feature(raw)
        self.assertEqual(feature["features"], ["total_distance", "inclination", "expended_energy", "elapsed_time"])
        self.assertEqual(feature["targets"], ["speed", "inclination"])
        self.assertIsNone(ftms.parse_feature(b"\x00"))

    def test_real_capabilities_of_urevo_urtm024(self):
        feature = ftms.parse_feature(bytes.fromhex("5c16000003000000"))
        self.assertEqual(feature["features"], ["total_distance", "inclination", "elevation_gain", "step_count",
                                               "expended_energy", "heart_rate", "elapsed_time"])
        self.assertEqual(feature["targets"], ["speed", "inclination"])

    def test_ranges(self):
        # the first two are the bytes the URTM024 reports
        self.assertEqual(ftms.parse_speed_range(bytes.fromhex("6400" "5802" "0a00")),
                         {"min": 1.0, "max": 6.0, "step": 0.1})
        self.assertEqual(ftms.parse_incline_range(bytes.fromhex("0000" "5a00" "0a00")),
                         {"min": 0.0, "max": 9.0, "step": 1.0})
        self.assertIsNone(ftms.parse_speed_range(bytes.fromhex("000000000000")))   # max not above min
        self.assertIsNone(ftms.parse_incline_range(b"\x00\x00"))


if __name__ == "__main__":
    unittest.main()
