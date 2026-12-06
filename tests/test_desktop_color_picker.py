import os
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine

ROOT = Path(__file__).resolve().parents[1]
PROBE = b"""
import QtQuick
Item {
    property bool passed: false
    property string details: ""
    ColorPicker { id: p }
    Component.onCompleted: {
        var bad = []
        var cases = [["#5A2A91", "#5a2a91"], ["#FFFFFF", "#ffffff"], ["#000000", "#000000"],
                     ["#00bfa5", "#00bfa5"], ["#ff0000", "#ff0000"], ["#3f915a", "#3f915a"]]
        for (var i = 0; i < cases.length; i++) {
            if (!p.choose(cases[i][0]) || p.value !== cases[i][1]) bad.push(cases[i][0] + "->" + p.value)
        }
        if (p.choose("nope") || p.value !== "#3f915a") bad.push("invalid changed " + p.value)
        p.hue = 1 / 3; p.saturation = 1; p.brightness = 1; p.sync()
        if (p.value !== "#00ff00") bad.push("hue->" + p.value)
        p.choose("#00bfa5"); p.sync()
        if (p.value !== "#00bfa5") bad.push("sync->" + p.value)
        for (var j = 0; j < p.swatches.length; j++)
            if (!/^#[0-9a-f]{6}$/.test(p.swatches[j])) bad.push("swatch " + p.swatches[j])
        var got = ""
        p.picked.connect(function(c) { got = c })
        p.openFor(2, "#FF0000")
        if (p.index !== 2 || p.value !== "#ff0000" || p.hue > 0.0001 || p.saturation !== 1 || p.brightness !== 1)
            bad.push("openFor " + p.index + " " + p.value + " " + p.hue)
        p.openFor(1, "zzz")
        if (p.index !== 1 || p.value !== "#ffffff") bad.push("fallback " + p.value)
        p.picked(p.value)
        if (got !== "#ffffff") bad.push("picked " + got)
        passed = bad.length === 0
        details = bad.join(", ")
    }
}
"""


class ColorPickerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.engine = QQmlEngine()
        cls.component = QQmlComponent(cls.engine)
        cls.component.setData(PROBE, QUrl.fromLocalFile(str(ROOT / "desktop" / "ColorPickerProbe.qml")))
        cls.probe = cls.component.create()
        if cls.probe is None:
            raise AssertionError(cls.component.errorString())
        cls.errors = cls.component.errorString()

    def test_colors_round_trip_and_invalid_code_keeps_value(self):
        self.assertEqual(self.errors, "")
        self.assertTrue(self.probe.property("passed"), self.probe.property("details"))


if __name__ == "__main__":
    unittest.main()
