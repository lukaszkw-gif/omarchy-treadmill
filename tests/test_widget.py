"""Static checks on the bar widget.

The QML linter accepts both of these mistakes, and each one stops the whole
widget from loading - which only shows once it is installed in a running bar.
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
WIDGET = (ROOT / "BarWidget.qml").read_text(encoding="utf-8")
DECLARATION = re.compile(r"^(\s*)(?:readonly\s+)?property\s+[\w.<>]+\s+(\w+)\s*(?::|$)", re.M)

# Names QtQuick's Item already owns. Declaring one again is a load error.
ITEM_NAMES = {
    "left", "right", "top", "bottom", "horizontalCenter", "verticalCenter", "baseline",
    "x", "y", "z", "width", "height", "implicitWidth", "implicitHeight", "parent", "children",
    "data", "resources", "state", "states", "transitions", "anchors", "visible", "enabled",
    "opacity", "scale", "rotation", "clip", "focus", "activeFocus", "layer", "transform",
}


class WidgetSource(unittest.TestCase):
    def test_no_property_is_declared_twice_in_one_object(self):
        # declarations at the same indentation belong to sibling scopes at worst;
        # the root object's own (two spaces) must be unique
        seen = {}
        for indent, name in DECLARATION.findall(WIDGET):
            if len(indent) == 2:
                self.assertNotIn(name, seen, f"root property '{name}' is declared twice")
                seen[name] = True
        self.assertIn("phase", seen)          # the walker's animation phase lives here

    def test_no_property_shadows_an_item_name(self):
        for _, name in DECLARATION.findall(WIDGET):
            self.assertNotIn(name, ITEM_NAMES, f"'{name}' is a built-in Item property")

    def test_every_string_key_used_exists_in_english(self):
        english = json.loads((ROOT / "i18n" / "en.json").read_text(encoding="utf-8"))
        used = set(re.findall(r'\bt\("([\w.]+)"\)', WIDGET))
        self.assertTrue(used)
        for key in sorted(used):
            if key.endswith("."):
                continue                       # built at run time, e.g. "day." + index
            self.assertIn(key, english, f"string '{key}' is used but not in i18n/en.json")

    def test_settings_in_the_manifest_match_what_the_widget_reads(self):
        manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))["barWidget"]
        declared = {field["key"] for field in manifest["schema"]}
        read = set(re.findall(r'\bsetting\("(\w+)"', WIDGET))
        self.assertEqual(declared, read)
        self.assertEqual(set(manifest["defaults"]), declared)
        for field in manifest["schema"]:
            self.assertEqual(field["defaultValue"], manifest["defaults"][field["key"]])

    def test_translations_have_no_stray_keys(self):
        english = set(json.loads((ROOT / "i18n" / "en.json").read_text(encoding="utf-8")))
        for path in sorted((ROOT / "i18n").glob("*.json")):
            extra = set(json.loads(path.read_text(encoding="utf-8"))) - english
            self.assertFalse(extra, f"{path.name} has keys that en.json lacks: {sorted(extra)}")


if __name__ == "__main__":
    unittest.main()
