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

import amd_ccs
import cli
import command_link
import dashboard
import display_capture
import kick_api
import live_panel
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


class Streams(unittest.TestCase):
    """The app's window, with stand-ins for YouTube and the stream processes."""

    @classmethod
    def setUpClass(cls):                                             # one window for all: opening one takes seconds
        cls.folder = tempfile.TemporaryDirectory()
        ini = QSettings(os.path.join(cls.folder.name, "t.ini"), QSettings.IniFormat)
        for k, v in (("live_dual", "true"), ("live_title", "GTA night")):
            ini.setValue(k, v)
        ini.sync()
        with mock.patch.object(amd_ccs, "QSettings", lambda *_a: ini):
            cls.win = amd_ccs.make_window("new")
        cls.live = cls.win.live

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.folder.cleanup()

    def setUp(self):
        L = self.live
        L.chk_dual.setChecked(True)
        self.made, self.closed, self.refuse = [], [], ""

        def create(title, privacy, _desc, _details, stream=youtube_api.STREAM_TITLE, **_k):
            if stream == self.refuse:
                raise youtube_api.YouTubeError("refused")
            self.made.append((title, privacy, stream))
            n = len(self.made)
            return dict(id=f"id{n}", stream_id=f"s{n}", url=f"rtmp://x/live/{n}", watch="", privacy=privacy, title=title, warnings=[])
        L.yt.client_id = L.yt.refresh_token = "test"
        L.yt.create_broadcast, L.yt.end_broadcast = create, self.closed.append

        def now(fn, done):                                           # no threads: the answer is there at once
            done = L._followed(done)
            try:
                done((True, fn()))
            except youtube_api.YouTubeError as e:
                done((False, str(e)))
        L._bg = now
        L._pick = lambda *_a, **_k: ("hevc_amf", "quality", 100.0, "")
        self.sent = {}
        for name, e in (("main", L.engine), ("portrait", L.engine2), ("kick", L.engine3)):
            e.start = lambda url, e=e, name=name, **k: (self.sent.update({name: dict(k, url=url)}), setattr(e, "streaming", True),
                                                        e._set_state("live"))
            e.stop = lambda e=e: e.state != "off" and e._set_state("ending")
        for patch in (mock.patch.object(type(self.win), "capturing", True), mock.patch.object(live_panel, "find_ffmpeg", lambda: "x")):
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        L = self.live
        L.set_planned(None)
        L.s.setValue("live_pairs", "{}")
        L._ending, L._close_at, L._closing, L.broadcast, L.broadcast2 = False, None, [], None, None
        L._wait.stop()
        for e in (L.engine, *L.sides):
            e.state = "off"


