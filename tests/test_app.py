# SPDX-License-Identifier: GPL-3.0-only
"""Tests that need no capture card, no FFmpeg and no network, and never touch the app's saved settings."""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

import scenes
import secret_store
import stream_core
from stream_core import PLANES, fps_text, logo_filter, marked, mask

app = QApplication.instance() or QApplication([])


class Scenes(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.ini = QSettings(os.path.join(self.folder.name, "t.ini"), QSettings.IniFormat)

    def tearDown(self):
        self.ini.sync()
        self.folder.cleanup()

    def test_saved_scene_comes_back(self):
        cfg = scenes.load_scene(self.ini, "video")
        self.assertTrue(cfg["loop"])
        scenes.save_scene(self.ini, "video", dict(cfg, loop=False, logo_at="br"))
        again = scenes.load_scene(self.ini, "video")
        self.assertEqual((again["loop"], again["logo_at"]), (False, "br"))

    def test_damaged_settings_give_defaults(self):
        for bad in ("{", "[]", '{"brb": {"volume": "loud", "unknown": 1}}'):
            self.ini.setValue("live_scenes", bad)
            self.assertEqual(scenes.load_scene(self.ini, "brb")["volume"], 60)

    def test_logo_stays_inside_the_picture(self):
        for size in ((400, 160), (3000, 100), (200, 200)):
            img = QImage(*size, QImage.Format_ARGB32)
            for at in ("tl", "tr", "bl", "br", "mid"):
                for pct in (5, 60):
                    x, y, w, h = scenes.logo_rect(at, pct, img, 1920, 1080)
                    self.assertTrue(x >= 0 and y >= 0 and x + w <= 1920 and y + h <= 1080, (size, at, pct))

    def test_logo_on_and_off(self):
        path = os.path.join(self.folder.name, "logo.png")
        logo = QImage(200, 100, QImage.Format_ARGB32)
        logo.fill(QColor(0, 255, 0))
        logo.save(path)

        def green(on):
            pic = scenes.render_scene("starting", 640, 360, dict(scenes.load_scene(self.ini, "starting"), logo_on=on), path)
            return any(QColor(pic.pixel(320, y)).getRgb()[:3] == (0, 255, 0) for y in range(360))
        self.assertTrue(green(True))
        self.assertFalse(green(False))


class Stream(unittest.TestCase):
    def test_key_is_hidden(self):
        self.assertNotIn("abcd-1234", mask("rtmps://x/live2/abcd-1234 failed", "abcd-1234"))

    def test_frame_rates(self):
        self.assertEqual([fps_text(60 * 1000 / 1001), fps_text(60), fps_text(48)], ["60000/1001", "60", "48"])

    def test_logo_rows(self):
        for pix, planes in PLANES.items():
            w, h = 64, 8
            frame = bytes(sum(w * b // xd * (h // yd) for b, xd, yd in planes))
            taller = sum(w * b // xd * ((h + 2) // yd) for b, xd, yd in planes)
            on, off = (b"".join(marked(memoryview(frame), pix, w, h, v)) for v in (True, False))
            self.assertEqual((len(on), len(off)), (taller, taller), pix)
            self.assertNotEqual(on, off, pix)
        self.assertIn("overlay", logo_filter(dict(path="x", pos="tr", size=10, opacity=80, ratio=2.0), 1080, "", ""))

    def test_secrets_are_encrypted(self):
        hidden = secret_store.protect("test-value")
        self.assertNotIn("test-value", str(hidden))
        self.assertEqual(secret_store.unprotect(hidden), "test-value")


class Encoder(unittest.TestCase):
    def pick(self, speeds, **more):
        with mock.patch.object(stream_core, "measure_encoder", lambda _f, e, p, *_a, **_k: speeds.get((e, p), 0)):
            got = stream_core.pick_encoder("ffmpeg", 1920, 1080, 60, gpus=[dict(id="a", kind="amf", name="A", index=0)], **more)
            return got and got[:2]

    def test_chosen_format_is_kept(self):
        pc = {("hevc_amf", "quality"): 100, ("h264_amf", "quality"): 50, ("h264_amf", "balanced"): 86, ("libx264", "speed"): 200}
        self.assertEqual(self.pick(pc), ("hevc_amf", "quality"))
        self.assertEqual(self.pick(pc, codec="hevc"), ("hevc_amf", "quality"))
        self.assertEqual(self.pick(pc, codec="h264"), ("h264_amf", "balanced"))

    def test_never_the_other_format(self):
        self.assertIsNone(self.pick({("h264_amf", "speed"): 300, ("libx264", "speed"): 300}, codec="hevc"))
        self.assertIsNone(self.pick({("hevc_amf", "speed"): 300}, codec="h264"))

    def test_chosen_format_that_just_keeps_up(self):
        pc = {("h264_amf", "quality"): 30, ("h264_amf", "balanced"): 50, ("h264_amf", "speed"): 66, ("libx264", "speed"): 75}
        self.assertEqual(self.pick(pc, codec="h264"), ("h264_amf", "speed"))
        self.assertIsNone(self.pick(pc))


class Project(unittest.TestCase):
    def test_both_designs_open(self):
        report = os.path.join(tempfile.mkdtemp(), "report.txt")
        subprocess.run([sys.executable, os.path.join(ROOT, "amd_ccs.py"), "--self-test", report], cwd=ROOT, timeout=120)
        with open(report, encoding="utf-8") as f:
            text = f.read()
        self.assertTrue(text.rstrip().endswith("PASSED"), text)

    def test_nothing_private_in_the_source(self):
        bad = re.compile(r"GOCSPX-|AIza[0-9A-Za-z_-]{30}|ya29\.|\.apps\.googleusercontent\.com|[A-Za-z]:\\+Users\\+[A-Za-z]"
                         r"|\b[a-z0-9]{4}(?:-[a-z0-9]{4}){4}\b")
        for name in os.listdir(ROOT):
            if name.endswith((".py", ".md", ".bat")):
                with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                    self.assertIsNone(bad.search(f.read()), name)


if __name__ == "__main__":
    unittest.main()
