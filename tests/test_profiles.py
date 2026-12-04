import tempfile
import unittest
from pathlib import Path

from treadctl import profiles


class Builtin(unittest.TestCase):
    def test_every_shipped_profile_is_valid(self):
        files = sorted(profiles.BUILTIN_DIR.glob("*.toml"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(path.name):
                profile = profiles.load_file(path)
                self.assertTrue(profile.names)

    def test_urevo_matches_by_bluetooth_name(self):
        empty = Path(tempfile.mkdtemp())
        self.assertEqual(profiles.pick("URTM024", user_dir=empty).id, "urevo-urtm024")
        self.assertEqual(profiles.pick("urtm024-A1", user_dir=empty).id, "urevo-urtm024")
        self.assertEqual(profiles.pick("SomeOtherPad", user_dir=empty).id, "generic")
        self.assertEqual(profiles.pick(None, user_dir=empty).id, "generic")

    def test_urevo_steps(self):
        profile = profiles.load_file(profiles.BUILTIN_DIR / "urevo-urtm024.toml")
        # trailing bytes seen on the real machine at 1845 steps
        self.assertEqual(profile.decode_extras(bytes.fromhex("350700")), {"steps": 1845})
        self.assertEqual(profile.decode_extras(b"\x01"), {})          # too short: no value, no crash

    def test_generic_decodes_nothing(self):
        self.assertEqual(profiles.GENERIC.decode_extras(bytes.fromhex("350700")), {})


class UserProfiles(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text)
        return path

    def test_user_profile_wins_over_builtin(self):
        self.write("urevo-urtm024.toml", 'name = "Mine"\n[match]\nnames = ["URTM024*"]\n')
        picked = profiles.pick("URTM024", user_dir=self.dir)
        self.assertEqual((picked.name, picked.source, picked.steps), ("Mine", "user", None))

    def test_new_model(self):
        self.write("acme-pad.toml", 'name = "ACME Pad"\n[match]\nnames = ["ACME-*"]\n'
                                    '[steps]\noffset = 1\nlength = 2\nbyteorder = "big"\n'
                                    '[limits.speed]\nmin = 0.5\nmax = 8\n')
        picked = profiles.pick("acme-77", user_dir=self.dir)
        self.assertEqual(picked.id, "acme-pad")
        self.assertEqual(picked.decode_extras(bytes.fromhex("ff0102")), {"steps": 0x0102})
        self.assertEqual(picked.speed, {"min": 0.5, "max": 8.0, "step": 0.1})

    def test_broken_file_is_reported_not_fatal(self):
        self.write("broken.toml", "name = ")
        loaded, errors = profiles.load_all(self.dir)
        self.assertEqual(len(errors), 1)
        self.assertIn("broken.toml", errors[0])
        self.assertTrue(any(p.id == "urevo-urtm024" for p in loaded))

    def test_validation_messages(self):
        cases = {
            'name = "X"\n': "names",
            'name = "X"\n[match]\nnames = ["*"]\n': "wildcards",
            'name = "X"\n[match]\nnames = ["A*"]\n[steps]\nlength = 9\n': "length",
            'name = "X"\n[match]\nnames = ["A*"]\n[limits.speed]\nmin = 5\nmax = 2\n': "greater",
            'name = "X"\ncolour = 1\n[match]\nnames = ["A*"]\n': "unknown",
        }
        for number, (text, expected) in enumerate(cases.items()):
            with self.subTest(expected):
                with self.assertRaises(profiles.ProfileError) as caught:
                    profiles.load_file(self.write(f"case{number}.toml", text))
                self.assertIn(expected, str(caught.exception))

    def test_named_profile_in_config(self):
        self.write("acme-pad.toml", 'name = "ACME Pad"\n[match]\nnames = ["ACME-*"]\n')
        self.assertEqual(profiles.pick("URTM024", wanted="acme-pad", user_dir=self.dir).id, "acme-pad")
        self.assertEqual(profiles.pick("URTM024", wanted="missing", user_dir=self.dir).id, "generic")


if __name__ == "__main__":
    unittest.main()