class DualOutput(Streams):
    def test_two_streams_with_two_titles(self):
        L = self.live
        L.go_live()
        self.assertEqual(self.made, [("GTA night", "private", "CaptureStream"),
                                     ("GTA night | Portrait", "private", "CaptureStream Portrait")])
        self.assertEqual((self.sent["main"]["shape"], self.sent["portrait"]["shape"]), ("wide", "vertical/75/blur"))
        self.assertNotEqual(self.sent["main"]["url"], self.sent["portrait"]["url"])
        L.end()
        L.engine.all_sent = L.engine2.all_sent = True
        L.engine._set_state("off")
        self.assertFalse(L.finishing)                                # the portrait stream still sends its end
        L.engine2._set_state("off")
        self.assertTrue(L.finishing)
        L._close_broadcast()
        self.assertEqual(self.closed, ["id1", "id2"])

    def test_portrait_layouts(self):
        box = stream_core.crop_box
        self.assertEqual(box(1920, 1080, "vertical/100/blur"), box(1920, 1080, "vertical"))
        self.assertEqual([box(1920, 1080, f"vertical/{c}/blur")[0] for c in (85, 75, 65, 0)], [714, 810, 934, 1920])
        for c in (100, 85, 75, 65, 0):
            self.assertEqual(stream_core.output_mode(1920, 1080, 60, 720, 0, f"vertical/{c}/blur"), (720, 1280, 60.0))
        self.assertEqual(stream_core.framed(box(1920, 1080, "vertical"), 720, 1280, "vertical"), "")
        self.assertIn("scale=720:960:", stream_core.framed(box(1920, 1080, "vertical/75/blur"), 720, 1280, "vertical/75/blur"))
        L = self.live
        L.chk_dual.setChecked(False)
        L._refresh()
        self.assertFalse(L.portrait)

    def test_portrait_trouble_leaves_the_main_stream_alone(self):
        L = self.live
        L.go_live()
        L.engine2._on_message(L.engine2._w, "off", [False])
        L.engine2.failed.emit("test")
        self.assertTrue(L.streaming)
        self.assertIn("goes on", L._pline)
        L.end()
        L.engine._set_state("off")
        L._close_broadcast()
        self.assertEqual(self.closed, ["id1"])

    def test_portrait_refused_by_youtube(self):
        self.refuse = youtube_api.STREAM_TITLE_2
        self.live.go_live()
        self.assertTrue(self.live.streaming)
        self.assertNotIn("portrait", self.sent)

    def test_portrait_never_runs_on_its_own(self):
        L = self.live
        L.go_live()
        L.engine._set_state("off")                                   # the main stream broke off
        self.assertEqual(L.engine2.state, "ending")

    def test_off_means_one_stream(self):
        self.live.chk_dual.setChecked(False)
        self.live.go_live()
        self.assertEqual((len(self.made), list(self.sent)), (1, ["main"]))

    def test_titles_fit(self):
        t = youtube_api.title_with
        self.assertEqual(t("My stream", "| Portrait"), "My stream | Portrait")
        self.assertEqual(t("My stream | portrait", "| Portrait"), "My stream | portrait")
        self.assertEqual(t("My stream", ""), "My stream")
        long = t("x" * 100, "| Portrait")
        self.assertEqual((len(long), long.endswith(" | Portrait")), (100, True))

    def test_title_leaves_room_for_the_ending(self):
        L = self.live
        L.chk_dual.setChecked(False)
        L.edt_title.setText("x" * 100)
        L.chk_dual.setChecked(True)
        self.assertEqual(L.edt_title.text(), "x" * 89)
        self.assertEqual(len(youtube_api.title_with(L.edt_title.text(), youtube_api.PORTRAIT_END)), 100)
        L.chk_dual.setChecked(False)
        self.assertEqual(L.edt_title.text(), "x" * 100)              # nothing was lost
        L.edt_title.setText("a <b> c")
        self.assertEqual(L.edt_title.text(), "a b c")
        L.edt_title.setText("GTA night")

    def test_youtube_only_while_signed_in(self):
        L, w = self.live, self.win
        w._sync()
        self.assertFalse(w.nav.button(8).isHidden() or L.btn_dash.isHidden() or L.btn_studio.isHidden())
        w.go(8)
        L.yt.refresh_token = ""
        L._refresh()
        w._sync()
        self.assertTrue(w.nav.button(8).isHidden() and L.btn_dash.isHidden() and L.btn_studio.isHidden())
        self.assertEqual(w.stack.currentIndex(), 3)
        w.pages[3].sync()
        self.assertFalse(w.pages[3].row_key.isHidden() or w.pages[3].row_pkey.isHidden())   # a key for each stream

    def test_page_is_kept_and_sent(self):
        L, P = self.live, self.live.panel
        P.txt_desc.setPlainText("d" * 6000)
        P.edt_tags.setText("gta 6, #gaming, GTA 6")
        P.chk_likes.setChecked(False)
        P.cmb_tlang.setCurrentIndex(P.cmb_tlang.findData("en"))
        P.cmb_text.setCurrentIndex(P.cmb_text.findData("hi"))
        P._texts["hi"] = ["Namaste", "x"]
        P.save()
        d = L.details()
        self.assertEqual((len(d["description"]), d["tags"], d["likes"], d["texts"]),
                         (5000, ["gta 6", "gaming"], False, {"hi": ["Namaste", "x"]}))
        self.assertEqual(dashboard.for_portrait("T", d)[1]["texts"]["hi"][0], "Namaste | Portrait")

    def test_ads_only_where_allowed(self):
        L = self.live
        L.s.setValue("live_ads", "low")
        for ok, shown, sent in ((None, True, ""), (False, True, ""), (True, False, "low")):
            L.ads_ok = ok
            L._refresh()
            self.assertEqual((L.panel.card_ads.isHidden(), L.details()["ads"]), (shown, sent))
        L.ads_ok = None
        L.s.setValue("live_ads", "")

    def test_schedule_makes_a_pair(self):
        L, P = self.live, self.live.panel
        L.yt.upcoming = lambda: [dict(id=f"id{i}", title="t", start=None, privacy="private") for i in (1, 2)]
        P._schedule()
        self.assertEqual([m[0] for m in self.made], ["GTA night", "GTA night | Portrait"])
        self.assertEqual((dashboard.pairs(L.s), P.lst.count()), ({"id1": "id2"}, 1))
        P.lst.setCurrentRow(0)
        P._use()
        used = []
        L.yt.use_broadcast = lambda i, stream=youtube_api.STREAM_TITLE: used.append((i, stream)) or dict(
            id=i, stream_id="", url=f"rtmp://x/live/{i}", watch="", privacy="private", title="t", warnings=[])
        L.go_live()
        self.assertEqual(used, [("id1", "CaptureStream"), ("id2", "CaptureStream Portrait")])
        self.assertEqual(len(self.made), 2)                          # nothing new was created

    def test_scene_is_drawn_inside_the_strip(self):
        L = self.live
        key, cfg = L._scene_key("rgba", 1920, 1080, "vertical")
        key = ("starting",) + key[1:]
        with mock.patch.object(live_panel, "stills_bytes", lambda _f, pics, *_a: pics):
            self.assertTrue(L._draw_still(key, dict(cfg, title="STARTING SOON", bg="#00FF00", minutes=0), ""))
        pic = L._stills[key]["still"]
        self.assertEqual((pic.width(), QColor(pic.pixel(640, 5)).green(), QColor(pic.pixel(670, 5)).green() > 200), (1920, 0, True))


