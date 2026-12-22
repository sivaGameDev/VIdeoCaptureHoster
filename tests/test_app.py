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

import display_capture
import render_screen
import scenes
import secret_store
import stream_core
import youtube_api
from display_capture import DisplayDevice
from stream_core import PLANES, crop_box, fps_text, logo_filter, marked, mask, output_mode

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

    def test_stream_shapes(self):
        self.assertEqual(output_mode(1920, 1080, 60), (1920, 1080, 60.0))
        self.assertEqual(output_mode(1920, 1080, 60, 720), (1280, 720, 60.0))
        self.assertEqual(crop_box(1920, 1080, "square"), (1080, 1080, 420, 0))
        self.assertEqual(output_mode(1920, 1080, 60, 0, 0, "square"), (1080, 1080, 60.0))
        self.assertEqual(output_mode(1920, 1080, 60, 720, 30, "square"), (720, 720, 30.0))
        self.assertEqual(crop_box(1920, 1080, "vertical"), (608, 1080, 656, 0))
        self.assertEqual(output_mode(1920, 1080, 60, 1080, 0, "vertical"), (1080, 1920, 60.0))
        self.assertEqual(output_mode(2560, 1440, 60, 720, 0, "vertical")[0], 720)
        self.assertIn("crop=1080:1080:420:0", logo_filter(dict(path="x", pos="tr", size=10, opacity=80, ratio=2.0),
                                                          1080, "", "", crop_box(1920, 1080, "square")))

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


class Display(unittest.TestCase):
    def setUp(self):
        self.one = DisplayDevice(0, 0, r"\\.\DISPLAY1", 0, 0, 1920, 1080)
        self.two = DisplayDevice(0, 1, r"\\.\DISPLAY2", 1920, 0, 2560, 1440)

    def test_the_desktop_is_never_chosen_by_itself(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(render_screen, "video_devices", lambda: [self.one, self.two]):
            ini = QSettings(os.path.join(folder, "t.ini"), QSettings.IniFormat)
            form = render_screen.SetupDialog(ini)
            self.assertEqual(form.cmb_type.currentData(), "Capture card")
            self.assertFalse(form.btn_go.isEnabled())
            self.assertFalse(form.save())
            form.cmb_type.setCurrentIndex(form.cmb_type.findData(render_screen.DISPLAY))
            form.cmb_dev.setCurrentIndex(1)
            self.assertIn("START DISPLAY CAPTURE", form.btn_go.text())
            self.assertFalse(form.cmb_screen.isEnabled())             # no Render Screen for a display
            self.assertTrue(form.save())
            self.assertEqual(bytes(ini.value("video_id")), self.two.id())
            self.assertEqual(render_screen.SetupDialog(ini).cmb_dev.currentData(), self.two)
            ini.sync()

    def test_only_the_chosen_display_is_used(self):
        with mock.patch.object(display_capture, "video_devices", lambda: [self.one, self.two]):
            self.assertEqual(display_capture.chosen_devices(b"a card"), [])
            self.assertEqual(display_capture.chosen_devices(self.two.id()), [self.two])
        with mock.patch.object(display_capture, "video_devices", lambda: [self.one]):
            self.assertEqual(display_capture.chosen_devices(self.two.id(), self.two), [self.two])
            self.assertEqual(display_capture.chosen_devices(self.two.id()), [])

    def test_times_are_even(self):
        late = [0, .012, .001, .015, .003] * 40                      # seconds each picture arrives late
        last, times = 0.0, []
        for i, x in enumerate(late):
            now = 100 + i / 60 + x
            last = display_capture.steady(last, now, 1 / 60)
            self.assertLessEqual(last, now)
            times.append(last)
        gaps = [b - a for a, b in zip(times[60:], times[61:])]
        self.assertLess(max(gaps) - min(gaps), 0.004)
        self.assertEqual(display_capture.steady(last, last + 3, 1 / 60), last + 3)

    def test_sizes_are_even(self):
        odd = DisplayDevice(0, 0, "x", 0, 0, 1367, 769)
        for f in odd.videoFormats() + self.two.videoFormats():
            self.assertEqual((f.resolution().width() % 2, f.resolution().height() % 2), (0, 0))


class Ending(unittest.TestCase):
    """What was captured before the end of a stream still has to reach the viewers."""

    def test_waits_while_data_moves(self):
        core, polls = stream_core.StreamCore(lambda *a: None), []

        def ready():
            polls.append(1)
            core._tap_bytes += 1
            return len(polls) > 20                                   # about 0.4 s, longer than `quiet`
        self.assertTrue(core._drained(ready, quiet=0.15))

    def test_gives_up_when_nothing_moves(self):
        self.assertFalse(stream_core.StreamCore(lambda *a: None)._drained(lambda: False, quiet=0.1))


class SignIn(unittest.TestCase):
    def tearDown(self):
        youtube_api.builtin_client.cache_clear()

    def _bundle(self, text):
        folder = tempfile.mkdtemp()
        with open(os.path.join(folder, youtube_api.BUILT_IN_FILE), "w", encoding="utf-8") as f:
            f.write(text)
        youtube_api.builtin_client.cache_clear()
        return mock.patch.object(sys, "_MEIPASS", folder, create=True)

    def test_built_in_client_is_used(self):
        with self._bundle('{"installed": {"client_id": "id-1", "client_secret": "s-1"}}'):
            self.assertEqual(youtube_api.builtin_client(), ("id-1", "s-1"))

    def test_damaged_built_in_client_means_none(self):
        with self._bundle("not json"):
            self.assertEqual(youtube_api.builtin_client(), ("", ""))

    def test_client_file_is_never_committed(self):
        got = subprocess.run(["git", "check-ignore", "-q", youtube_api.BUILT_IN_FILE], cwd=ROOT)
        self.assertEqual(got.returncode, 0)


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