class KickOutput(Streams):
    """Kick alone and beside YouTube."""

    def setUp(self):
        super().setUp()
        L = self.live
        L.chk_dual.setChecked(False)
        L.kick.edt_server.setText("rtmps://abc.global-contribute.live-video.net")
        L.kick.edt_key.setText("sk_test")
        self.ask = mock.patch.object(live_panel.QMessageBox, "question", return_value=live_panel.QMessageBox.Yes)
        self.ask.start()

    def tearDown(self):
        L = self.live
        super().tearDown()
        self.ask.stop()
        L.kick.api = kick_api.Kick()
        L.kick.cmb_dest.setCurrentIndex(0)

    def to(self, place):
        k = self.live.kick
        k.cmb_dest.setCurrentIndex(k.cmb_dest.findData(place))

    def test_kick_alone(self):
        L = self.live
        L.chk_dual.setChecked(True)                                  # belongs to YouTube: not used now
        self.to("kick")
        L.go_live()
        self.assertEqual((self.made, list(self.sent)), ([], ["main"]))
        a = self.sent["main"]
        self.assertEqual(a["url"], "rtmps://abc.global-contribute.live-video.net:443/app/sk_test")
        self.assertEqual((a["rc"], a["shape"], a["kbps"] <= 8000), ("cbr", "wide", True))
        self.assertEqual(L._codec(), "h264")
        L.end()
        L.engine._set_state("off")
        self.assertTrue(L.idle and not L.finishing)

    def test_kick_beside_youtube(self):
        L = self.live
        L.chk_dual.setChecked(True)
        self.to("both")
        L.go_live()
        self.assertEqual(sorted(self.sent), ["kick", "main", "portrait"])
        self.assertTrue(self.sent["kick"]["encoder"].startswith(("h264", "libx264")))
        self.assertEqual(self.sent["kick"]["shape"], "wide")
        L.engine3._set_state("off")
        L.engine3.failed.emit("test")                                # Kick trouble leaves YouTube alone
        self.assertTrue(L.streaming)
        self.assertIn("goes on", L._kline)
        L.engine._set_state("off")
        self.assertEqual(L.engine2.state, "ending")

    def test_kick_that_refuses_does_not_stop_youtube(self):
        L = self.live
        L.kick.api = kick_api.Kick("id", "secret", "token")
        L.kick.edt_key.setText("")
        self.to("both")
        with mock.patch.object(L.kick.api, "_call", side_effect=youtube_api.YouTubeError("no")):
            L.go_live()
        self.assertTrue(L.streaming)
        self.assertNotIn("kick", self.sent)

    def test_kick_needs_its_key(self):
        self.live.kick.edt_key.setText("")
        self.to("kick")
        self.live.go_live()
        self.assertEqual(self.sent, {})

    def test_kick_limits(self):
        L = self.live
        self.to("both")
        for cap, want in (((2560, 1440, 120.0), (1920, 1080, 60.0)), ((1920, 1080, 60.0), (1920, 1080, 60.0)),
                          ((3440, 1440, 60.0), (1916, 802, 60.0)), ((1280, 720, 30.0), (1280, 720, 30.0))):
            with mock.patch.object(L, "_capture_mode", return_value=cap):
                self.assertEqual(L.kick.mode(), want)

    def test_signing_in_brings_address_title_and_category(self):
        L, calls = self.live, []
        L.kick.api = kick_api.Kick("id", "secret", "token")

        def call(method, path, params=None, body=None):
            calls.append((method, body))
            return {"data": [{"slug": "me", "stream": {"url": "rtmps://k.net:443/app", "key": "sk_1"}}]} if method == "GET" else {}
        L.kick.edt_title.setText("On Kick")
        L.kick.edt_tags.setText("gta6, #live, gta6")
        self.to("kick")
        with mock.patch.object(L.kick.api, "_call", side_effect=call):
            L.go_live()
        self.assertEqual(self.sent["main"]["url"], "rtmps://k.net:443/app/sk_1")
        self.assertEqual(calls[0], ("PATCH", {"stream_title": "On Kick", "custom_tags": ["gta6", "live"]}))


class Commands(Streams):
    """The command line, against the same window."""

    def setUp(self):
        super().setUp()
        self.live.chk_dual.setChecked(False)
        self.link = command_link.CommandLink(lambda: self.win, "CaptureStream.test.%d" % os.getpid())
        self.addCleanup(self.link.server.close)

    def tearDown(self):
        L = self.live
        super().tearDown()
        L.s.setValue("live_privacy", "private")
        L._set_vis("private")
        L.kick.cmb_dest.setCurrentIndex(0)

    def run_(self, do, **more):
        return self.link.run(dict(more, do=do))

    def test_public_needs_yes(self):
        L = self.live
        L._refresh()
        self.assertEqual(self.run_("set", name="visibility", value="PUBLIC")["value"], "public")
        with mock.patch.object(live_panel.QMessageBox, "question", side_effect=AssertionError("a question on the screen")):
            self.assertRaises(command_link.Refused, self.run_, "live")
            self.assertEqual(self.sent, {})
            self.run_("live", yes=True)
        self.assertEqual(self.run_("status")["state"], "live")
        self.assertRaises(command_link.Refused, self.run_, "live", yes=True)

    def test_live_stream_is_not_made_public_without_yes(self):
        L = self.live
        L._refresh()
        self.run_("live")
        self.assertRaises(command_link.Refused, self.run_, "set", name="visibility", value="public")
        self.assertEqual((L.broadcast["privacy"], L.cmb_vis.currentData()), ("private", "private"))

    def test_settings_keep_the_apps_rules(self):
        L = self.live
        self.assertEqual(self.run_("set", name="bitrate", value="9000")["value"], "9000")
        for name, value in (("bitrate", "1"), ("portrait", "maybe"), ("nothing", "1"), ("logo", "Z:/none.png")):
            self.assertRaises(command_link.Refused, self.run_, "set", name=name, value=value)
        L._refresh()
        self.run_("live")
        self.assertRaises(command_link.Refused, self.run_, "set", name="bitrate", value="6000")      # locked while live
        self.assertRaises(command_link.Refused, self.run_, "key", name="youtube", value="x")
        self.run_("end")

    def test_keys_are_never_given_out(self):
        self.run_("key", name="youtube", value="very-secret-1")
        self.run_("key", name="kick", value="very-secret-2")
        self.assertEqual(self.live.edt_key.text(), "very-secret-1")
        self.assertNotIn("very-secret", str(self.run_("settings")) + str(self.run_("status")))

    def refused(self, do, **more):
        with self.assertRaises(command_link.Refused) as c:
            self.run_(do, **more)
        return str(c.exception)

    def done(self, do, **more):
        """A command that starts a job, with what the job told."""
        self.assertTrue(self.run_(do, **more)["job"])
        j = self.run_("job")
        self.assertFalse(j["running"])
        return j

    def test_whole_youtube_page(self):
        L = self.live
        L._refresh()
        L.yt.playlists = lambda: [("PL1", "GTA 6"), ("PL2", "Same"), ("PL3", "same")]
        self.done("playlists")
        self.assertNotIn("job", self.run_("playlists"))                                # read once
        for name, value, back in (("playlist", "gta 6", "PL1"), ("made-for-kids", "on", "on"), ("licence", "creativeCommon", None),
                                  ("title-language", "English", "en"), ("spoken-language", "hi", "hi"), ("rewind", "off", "off"),
                                  ("paid-promotion", "yes", "on"), ("paid-by", "@brand", "@brand"), ("altered-content", "on", "on"),
                                  ("embedding", "off", "off"), ("show-likes", "off", "off"), ("recording-date", "on", "on"),
                                  ("keep-video", "off", "off"), ("tags", "gta 6, live", None), ("description", "one\ntwo", "one\ntwo")):
            self.assertEqual(self.run_("set", name=name, value=value)["value"], back or value)
        d = L.details()                                                                # saved at once: what Go Live uses
        self.assertEqual((d["playlist"], d["kids"], d["license"], d["title_lang"], d["audio_lang"], d["dvr"], d["paid"], d["brand"],
                          d["altered"], d["embed"], d["likes"], d["record"], d["tags"], d["description"]),
                         ("PL1", True, "creativeCommon", "en", "hi", False, True, "@brand", True, False, False, False,
                          ["gta 6", "live"], "one\ntwo"))
        self.assertIn("more than one", self.refused("set", name="playlist", value="same"))
        self.assertEqual(self.run_("set", name="playlist", value="none")["value"], "none")
        self.assertIn("Too long", self.refused("set", name="description", value="x" * 5001))
        self.assertTrue(self.run_("set", name="tags", value=",".join(f"word number {i}" for i in range(80)))["note"])
        self.assertTrue(self.run_("set", name="title", value="x" * 300)["note"])
        self.run_("set", name="title", value="GTA night")
        for name, value in (("made-for-kids", "off"), ("paid-promotion", "off"), ("altered-content", "off"), ("tags", "")):
            self.run_("set", name=name, value=value)

    def test_thumbnail(self):
        L = self.live
        good, bad = os.path.join(self.folder.name, "t.png"), os.path.join(self.folder.name, "bad.png")
        amd_ccs.QPixmap(amd_ccs.asset("CaptureStream.png")).scaled(64, 36).save(good)
        with open(bad, "w") as f:
            f.write("no picture")
        self.run_("set", name="thumbnail", value=good)
        self.assertEqual(L.details()["thumbnail"], good)
        self.assertIn(good, [s["value"] for s in self.run_("settings")["settings"]])
        for path in (bad, good + "x", self.folder.name):
            self.refused("set", name="thumbnail", value=path)
        self.assertEqual(L.details()["thumbnail"], good)
        self.run_("set", name="thumbnail", value="none")
        self.assertEqual(L.details()["thumbnail"], "")

    def test_translations(self):
        L = self.live
        self.run_("set", name="title-language", value="none")
        self.assertIn("title-language", self.refused("translate", lang="es", title="Noche"))
        self.run_("set", name="title-language", value="en")
        self.run_("translate", lang="ES", title="Noche", description="Hola")
        self.run_("translate", lang="es", title="Noche de GTA")                        # keeps the description
        self.assertEqual(L.details()["texts"], {"es": ["Noche de GTA", "Hola"]})
        for more in (dict(lang="xx", title="a"), dict(lang="en", title="a"), dict(lang="de"), dict(lang="de", title="x" * 101)):
            self.refused("translate", **more)
        self.run_("translate", lang="es", remove=True)
        self.assertEqual((L.details()["texts"], self.run_("translate")["texts"]), ({}, []))

    def test_apply_to_live_stream(self):
        L = self.live
        L._refresh()
        self.refused("apply", name="youtube")
        self.run_("live")
        sent = []
        L.yt.update_video = lambda i, title, desc, d, privacy: sent.append((title, privacy)) or []
        L.yt.set_dvr = lambda *_a: None
        self.run_("set", name="title", value="New title")
        self.assertTrue(self.done("apply", name="youtube")["good"])
        self.assertEqual(sent, [("New title", "private")])

        def broken(*_a):
            raise youtube_api.YouTubeError("no rewind")
        L.yt.set_dvr = broken
        j = self.done("apply", name="youtube")
        self.assertFalse(j["good"])
        self.assertIn("no rewind", j["message"])
        self.assertIn("ads", self.refused("ads", what="break"))
        self.run_("set", name="title", value="GTA night")

    def test_ads_only_for_channels_that_have_them(self):
        L = self.live
        L._refresh()
        self.refused("set", name="ads", value="low")
        self.addCleanup(setattr, L, "ads_ok", L.ads_ok)
        L.ads_ok = True
        self.assertEqual(self.run_("set", name="ads", value="low")["value"], "low")
        self.assertEqual(self.run_("set", name="ads", value="studio")["value"], "studio")
        self.refused("ads", what="break")                                              # not live
        self.run_("live")
        L.yt.ad_break = lambda i: None
        self.assertEqual(self.done("ads", what="break")["message"], "Ad break sent.")

    def test_scheduled_streams(self):
        from datetime import datetime, timedelta, timezone
        L = self.live
        L._refresh()
        have, gone = [], []
        start = datetime.now(timezone.utc) + timedelta(days=1)
        L.yt.upcoming = lambda: list(have)
        L.yt.delete_broadcast = lambda i: (gone.append(i), have.clear())
        when = start.astimezone().strftime("%Y-%m-%d %H:%M")
        for bad in ("tomorrow", "2020-01-01 10:00"):
            self.refused("schedule-add", when=bad)
        self.refused("schedule-add", when=when, hours=99)
        self.assertEqual(self.made, [])
        self.assertIn("PRIVATE", self.done("schedule-add", when=when, hours=2)["message"])
        self.run_("set", name="visibility", value="public")
        with mock.patch.object(live_panel.QMessageBox, "question", side_effect=AssertionError("a question on the screen")):
            self.assertIn("--yes", self.refused("schedule-add", when=when))
            self.assertEqual(len(self.made), 1)
            self.assertIn("PUBLIC", self.done("schedule-add", when=when, yes=True)["message"])
            self.run_("set", name="visibility", value="private")
            have.append({"id": "-abc", "title": "Friday", "start": start, "privacy": "public"})
            rows = self.done("schedule-list")["data"]
            self.assertEqual((rows[0]["id"], rows[0]["start"], rows[0]["next"]), ("-abc", when, False))
            self.refused("schedule-use", id="nothing")
            for _ in range(2):                                                         # twice must not take it back
                self.assertIn("Friday", self.run_("schedule-use", id="-abc")["message"])
            self.assertEqual(self.run_("status")["scheduled"], "Friday")
            self.assertIn("--yes", self.refused("live"))                               # a public one asks too
            self.run_("schedule-use", id="none")
            self.assertIsNone(L.planned)
            self.assertIn("--yes", self.refused("schedule-delete", id="-abc"))
            self.assertEqual(gone, [])
            self.done("schedule-delete", id="-abc", yes=True)
        self.assertEqual(gone, ["-abc"])

    def test_kick_category(self):
        k = self.live.kick
        self.refused("set", name="kick-category", value="GTA")                         # not signed in
        with mock.patch.object(type(k.api), "signed_in", True):
            k.api.categories = lambda _t: [(7, "Grand Theft Auto VI"), (8, "Grand Theft Auto V")]
            self.addCleanup(k.api.__dict__.pop, "categories", None)
            j = self.done("set", name="kick-category", value="grand theft auto vi")
            self.assertEqual((j["good"], j["message"], k.wanted()["category"]), (True, "kick-category = Grand Theft Auto VI", 7))
            j = self.done("set", name="kick-category", value="Grand")
            self.assertFalse(j["good"])
            self.assertIn("Grand Theft Auto V", j["message"])
            self.assertEqual(k.wanted()["category"], 7)
            self.run_("set", name="kick-category", value="none")
            self.assertEqual(k.wanted()["category"], 0)
            self.assertEqual({s["name"]: s["value"] for s in self.run_("settings")["settings"]}["kick-category"], "none")

    def test_one_job_at_a_time(self):
        self.live._bg = lambda _fn, done: self.live._followed(done)                    # never answers
        self.run_("schedule-list")
        self.assertTrue(self.run_("job")["running"])
        self.refused("schedule-list")

    def test_page_needs_the_sign_in(self):
        self.live.yt.refresh_token = ""
        for do, more in (("translate", {"lang": "es", "title": "x"}), ("schedule-list", {}), ("playlists", {}),
                         ("set", {"name": "thumbnail", "value": "none"}), ("set", {"name": "made-for-kids", "value": "on"})):
            self.refused(do, **more)

    def test_program_reads_its_arguments(self):
        asked = []

        def ask(do, **more):
            asked.append((do, more))
            return {"ok": True, "value": more.get("value"), "message": "", "running": False, "good": True, "data": []}
        path = os.path.join(self.folder.name, "d.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("line 1\nline 2\n")
        with mock.patch.object(cli, "ask", ask), mock.patch("builtins.print"):
            self.assertEqual(cli.main(["set", "description", "--file", path]), 0)
            self.assertEqual(asked[-1][1]["value"], "line 1\nline 2")
            cli.main(["set", "thumbnail", "pic.png"])
            self.assertEqual(asked[-1][1]["value"], os.path.abspath("pic.png"))        # this folder, not the app's
            self.assertEqual(cli.main(["set", "title"]), 1)
            cli.main(["schedule", "delete", "-abcdefghij", "--yes"])
            self.assertEqual(asked[-1], ("schedule-delete", {"id": "-abcdefghij", "yes": True}))

    def test_unknown_commands(self):
        for do in ("", "nothing", "__init__"):
            self.assertRaises(command_link.Refused, self.run_, do)

    def test_through_the_pipe(self):
        import threading
        got = []

        def client():
            for do, more in (("status", {}), ("scene", {"name": "nothing"})):
                try:
                    got.append(cli.ask(do, wait=8, **more))
                except cli.Failed as e:
                    got.append(str(e))
        with mock.patch.object(cli, "PIPE", self.link.server.serverName()):
            t = threading.Thread(target=client)
            t.start()
            while t.is_alive():
                app.processEvents()
        self.assertEqual(got[0]["state"], "offline")
        self.assertIn("No such scene", got[1])
        self.assertIn("OFFLINE", cli.report(got[0]))

    def test_app_not_open(self):
        with mock.patch.object(cli, "PIPE", "CaptureStream.nobody"):
            self.assertRaises(cli.NotRunning, cli.ask, "status")


class KickAccount(unittest.TestCase):
    def test_addresses(self):
        ok = kick_api.ingest
        for server in ("rtmps://a.b.net", "a.b.net", "rtmps://a.b.net:443/app", " rtmps://a.b.net/app/ "):
            self.assertEqual(ok(server, " key "), "rtmps://a.b.net:443/app/key")
        for server, key in (("https://a.b.net", "k"), ("", "k"), ("rtmps://a.b", ""), ("rtmps://a.b", "a b"), ("rtmps://a:x/app", "k")):
            self.assertRaises(youtube_api.YouTubeError, ok, server, key)

    def test_new_refresh_token_is_kept(self):
        kept, asked = [], []
        k = kick_api.Kick("id", "sec", "old", kept.append)

        def send(req):
            asked.append(req)
            return {"access_token": "a", "refresh_token": "new", "expires_in": ""}
        with mock.patch.object(k, "_send", side_effect=send):
            self.assertEqual((k._token(), k._token()), ("a", "a"))
        self.assertEqual((kept, len(asked)), (["new"], 1))

    def test_ended_sign_in_is_forgotten(self):
        kept = []
        k = kick_api.Kick("id", "sec", "old", kept.append)
        with mock.patch.object(k, "_send", side_effect=youtube_api.YouTubeError("x (invalid_grant)", 401)):
            self.assertRaises(youtube_api.YouTubeError, k._token)
        self.assertEqual((kept, k.signed_in), ([""], False))

    def test_browser_answer(self):
        import threading
        import urllib.request
        seen = []

        def browser(url):
            seen.append(url)
            base, state = url.split("|")
            for q in ("?code=bad&state=wrong", f"?code=good&state={state}"):       # a stranger's answer is ignored
                threading.Thread(target=lambda q=q: urllib.request.urlopen(base + "/callback" + q, timeout=5).read()).start()
        code, _ = youtube_api.browser_answer(browser, lambda redirect, state: f"{redirect}|{state}", threading.Event(), timeout=10)
        self.assertEqual(code, "good")


class Encoder(unittest.TestCase):
    def test_both_streams_are_timed_together(self):
        with mock.patch.object(stream_core.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="frame=240\n")
            self.assertGreater(stream_core.measure_encoder("ffmpeg", "hevc_amf", "quality", 1920, 1080, 60, also=[(720, 1280, 30, "")]), 0)
        cmd = run.call_args[0][0]
        self.assertEqual((cmd.count("lavfi"), cmd.count("hevc_amf"), cmd.count("null")), (2, 2, 2))
        self.assertIn("testsrc2=s=720x1280:r=30,format=nv12", cmd)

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


class YouTubeDetails(unittest.TestCase):
    def setUp(self):
        self.yt, self.sent, self.refuse = youtube_api.YouTube("c", "s", "r"), [], ""

        def call(method, path, params=None, body=None):
            self.sent.append((method, path, params, body))
            if self.refuse and body and self.refuse in body:
                raise youtube_api.YouTubeError("no", 403)
            return {"items": [{"status": {"embeddable": True, "license": "creativeCommon", "publicStatsViewable": False,
                                          "uploadStatus": "x"}}]} if method == "GET" else {}
        self.yt._call = call

    def test_one_request_with_everything(self):
        d = dict(category="20", tags=["a b"], title_lang="en", audio_lang="hi", embed=False, altered=True, paid=True, brand="@x",
                 date="2026-12-24", texts={"en": ["T", ""], "es": ["Hola <b>", "d"]})
        self.assertEqual(self.yt.update_video("v", "T", "D", d, "private"), [])
        (_m, _p, params, body), = self.sent
        self.assertEqual(set(params["part"].split(",")), set(body) - {"id"})
        self.assertEqual(body["localizations"], {"es": {"title": "Hola b", "description": "d"}})
        self.assertEqual((body["status"]["embeddable"], body["status"]["containsSyntheticMedia"], body["snippet"]["tags"]),
                         (False, True, ["a b"]))

    def test_one_refused_part_keeps_the_others(self):
        self.refuse = "brandPartner"
        got = self.yt.update_video("v", "T", "D", dict(paid=True, brand="@x"), "private")
        self.assertEqual(got, ["Brand not set: no"])
        self.assertIn("snippet", self.sent[1][3])

    def test_visibility_changes_nothing_else(self):
        self.yt.set_privacy("v", "unlisted")
        self.assertEqual(self.sent[-1][3]["status"], {"embeddable": True, "license": "creativeCommon",
                                                      "publicStatsViewable": False, "privacyStatus": "unlisted"})

    def test_tags_and_ads(self):
        tags, used = youtube_api.tags_from(",".join(f"tag number {i}" for i in range(100)))
        self.assertLessEqual(used, 500)
        self.assertEqual(used, len(",".join(f'"{t}"' for t in tags)))
        self.yt.set_ads("v", "18")
        self.assertEqual(self.sent[-1][3]["monetizationDetails"]["cuepointSchedule"]["creatorCuepointConfig"]["repeatIntervalSecs"], 1080)
        self.assertIs(self.yt.can_show_ads(), False)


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


class KeyFirst(unittest.TestCase):
    def test_stream_key_is_above_the_sign_in(self):
        import live_panel
        with open(live_panel.__file__, encoding="utf-8") as f:
            classic = f.read()
        self.assertLess(classic.index("b.addLayout(keys)"), classic.index("b.addLayout(acc)"))
        with open(os.path.join(ROOT, "ui_pages.py"), encoding="utf-8") as f:
            new = f.read()
        self.assertLess(new.index("c.body.addWidget(self.row_key)"), new.index("h.addWidget(L.btn_sign)"))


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
