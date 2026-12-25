# SPDX-License-Identifier: GPL-3.0-only
"""The 'Go live' panel: YouTube account (and Kick, see kick_panel.py), stream settings, bitrate, one button, live figures.

Two ways to connect:
  * Stream key pasted from YouTube Studio, the main way: no sign-in and no limit on users. The visibility is then
    whatever is set in YouTube Studio for that stream.
  * YouTube account (Google sign-in in the browser), optional: the app creates the broadcast itself with the chosen
    visibility (private / unlisted / public), so a test stream never shows on the channel.
"""
import atexit
import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import webbrowser

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QSizePolicy, QWidget)

import secret_store
from dashboard import Dashboard, YouTubePanel, details_from, for_portrait, pairs
from scene_editor import FILES, SceneEditor
from scenes import (SCENES, TITLED, countdown_place, load_scene, missing_file, moving_file, own_logo,
                    plate_columns, render_scene, save_scene, scene_name, shows_game_logo,
                    text_layer)
from stream_core import NO_WINDOW, band, crop_box, layout
from gpus import label, list_gpus
from kick_panel import KickBox
from stream_engine import (ENCODER_LABEL, YOUTUBE_INGEST, StreamEngine, find_ffmpeg, output_mode, pick_encoder,
                           stills_bytes)
from theme import CYAN, GREEN, RED
from youtube_api import (STREAM_TITLE_2, YouTube, YouTubeError, builtin_client, clean, read_client_file,
                         title_room)

VISIBILITY = (("private", "PRIVATE · only you"), ("unlisted", "UNLISTED · anyone with the link"),
              ("public", "PUBLIC · on your channel"))
BITRATES = (3000, 4500, 6000, 9000, 12000, 16000, 20000)
RATE_CONTROL = (("cbr", "Constant (CBR) · recommended"), ("vbr", "Variable (VBR)"))
BEST_KBPS = 12000                              # what YouTube advises at 1080p60
CODECS = (("", "Automatic · H.265 if it keeps up"), ("hevc", "H.265 (HEVC)"),
          ("h264", "H.264 (AVC) · plays everywhere"))
AUDIO_BITRATES = (96, 128, 160, 192, 256, 320)
SHAPE_CHOICES = (("wide", "Landscape 16:9"), ("square", "Square 1:1"), ("vertical", "Vertical 9:16"))
PORTRAIT_WIDTHS = (720, 1080)                 # the portrait stream of Dual output: 720x1280, 1080x1920
COVERS = ((100, "100% · fills the screen, sides cut off most"), (85, "85%"), (80, "80%"),
          (75, "75% · recommended"), (70, "70%"), (65, "65%"), (60, "60%"), (50, "50%"),
          (0, "Whole game · nothing cut off, small"))
BACKS = (("blur", "Blurred game"), ("black", "Black"))
PORTRAIT_KBPS = 6000                          # what YouTube advises for 720p
OUT_HEIGHTS = (1440, 1080, 720, 480)          # 0 = same as the capture
OUT_FPS = (60, 50, 48, 30, 24)                # 0 = same as the capture
LOGO_POS = (("off", "Off"), ("tl", "Top left"), ("tr", "Top right"), ("bl", "Bottom left"), ("br", "Bottom right"))
LOGO_SIZES = (5, 8, 10, 12, 15, 20)           # % of the picture height
LOGO_OPACITY = (100, 80, 60, 40)
# seconds viewers are behind, by the latency setting, with a little to spare (YouTube itself waits about a minute)
HOLD = {"normal": 30, "low": 15, "ultraLow": 8}
IMAGES = "Images (*.png *.jpg *.jpeg *.bmp *.webp)"
STUDIO_URL = "https://studio.youtube.com/channel/UC/livestreaming"
ACCENT = "#ED1C24"


class LogoPreview(QWidget):
    """How the stream will look with the logo: the latest captured picture with the logo laid over it by the
    same rules the encoder uses (stream_core.logo_filter), so what is shown here is what viewers get.

    Off unless the user ticks it, and never while live: then it has no timer and takes no pictures. When on,
    the game picture is taken once a second, and only while the preview can really be seen."""

    def __init__(self, panel, shape="wide"):
        super().__init__()
        self.panel, self.shape = panel, shape
        self._frame = None                   # QImage of the latest captured picture
        self._logo = (None, None)            # (path + date, QImage)
        if shape == "wide":
            self.setMinimumSize(240, 135)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        else:
            self.setMinimumSize(76, 135)
        self.setToolTip("What viewers will see. The game picture is refreshed once a second.")
        self._timer = QTimer(self, interval=1000, timeout=self._grab)
        for c in (panel.cmb_logo, panel.cmb_lsize, panel.cmb_lop):
            c.currentIndexChanged.connect(self.update)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return w * 9 // 16 if self.shape == "wide" else w * 16 // 9

    def sizeHint(self):
        return QSize(480, 270)

    def showEvent(self, e):
        self._grab()
        self._timer.start()

    def hideEvent(self, e):
        self._timer.stop()
        self._frame, self._logo = None, (None, None)     # nothing is kept while it is not shown

    def _grab(self):
        if self.window().isMinimized() or (self._frame is not None and self.visibleRegion().isEmpty()):
            return                           # minimised or scrolled out of view
        f = getattr(self.panel.win, "last_frame", None)
        img = f.toImage() if f is not None and f.isValid() else None
        self._frame = img if img is not None and not img.isNull() else None
        self.update()

    def _logo_image(self, path):
        try:
            key = f"{path}|{os.path.getmtime(path)}"
        except OSError:
            return None
        if self._logo[0] != key:
            img = QImage(path)
            self._logo = (key, None if img.isNull() else img)
        return self._logo[1]

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        fw, fh = (self._frame.width(), self._frame.height()) if self._frame is not None else self.panel._capture_mode()[:2]
        shape = self.panel._portrait_shape() if self.shape == "vertical" else self.shape
        whole = crop_box(fw, fh, self.shape)
        fw, fh, fx, fy = crop_box(fw, fh, shape)
        scale = min(self.width() / whole[0], self.height() / whole[1])
        full = QRectF((self.width() - whole[0] * scale) / 2, (self.height() - whole[1] * scale) / 2,
                      whole[0] * scale, whole[1] * scale)
        scale = min(full.width() / fw, full.height() / fh)
        area = QRectF(full.center().x() - fw * scale / 2, full.center().y() - fh * scale / 2, fw * scale, fh * scale)
        p.fillRect(self.rect(), QColor(0, 0, 0, 90))
        if area.height() < full.height() - 1:        # what is above and below the game
            p.fillRect(full, Qt.black)
            if self._frame is not None and layout(shape)[2] == "blur":
                p.setOpacity(0.55)
                p.drawImage(full, self._frame.copy(whole[2], whole[3], whole[0], whole[1]).scaled(
                    9, 16, Qt.IgnoreAspectRatio, Qt.SmoothTransformation))
                p.setOpacity(1.0)
        if self._frame is not None:
            p.drawImage(area, self._frame, QRectF(fx, fy, fw, fh))
        else:
            p.fillRect(area, QColor(24, 24, 28))
            p.setPen(QColor(255, 255, 255, 150))
            p.drawText(area, Qt.AlignCenter | Qt.TextWordWrap,
                       "No game picture yet.\nOpen the Render Screen to see your game here."
                       if self.shape == "wide" else "Portrait")
        pos = "off" if self.panel.chk_direct.isChecked() else self.panel.cmb_logo.currentData()
        path = str(self.panel.s.value("live_logo_path", "") or "")
        logo = self._logo_image(path) if pos != "off" else None
        if logo is not None:
            lh = max(16, int(fh * int(self.panel.cmb_lsize.currentData()) / 100 / 2) * 2)     # as logo_filter
            lw = max(2, round(logo.width() * lh / logo.height() / 2) * 2)                      # scale=-2:lh
            m = max(2, int(fh * 0.03))
            if lw > fw - 2 * m:
                lw, lh = fw - 2 * m, lh * (fw - 2 * m) / lw
            x = m if pos in ("tl", "bl") else fw - lw - m
            y = m if pos in ("tl", "tr") else fh - lh - m
            p.setOpacity(max(0.05, min(1.0, int(self.panel.cmb_lop.currentData()) / 100)))
            p.drawImage(QRectF(area.x() + x * scale, area.y() + y * scale, lw * scale, lh * scale), logo)
            p.setOpacity(1.0)
        elif pos != "off":
            p.setPen(QColor(255, 255, 255, 170))
            p.drawText(area.adjusted(8, 8, -8, -8), Qt.AlignBottom | Qt.AlignHCenter,
                       "The logo image could not be opened. Choose it again with Image…")
        p.setPen(QPen(QColor(255, 255, 255, 40), 1))
        p.drawRect(full.adjusted(0, 0, -1, -1))


def in_strip(image, w, h, x):
    """A picture made for the middle strip of the capture, put at its place in a full-size one."""
    if image is None or image.width() == w:
        return image
    full = QImage(w, h, QImage.Format_RGBA8888)
    full.fill(Qt.black)
    p = QPainter(full)
    p.drawImage(x, 0, image)
    p.end()
    return full


class LiveController(QObject):
    _back = Signal(object, object)          # (callback, result) handed from a worker thread to the GUI

    def __init__(self, win, panel):
        super().__init__(win)
        self.win = win
        self.s = win.settings
        self.engine = StreamEngine(self)
        self.engine2 = StreamEngine(self)    # Dual output's portrait stream: a process of its own, so that when
        # it fails the main stream goes on. It only ever runs beside the main stream, and never records.
        self.engine3 = StreamEngine(self)    # Kick's stream when it runs beside YouTube's: the same rules
        self.sides = (self.engine2, self.engine3)
        self.broadcast = None                # the YouTube broadcast this app created, while live
        self.broadcast2 = None               # the same for the portrait stream
        self._two = []                       # the side streams still running when the end was asked for
        self._pline = ""                     # how the portrait stream is doing
        self._watch2 = ""                    # its viewers
        self._kline = ""                     # how Kick's stream beside YouTube's is doing
        self._ending, self._why = False, ""
        self._closing = []                   # the broadcasts to close once their viewers have seen everything
        self._close_at = None                # when that is
        self._hold = HOLD["normal"]
        self._busy = False
        self._signing = False
        self._channel = ""
        self._stills = {}                    # scene pictures already converted, by what they show
        self.planned = None                  # a scheduled broadcast chosen for the next Go Live
        self.yt_line = ""                    # what YouTube last said about the live stream
        self.panel = None                    # the YouTube page (YouTubePanel), made when first needed
        self.dash = None                     # the classic design's window around it
        self.ads_ok = None                   # may this channel show ads on its streams? None: not known (yet)
        self._long_title = ("", "")          # (the whole title, what Dual output left of it)
        self._layers = os.path.join(tempfile.gettempdir(), f"CaptureStream_scenes_{os.getpid()}")
        atexit.register(shutil.rmtree, self._layers, ignore_errors=True)
        self.editor = None                   # the scene editor window
        self._count_end = None               # (scene, minutes, clock time its countdown ends)
        self._back.connect(lambda cb, res: cb(res))

        cid, sec = "", ""
        try:
            saved = json.loads(secret_store.load(self.s, "yt_client") or "{}")
            cid, sec = saved.get("id", ""), saved.get("secret", "")
        except ValueError:
            pass
        refresh = secret_store.load(self.s, "yt_refresh")
        bid, bsec = builtin_client()
        if bid:                              # a release build signs in through CaptureStream's own Google client
            if cid and cid != bid:           # an older version used the user's own project: its sign-in ends here
                secret_store.save(self.s, "yt_client", "")
                secret_store.save(self.s, "yt_refresh", "")
                refresh = ""
            cid, sec = bid, bsec
        self.yt = YouTube(cid, sec, refresh,
                          on_refresh_token=lambda t: self._back.emit(self._store_token, t))
        self._answer = None                  # a command's own answer to "in public?" (see answering)
        self._follow = None                  # told how the next background job ended (see following)
        self.kick = KickBox(self)
        self._build(panel)
        self.engine.stateChanged.connect(self._on_state)
        self.engine.statsChanged.connect(self._on_stats)
        self.engine.failed.connect(self._on_failed)
        self.engine.mediaFailed.connect(lambda p: self._note(f"Cannot play {os.path.basename(p)} in the scene."))
        self.engine2.stateChanged.connect(self._on_state2)
        self.engine2.statsChanged.connect(self._on_stats2)
        self.engine2.failed.connect(self._on_failed2)
        self.engine3.stateChanged.connect(self._on_state3)
        self.engine3.statsChanged.connect(self._on_stats3)
        self.engine3.failed.connect(self._on_failed3)
        self._fit_title()
        self.poll = QTimer(self, interval=30000, timeout=self._poll_youtube)
        self.clock = QTimer(self, interval=1000, timeout=self._tick)
        self._wait = QTimer(self, interval=500, timeout=self._wait_for_viewers)
        self._refresh()
        if self.yt.signed_in:
            self._bg(self.yt.channel_name, self._got_channel)
            self._check_ads()
        self.kick.start()

    # ------------------------------------------------ UI
    def _build(self, p):
        b = p.body
        self.lbl_state = QLabel("OFFLINE", objectName="statValue")
        b.addWidget(self.lbl_state)

        to = QHBoxLayout()
        to.addWidget(QLabel("Stream to", objectName="muted"))
        to.addWidget(self.kick.cmb_dest, 1)
        b.addLayout(to)
        keys = QHBoxLayout()                 # the stream key comes first; signing in is the optional extra below it
        self.lbl_key = QLabel("Stream key", objectName="muted")
        self.edt_key = QLineEdit(secret_store.load(self.s, "live_key"))
        self.edt_key.setEchoMode(QLineEdit.Password)
        self.edt_key.setPlaceholderText("Paste your stream key from YouTube Studio")
        self.edt_key.editingFinished.connect(lambda: secret_store.save(self.s, "live_key", self.edt_key.text().strip()))
        self.btn_key = QPushButton("Get key", objectName="pill")
        self.btn_key.setToolTip("Opens YouTube Studio in your browser. Copy the stream key there and paste it here.")
        self.btn_key.clicked.connect(lambda: webbrowser.open(STUDIO_URL))
        keys.addWidget(self.lbl_key)
        keys.addWidget(self.edt_key, 1)
        keys.addWidget(self.btn_key)
        b.addLayout(keys)
        acc = QHBoxLayout()
        self.lbl_account = QLabel("", objectName="muted")
        self.lbl_account.setWordWrap(True)
        self.btn_sign = QPushButton("Sign in with Google")
        self.btn_sign.clicked.connect(self._sign_clicked)
        acc.addWidget(self.lbl_account, 1)
        acc.addWidget(self.btn_sign)
        b.addLayout(acc)
        self.btn_setup = QPushButton("Set up Google sign-in…")    # only in builds without CaptureStream's client
        self.btn_setup.setToolTip("Load the OAuth client file from your own Google Cloud project (see README). "
                                  "Needed once, before the first sign-in.")
        self.btn_setup.clicked.connect(self._load_client)
        b.addWidget(self.btn_setup)

        g = QGridLayout()
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        self.edt_title = QLineEdit(str(self.s.value("live_title", "Live gameplay")))
        self.edt_title.setPlaceholderText("What viewers read first")
        self.edt_title.textChanged.connect(self._title_changed)
        self.cmb_vis = QComboBox()
        for key, text in VISIBILITY:
            self.cmb_vis.addItem(text, key)
        self.cmb_vis.setCurrentIndex(max(0, self.cmb_vis.findData(self.s.value("live_privacy", "private"))))
        self.cmb_vis.currentIndexChanged.connect(self._vis_changed)
        self.cmb_kbps = QComboBox()
        for k in BITRATES:
            self.cmb_kbps.addItem(f"{k / 1000:g} Mbps" + (" · recommended" if k == BEST_KBPS else ""), k)
        self.cmb_kbps.setCurrentIndex(max(0, self.cmb_kbps.findData(int(self.s.value("live_kbps", 12000)))))
        self.cmb_kbps.setToolTip("Video bitrate. Higher looks cleaner in fast motion but needs about 1.5x this "
                                 "much upload speed.")
        self.cmb_codec = QComboBox()
        for key, text in CODECS:
            self.cmb_codec.addItem(text, key)
        self.cmb_codec.setCurrentIndex(max(0, self.cmb_codec.findData(str(self.s.value("live_codec", "") or ""))))
        self.cmb_codec.setToolTip("The video format of the stream and the recordings.\nH.265 usually looks better at the same bitrate, "
                                  "and older AMD cards encode it faster.\nH.264 can be opened by every player and editor, but "
                                  "usually needs more bitrate for the same picture.\nYouTube converts either one for its viewers.")
        self.cmb_gpu = QComboBox()
        self.cmb_gpu.addItem("Automatic · dedicated card first", "")
        for c in list_gpus():
            self.cmb_gpu.addItem(label(c), c["id"])
        self.cmb_gpu.setCurrentIndex(max(0, self.cmb_gpu.findData(str(self.s.value("live_gpu", "") or ""))))
        self.cmb_gpu.setToolTip("The graphics card that encodes the stream and the recordings. Each card is timed "
                                "once before it is used; Test encoder times it again.")
        self.cmb_rc = QComboBox()
        for key, text in RATE_CONTROL:
            self.cmb_rc.addItem(text, key)
        self.cmb_rc.setCurrentIndex(max(0, self.cmb_rc.findData(str(self.s.value("live_rc", "cbr")))))
        self.cmb_rc.setToolTip("Constant: the same amount of data every second. Steadiest for live streams, and what "
                               "YouTube advises.\nVariable: less data for quiet pictures, up to 1.5x the video bitrate "
                               "for busy ones. Good for recordings; the upload must have room for the peaks.")
        self.cmb_shape = QComboBox()
        for key, text in SHAPE_CHOICES:
            self.cmb_shape.addItem(text, key)
        self.cmb_shape.setCurrentIndex(max(0, self.cmb_shape.findData(str(self.s.value("live_shape", "wide")))))
        self.cmb_shape.setToolTip("Landscape sends the whole picture. Square and Vertical send only its middle "
                                  "(the sides are cut off), for viewers watching on phones.\nThe recording made "
                                  "while live has the same shape.")
        self.cmb_out = QComboBox()
        self.cmb_out.addItem("Same as capture", 0)
        for h in OUT_HEIGHTS:
            self.cmb_out.addItem(f"{h}p", h)
        self.cmb_out.setCurrentIndex(max(0, self.cmb_out.findData(int(self.s.value("live_out_h", 0)))))
        self.cmb_out.setToolTip("Picture size sent to YouTube, by its short side (1080p vertical is 1080x1920). "
                                "Smaller needs less bitrate and less GPU; larger than the capture adds no detail.")
        self.cmb_ofps = QComboBox()
        self.cmb_ofps.addItem("Same as capture", 0)
        for f in OUT_FPS:
            self.cmb_ofps.addItem(f"{f} fps", f)
        self.cmb_ofps.setCurrentIndex(max(0, self.cmb_ofps.findData(int(self.s.value("live_out_fps", 0)))))
        self.cmb_ofps.setToolTip("Frame rate sent to YouTube. It is never raised above the capture's. "
                                 "Rates that do not divide the capture rate evenly (48 from 60) look less smooth.")
        self.cmb_akbps = QComboBox()
        for k in AUDIO_BITRATES:
            self.cmb_akbps.addItem(f"{k} kbps", k)
        self.cmb_akbps.setCurrentIndex(max(0, self.cmb_akbps.findData(int(self.s.value("live_akbps", 160)))))
        self.cmb_akbps.setToolTip("Sound quality (AAC, stereo, 48 kHz).")
        for c, name in ((self.cmb_shape, "live_shape"), (self.cmb_out, "live_out_h"), (self.cmb_ofps, "live_out_fps"),
                        (self.cmb_akbps, "live_akbps"), (self.cmb_kbps, "live_kbps"), (self.cmb_rc, "live_rc"),
                        (self.cmb_gpu, "live_gpu"), (self.cmb_codec, "live_codec")):
            c.currentIndexChanged.connect(lambda _i, c=c, name=name: (self.s.setValue(name, c.currentData()),
                                                                      self._refresh()))
        # dual output: the portrait stream sent beside the normal one
        self.chk_dual = QCheckBox("Also send a portrait stream")
        self.chk_dual.setToolTip("Go Live starts two streams at once: the whole picture in landscape, and its middle in "
                                 "portrait (9:16) for phones.\nBoth start and end together. Recordings are of the landscape one.")
        self.chk_dual.setChecked(str(self.s.value("live_dual", "false")).lower() == "true")
        self.cmb_pout = QComboBox()
        for v in PORTRAIT_WIDTHS:
            self.cmb_pout.addItem(f"{v}x{v * 16 // 9}", v)
        self.cmb_pout.setCurrentIndex(max(0, self.cmb_pout.findData(int(self.s.value("live_pout", PORTRAIT_WIDTHS[0])))))
        self.cmb_pout.setToolTip("Size of the portrait picture. From a 1080p capture 720x1280 holds nearly all of the detail, "
                                 "and it needs less upload and GPU time than 1080x1920.")
        self.cmb_cover = QComboBox()
        for key, text in COVERS:
            self.cmb_cover.addItem(text, key)
        old = "100" if str(self.s.value("live_shape", "wide")) == "vertical" else "75"      # as 2.2.2 sent it
        self.cmb_cover.setCurrentIndex(max(0, self.cmb_cover.findData(int(self.s.value("live_cover", old)))))
        self.cmb_cover.setToolTip("How much of the portrait picture the game fills, in its middle. Less height shows more of the "
                                  "game's width.\nTick Preview both streams to compare.")
        self.cmb_back = QComboBox()
        for key, text in BACKS:
            self.cmb_back.addItem(text, key)
        self.cmb_back.setCurrentIndex(max(0, self.cmb_back.findData(str(self.s.value("live_back", "blur")))))
        self.cmb_back.setToolTip("What is above and below the game when it does not fill the portrait picture.")
        self.cmb_pfps = QComboBox()
        self.cmb_pfps.addItem("Same as capture", 0)
        for f in OUT_FPS:
            self.cmb_pfps.addItem(f"{f} fps", f)
        self.cmb_pfps.setCurrentIndex(max(0, self.cmb_pfps.findData(int(self.s.value("live_pfps", 0)))))
        self.cmb_pfps.setToolTip("Frame rate of the portrait stream. Half the capture's (30 from 60) saves GPU time.")
        self.cmb_pkbps = QComboBox()
        for k in BITRATES:
            self.cmb_pkbps.addItem(f"{k / 1000:g} Mbps" + (" · recommended" if k == PORTRAIT_KBPS else ""), k)
        self.cmb_pkbps.setCurrentIndex(max(0, self.cmb_pkbps.findData(int(self.s.value("live_pkbps", PORTRAIT_KBPS)))))
        self.cmb_pkbps.setToolTip("Video bitrate of the portrait stream. It comes on top of the landscape stream's.")
        for c, name in ((self.cmb_pout, "live_pout"), (self.cmb_pfps, "live_pfps"), (self.cmb_pkbps, "live_pkbps"),
                        (self.cmb_cover, "live_cover"), (self.cmb_back, "live_back")):
            c.currentIndexChanged.connect(lambda _i, c=c, name=name: (self.s.setValue(name, c.currentData()),
                                                                      self._refresh()))
        self.edt_pkey = QLineEdit(secret_store.load(self.s, "live_key2"))
        self.edt_pkey.setEchoMode(QLineEdit.Password)
        self.edt_pkey.setPlaceholderText("A second stream key, for the portrait stream")
        self.edt_pkey.setToolTip("Two streams at once need two different keys, each with its own stream in YouTube Studio.")
        self.edt_pkey.editingFinished.connect(lambda: secret_store.save(self.s, "live_key2", self.edt_pkey.text().strip()))
        self.lbl_dual = QLabel("", objectName="small")
        self.lbl_dual.setWordWrap(True)
        # logo over the picture
        self.cmb_logo = QComboBox()
        for key, text in LOGO_POS:
            self.cmb_logo.addItem(text, key)
        self.cmb_logo.setCurrentIndex(max(0, self.cmb_logo.findData(self.s.value("live_logo_pos", "off"))))
        self.cmb_logo.setToolTip("Draw your logo over the stream picture (viewers only; not on the Render Screen).")
        self.cmb_logo.currentIndexChanged.connect(self._logo_changed)
        self.btn_logo = QPushButton("Image…", objectName="pill")
        self.btn_logo.clicked.connect(lambda: self._choose("live_logo_path", "Logo image (PNG with transparency works best)"))
        self.cmb_lsize = QComboBox()
        for v in LOGO_SIZES:
            self.cmb_lsize.addItem(f"{v}% tall", v)
        self.cmb_lsize.setCurrentIndex(max(0, self.cmb_lsize.findData(int(self.s.value("live_logo_size", 10)))))
        self.cmb_lop = QComboBox()
        for v in LOGO_OPACITY:
            self.cmb_lop.addItem(f"{v}% solid", v)
        self.cmb_lop.setCurrentIndex(max(0, self.cmb_lop.findData(int(self.s.value("live_logo_op", 100)))))
        for c, name in ((self.cmb_lsize, "live_logo_size"), (self.cmb_lop, "live_logo_op")):
            c.currentIndexChanged.connect(lambda _i, c=c, name=name: self.s.setValue(name, c.currentData()))
        # waiting scenes
        self.cmb_scene = QComboBox()
        for key, text in SCENES:
            self.cmb_scene.addItem(text, key)
        self.cmb_scene.setToolTip("What the viewers see. A waiting scene replaces the game picture on the stream; "
                                  "you still see the game on the Render Screen. Can be switched while live.")
        self.cmb_scene.currentIndexChanged.connect(self._scene_changed)
        self.btn_scene_edit = QPushButton("Edit…", objectName="pill")
        self.btn_scene_edit.setToolTip("Title, colours, background picture, music, countdown and video of each scene.")
        self.btn_scene_edit.clicked.connect(self._open_editor)
        self.chk_mute = QCheckBox("Mute game sound during a scene")
        self.chk_mute.setChecked(str(self.s.value("live_scene_mute", "true")).lower() != "false")
        self.chk_mute.toggled.connect(lambda on: (self.s.setValue("live_scene_mute", on), self._apply_scene()))
        self.lbl_next = QLabel("", objectName="small")          # what Go Live will create: its title and who sees it
        self.lbl_next.setWordWrap(True)
        for r, (name, w) in enumerate((("Shape", self.cmb_shape), ("Resolution", self.cmb_out), ("Frame rate", self.cmb_ofps),
                                       ("Video format", self.cmb_codec), ("Video bitrate", self.cmb_kbps), ("Bitrate mode", self.cmb_rc),
                                       ("Audio bitrate", self.cmb_akbps), ("Encoding GPU", self.cmb_gpu)), start=2):
            g.addWidget(QLabel(name, objectName="muted"), r, 0)
            g.addWidget(w, r, 1)
        def pair(a, b2):
            h = QHBoxLayout()
            h.setSpacing(6)
            h.addWidget(a, 1)
            h.addWidget(b2)
            return h
        self._dual_rows = {}                 # Classic design: label of each row, to hide with it
        g.addWidget(self.chk_dual, 10, 1)
        for r, (name, w) in enumerate((("Portrait scale", self.cmb_cover), ("Empty space", self.cmb_back), ("Portrait size", self.cmb_pout),
                                       ("Portrait fps", self.cmb_pfps), ("Portrait bitrate", self.cmb_pkbps),
                                       ("Portrait key", self.edt_pkey)), start=11):
            self._dual_rows[w] = QLabel(name, objectName="muted")
            g.addWidget(self._dual_rows[w], r, 0)
            g.addWidget(w, r, 1)
        g.addWidget(self.lbl_dual, 17, 0, 1, 2)
        self.chk_direct = QCheckBox("Direct stream (core source only)")
        self.chk_direct.setToolTip("Send the captured picture straight to the encoder, exactly as it comes from "
                                   "the capture device: no logo, no waiting scenes. Untick to show those extras.")
        self.chk_direct.setChecked(str(self.s.value("live_direct", "true")).lower() != "false")
        self.chk_direct.toggled.connect(self._direct_changed)
        g.addWidget(self.chk_direct, 20, 1)
        self._extras = [self.cmb_logo, self.btn_logo, self.cmb_lsize, self.cmb_lop, self.cmb_scene,
                        self.btn_scene_edit, self.chk_mute]
        for r, (name, lay) in enumerate((("Logo", pair(self.cmb_logo, self.btn_logo)),
                                         ("Logo size", pair(self.cmb_lsize, self.cmb_lop)),
                                         ("Scene", pair(self.cmb_scene, self.btn_scene_edit))), start=21):
            lab = QLabel(name, objectName="muted")
            self._extras.append(lab)
            g.addWidget(lab, r, 0)
            g.addLayout(lay, r, 1)
        g.addWidget(self.chk_mute, 24, 1)
        self.logo_preview = LogoPreview(self)          # what the stream will look like with the logo
        self.chk_preview = QCheckBox("Show logo preview")
        self.chk_preview.setToolTip("Shows the logo over a still of your game, refreshed once a second. Uses a little "
                                    "extra power, so it is off until you tick it, and always off while live or recording.")
        self.chk_preview.setChecked(str(self.s.value("live_preview", "false")).lower() == "true")
        self.chk_preview.toggled.connect(lambda on: (self.s.setValue("live_preview", "true" if on else "false"),
                                                     self.show_preview()))
        self._extras.append(self.chk_preview)
        g.addWidget(self.chk_preview, 25, 1)
        g.addWidget(self.logo_preview, 26, 0, 1, 2)
        self.chk_dprev = QCheckBox("Preview both streams")
        self.chk_dprev.setToolTip("Shows a still of each stream side by side, refreshed once a second. Off while live or "
                                  "recording, to save power.")
        self.chk_dprev.setChecked(str(self.s.value("live_dprev", "false")).lower() == "true")
        self.chk_dprev.toggled.connect(lambda on: (self.s.setValue("live_dprev", "true" if on else "false"),
                                                   self.show_preview()))
        self.dual_preview = QWidget()
        h = QHBoxLayout(self.dual_preview)
        h.setContentsMargins(0, 0, 0, 0)
        for shape, wide in (("wide", 256), ("vertical", 81)):       # 16:9 and 9:16 of the same height
            h.addWidget(LogoPreview(self, shape), wide)
        self.dual_preview.setFixedHeight(180)
        g.addWidget(self.chk_dprev, 18, 1)
        g.addWidget(self.dual_preview, 19, 0, 1, 2)
        self.chk_dual.toggled.connect(self._dual_changed)
        g.setColumnStretch(1, 1)
        b.addLayout(g)
        self.lbl_hint = QLabel("", objectName="small")
        self.lbl_hint.setWordWrap(True)
        b.addWidget(self.lbl_hint)
        b.addWidget(self.kick.form)

        enc = QHBoxLayout()
        self.lbl_enc = QLabel("", objectName="small")
        self.lbl_enc.setWordWrap(True)
        self.btn_test = QPushButton("Test encoder", objectName="pill")
        self.btn_test.setToolTip("Time this PC's video encoders at the capture resolution and pick the "
                                 "best-looking one that keeps up.")
        self.btn_test.clicked.connect(lambda: self._test_encoder(force=True))
        enc.addWidget(self.lbl_enc, 1)
        enc.addWidget(self.btn_test)
        b.addLayout(enc)
        self.lbl_test = QLabel("")               # the Test encoder result, in its own box beside the button
        self.lbl_test.setWordWrap(True)
        self.lbl_test.setVisible(False)
        b.addWidget(self.lbl_test)

        self.btn_go = QPushButton("●  GO LIVE", objectName="primary")
        self.btn_go.clicked.connect(self.toggle)
        b.addWidget(self.btn_go)
        b.addWidget(self.lbl_next)
        self.lbl_stats = QLabel("", objectName="small")
        self.lbl_stats.setWordWrap(True)
        b.addWidget(self.lbl_stats)
        links = QHBoxLayout()
        self.btn_watch = QPushButton("Open stream")
        self.btn_watch.clicked.connect(lambda: self.broadcast and webbrowser.open(self.broadcast["watch"]))
        self.btn_watch2 = QPushButton("Open portrait")
        self.btn_watch2.clicked.connect(lambda: self.broadcast2 and webbrowser.open(self.broadcast2["watch"]))
        self.btn_studio = QPushButton("YouTube Studio")
        self.btn_studio.clicked.connect(lambda: webbrowser.open(STUDIO_URL))
        self.btn_dash = QPushButton("YouTube details…")
        self.btn_dash.setToolTip("Title, visibility, description, tags, thumbnail, scheduled streams, chat and links.")
        self.btn_dash.clicked.connect(self.open_dashboard)
        links.addWidget(self.btn_dash)
        links.addWidget(self.btn_watch)
        links.addWidget(self.btn_watch2)
        links.addWidget(self.btn_studio)
        b.addLayout(links)

    def show_preview(self):
        """The preview costs power: only when ticked, and not while the PC is encoding."""
        self.logo_preview.setVisible(self.chk_preview.isChecked() and not self.chk_direct.isChecked()
                                     and self.idle and not self._busy)
        self.dual_preview.setVisible(self.dual and self.chk_dprev.isChecked() and self.idle and not self._busy)

    # ------------------------------------------------ dual output
    @property
    def dual(self):
        return self.chk_dual.isChecked() and not self.kick.only       # the portrait stream is a YouTube one

    @property
    def idle(self):
        """No stream (nor a recording) is running."""
        return all(e.state == "off" for e in (self.engine, *self.sides))

    def push_frame(self, frame):
        """Every captured frame, for whatever is running."""
        for e in (self.engine, *self.sides):
            if e.active:
                e.push_frame(frame)

    def _shape(self, engine=None):
        if engine is self.engine2:
            return self._portrait_shape()
        if engine is self.engine3 or self.kick.only:
            return "wide"
        shape = "wide" if self.dual else self.cmb_shape.currentData() or "wide"
        return self._portrait_shape() if shape == "vertical" else shape

    def _portrait_shape(self):
        """The portrait picture with its layout, for stream_core.layout()."""
        return f"vertical/{self.cmb_cover.currentData()}/{self.cmb_back.currentData()}"

    @property
    def portrait(self):
        """Something is sent in portrait: beside the landscape stream, or on its own."""
        return self.dual or (self.cmb_shape.currentData() == "vertical" and not self.kick.only)

    def _portrait_mode(self):
        """(width, height, fps) of the portrait stream."""
        w, h, fps = self._capture_mode()
        return output_mode(w, h, fps, self.cmb_pout.currentData(), self.cmb_pfps.currentData() or 0, "vertical")

    def _dual_changed(self, on):
        self.s.setValue("live_dual", "true" if on else "false")
        self._fit_title()
        self._refresh()

    def _title_changed(self, text):
        if clean(text) != text:              # YouTube refuses < and >
            self.edt_title.setText(clean(text))
            return
        self.s.setValue("live_title", text.strip())
        self._next_line()

    def _fit_title(self):
        """Dual output needs room in the title for the portrait stream's ending. What it cuts off comes back when it is
        turned off again, unless the title was changed meanwhile."""
        room, text = title_room(self.dual), self.edt_title.text()
        full, cut = self._long_title
        if len(text) > room:
            self._long_title = text, text[:room].rstrip()
            self.edt_title.setText(self._long_title[1])
        elif not self.dual and full and text == cut:
            self.edt_title.setMaxLength(room)
            self.edt_title.setText(full)
        self.edt_title.setMaxLength(room)

    def details(self):
        """The saved details for a new stream. Ads only for a channel that YouTube allows them on."""
        d = details_from(self.s)
        return d if self.ads_ok else {**d, "ads": ""}

    def _next_line(self):
        p = self.planned
        title = p["title"] if p else self.edt_title.text().strip() or "Live stream"
        vis = (p["privacy"] if p else self.cmb_vis.currentData()).upper()
        text = (f"{'Scheduled' if p else 'Next'} stream: {title} · {vis}"
                              + (f"\nand: {for_portrait(title, {})[0]} · {vis}" if self.dual else "")) if self.yt.signed_in and not self.kick.only else ""
        if self.kick.on:
            text += ("\n" if text else "") + (f"On Kick: {self.kick.wanted()['title'] or 'title as set on Kick'}"
                                              if self.kick.api.signed_in else "On Kick") + " · anyone can watch"
        self.lbl_next.setText(text)

    def _dual_line(self):
        """The portrait stream in words: what both together need."""
        both = int(self.cmb_kbps.currentData()) + int(self.cmb_pkbps.currentData())
        w, h, _fps = self._capture_mode()
        part = round(100 * crop_box(w, h, self._portrait_shape())[0] / w)
        self.lbl_dual.setText(("Shows the whole width of your game." if part >= 100 else
                               f"Shows the middle {part}% of your game's width; the sides are cut off.") + (
            "" if self.kick.beside else f"\nBoth streams together: {both / 1000:g} Mbps, so your upload should be about "
                                        f"{both * 1.5 / 1000:.0f} Mbps."))

    def _refresh(self):
        """Show the right controls for: no Google setup / signed out / signed in, and offline / live."""
        live = not self.idle or self._busy or self.finishing
        signed, use_yt = self.yt.signed_in, not self.kick.only
        self.kick.refresh(live)
        self.btn_setup.setVisible(not self.yt.ready and not live)
        self.btn_sign.setVisible(self.yt.ready)
        self.btn_sign.setText("Cancel" if self._signing else ("Sign out" if signed else "Sign in with Google"))
        self.btn_sign.setEnabled(not live)
        self.lbl_account.setText(f"YouTube: {self._channel or 'signed in'}" if signed else
                                 ("Waiting for the sign-in in your browser…" if self._signing else
                                  "Optional: sign in to set the title and more here"))
        for w in (self.lbl_key, self.edt_key, self.btn_key):
            w.setVisible(not signed and use_yt)
        self.edt_key.setEnabled(not live)
        self.btn_dash.setVisible(signed)
        self.btn_studio.setVisible(signed)
        if not signed:
            self.planned = None
            if self.dash is not None:
                self.dash.hide()
        self.lbl_next.setVisible((signed or self.kick.on) and not live)
        self._next_line()
        if self.panel is not None:
            self.panel._refresh()
        self.cmb_vis.setEnabled(signed)                       # can also be changed while live
        for c in (self.cmb_codec, self.cmb_gpu, self.cmb_kbps, self.cmb_rc, self.cmb_shape, self.cmb_out, self.cmb_ofps, self.cmb_akbps, self.cmb_logo, self.btn_logo,
                  self.cmb_lsize, self.cmb_lop):
            c.setEnabled(not live)                            # the logo is fixed for the whole stream
        for c in (self.cmb_codec, self.cmb_kbps, self.cmb_rc):
            c.setEnabled(not live and use_yt)                 # Kick's are fixed, or in its own box
        dual = self.dual
        self.cmb_shape.setEnabled(not live and not dual and use_yt)      # the main stream of the two is the landscape one
        for w in (self.chk_dual, self.cmb_cover, self.cmb_back, self.cmb_pout, self.cmb_pfps, self.cmb_pkbps, self.edt_pkey, self.chk_dprev):
            w.setEnabled(not live)
        self.chk_dual.setEnabled(not live and use_yt)
        for w, lab in self._dual_rows.items():
            show = self.portrait if w is self.cmb_cover else self.portrait and self.cmb_cover.currentData() != 100 \
                if w is self.cmb_back else dual and (not signed or w is not self.edt_pkey)
            w.setVisible(show)
            lab.setVisible(show)
        self.lbl_dual.setVisible(dual)
        self.chk_dprev.setVisible(dual)
        self._dual_line()
        logo = str(self.s.value("live_logo_path", "") or "")
        self.btn_logo.setToolTip(logo or "Choose the logo image.")
        direct = self.chk_direct.isChecked()
        self.chk_direct.setEnabled(not live)
        for wdg in self._extras:
            wdg.setVisible(not direct)
        self.chk_preview.setEnabled(not live)
        self.show_preview()
        if self.editor is not None:
            self.editor.on_air()
        self.btn_test.setEnabled(not live)
        self.lbl_hint.setText("The stream key is all you need. Title and visibility are then set in YouTube Studio."
                              + (" Google may show a warning when you sign in, because it has not reviewed this app yet."
                                 if self.yt.ready else ""))
        self.lbl_hint.setVisible(not signed and use_yt)
        self.btn_watch.setVisible(self.broadcast is not None)
        self.btn_watch2.setVisible(self.broadcast2 is not None)
        rec_only = self.engine.state != "off" and not self.engine.streaming
        self.btn_go.setText("■  END STREAM" if self.streaming else "■  CLOSE NOW" if self.finishing else
                            ("●  GO LIVE" if rec_only or not live else "…"))
        self.btn_go.setEnabled(self.streaming or self.finishing or not live)
        self.btn_go.setToolTip("Everything has been sent. Viewers are some seconds behind and still watching the end. "
                               "Press to close the broadcast without waiting for them." if self.finishing else
                               "Recording: stop it first. Go Live, then press Record, and the recording is a "
                               "copy of the stream's own encode." if rec_only else "")
        cached = self._cached_encoder()
        if not self._busy and not self.lbl_test.isHidden() and getattr(self, "_tested_key", None) != self._enc_key():
            self._test_result("")                # settings changed since the test: its result no longer applies
        ow, oh, ofps = self._out_mode()
        out = f"Sends {ow}x{oh} at {ofps:g} fps"
        if dual:
            pw, ph, pfps = self._portrait_mode()
            out += f"\nand {pw}x{ph} at {pfps:g} fps (portrait), at the same time"
        if self.kick.beside:
            out += "\nand {}x{} at {:g} fps to Kick (H.264)".format(*self.kick.mode())
        elif not dual and direct and (ow, oh, ofps) == self._capture_mode():
            out += " · untouched capture, one encode"
        cap_fps = self._capture_mode()[2]
        if ofps < cap_fps - 0.5 and abs(cap_fps / ofps - round(cap_fps / ofps)) > 0.02:
            even = " or ".join(f"{cap_fps / n:g}" for n in (1, 2))
            out += (f"\n⚠ {ofps:g} fps from a {cap_fps:g} fps capture drops frames unevenly, so motion looks "
                    f"jerky. Use {even} fps for smooth motion.")
        if use_yt and oh <= 1080 and int(self.cmb_kbps.currentData()) > BEST_KBPS:
            out += ("\n⚠ YouTube advises about 12 Mbps at 1080p60. More can make viewers wait for the "
                    "video to load.")
        if use_yt and self.cmb_rc.currentData() == "vbr":
            out += (f"\nVariable bitrate: peaks up to {self.cmb_kbps.currentData() * 1.5 / 1000:g} Mbps. For live streams "
                    "constant is steadier.")
        if cached and cached[2] < ofps * 1.35:
            out += (f"\n⚠ This encoder only just keeps up ({cached[2]:.0f} fps possible, {ofps:g} needed). Frames may be "
                    "skipped when it is busy. " + ("H.265, or a lower frame rate or resolution, is safer."
                                                   if use_yt and self.cmb_codec.currentData() == "h264" else "The dedicated card is safer."))
        if cached and not live:
            self.lbl_enc.setText(f"{out}\nEncoder: {ENCODER_LABEL.get(cached[0], cached[0])} · {cached[1]} "
                                 f"({cached[2]:.0f} fps possible)"
                                 + (f"\nEncoding on: {self._gpu_name(cached[3])}" if cached[3] else ""))
        elif not cached and not live:
            self.lbl_enc.setText(f"{out}\nEncoder: tested on the first Go live")

    def _note(self, text):
        self.lbl_stats.setText(text)

    # ------------------------------------------------ recording (through the same encoder as the stream)
    @property
    def streaming(self):
        """A live stream is running (not just a recording)."""
        return self.engine.active and self.engine.streaming

    def _engine_args(self, enc):
        _w, _h, fps = self._capture_mode()
        args = dict(encoder=enc[0], preset=enc[1], kbps=int(self.cmb_kbps.currentData()), rc=self.cmb_rc.currentData(), fps=fps,
                    audio_device=self.win.cmb_ain.currentData(), audio_kbps=int(self.cmb_akbps.currentData()),
                    out_height=self.cmb_out.currentData() or 0, out_fps=self.cmb_ofps.currentData() or 0,
                    shape=self._shape(), logo=self._logo_cfg(),
                    gpu=next((c["index"] for c in list_gpus() if c["id"] == enc[3]), None) if enc[3] else None)
        return self.kick.args(args, enc[0]) if self.kick.only else args

    def _portrait_args(self, enc):
        return dict(self._engine_args(enc), kbps=int(self.cmb_pkbps.currentData()), out_height=self.cmb_pout.currentData(),
                    out_fps=self.cmb_pfps.currentData() or 0, shape=self._portrait_shape())

    def toggle_record(self, path):
        """Start or stop recording to `path` (MP4). While live the recording is a copy of the stream's own
        encode; when not live the encoder runs just for the file, with the Go live panel's settings."""
        e = self.engine
        if e.recording:
            if e.streaming:
                e.record_stop()              # the stream carries on
            else:
                e.stop()                     # recording only: finish the encode, then the file
            return
        if self._busy or e.state == "ending":
            return
        if not find_ffmpeg():
            self.win._toast("FFmpeg was not found. Install FFmpeg or put ffmpeg.exe beside the app.")
            return
        if e.active:
            e.record_start(path)
            return
        if not self.win.capturing:
            self.win._toast("Start the capture before recording: open the Render Screen, or start display capture.")
            return
        self._busy = True
        self._refresh()
        cached = self._cached_encoder(False)              # only the main stream's encode runs for a recording

        def ready(res):
            self._busy = False
            ok, val = res
            if not ok or not self.win.capturing:
                self.win._toast(val if not ok else "Not recording: the capture was stopped.")
                self._refresh()
                return
            self._save_encoder(val, False)
            self._count_end = None
            self.engine.start("", **self._engine_args(val))
            self._apply_scene()
            self.engine.record_start(path)
            self._refresh()
        self._bg(lambda: cached or self._pick(sides=False), ready)

    # ------------------------------------------------ dashboard
    def youtube_panel(self):
        if self.panel is None:
            self.panel = YouTubePanel(self)
        return self.panel

    def open_dashboard(self):
        if not self.yt.signed_in:
            return
        if self.dash is None:
            self.dash = Dashboard(self, self.youtube_panel())
        self.dash.show()
        self.dash.raise_()
        self.dash.activateWindow()

    def _check_ads(self):
        """Ask YouTube whether this channel may show ads; only then is there anything about ads on the YouTube page."""
        def done(res):
            if res[0] and res[1] != self.ads_ok and self.yt.signed_in:
                self.ads_ok = res[1]
                self._refresh()
        self._bg(self.yt.can_show_ads, done)

    def set_planned(self, b):
        """A scheduled broadcast to send the next Go Live to (None: create a new one)."""
        self.planned = b
        self._set_vis(b["privacy"] if b else self.s.value("live_privacy", "private"))
        self._refresh()

    # ------------------------------------------------ logo and scenes
    def _choose(self, name, title):
        start = os.path.dirname(str(self.s.value(name, "") or ""))
        path, _ = QFileDialog.getOpenFileName(self.win, title, start, IMAGES)
        if path:
            self.s.setValue(name, path)
            self._refresh()
            if hasattr(self, "logo_preview"):
                self.logo_preview.update()
        return path

    def _direct_changed(self, on):
        self.s.setValue("live_direct", "true" if on else "false")
        if on:
            self._set_scene_box("game")      # direct: always the game feed, never a logo
        self._refresh()

    def _logo_changed(self):
        pos = self.cmb_logo.currentData()
        if pos != "off" and not os.path.isfile(str(self.s.value("live_logo_path", "") or "")):
            if not self._choose("live_logo_path", "Logo image (PNG with transparency works best)"):
                self.cmb_logo.blockSignals(True)
                self.cmb_logo.setCurrentIndex(0)
                self.cmb_logo.blockSignals(False)
                pos = "off"
        self.s.setValue("live_logo_pos", pos)

    def _logo_cfg(self):
        return None if self.chk_direct.isChecked() else self.game_logo()

    def game_logo(self):
        """The corner logo of the game: path, pos, size, opacity; None when it is off."""
        path = str(self.s.value("live_logo_path", "") or "")
        if self.cmb_logo.currentData() == "off" or not os.path.isfile(path):
            return None
        return {"path": path, "pos": self.cmb_logo.currentData(), "size": int(self.cmb_lsize.currentData()),
                "opacity": int(self.cmb_lop.currentData())}

    def _scene_changed(self):
        kind = self.cmb_scene.currentData()
        self._count_end = None               # switching to a scene starts its countdown afresh
        if kind != "game":
            cfg = load_scene(self.s, kind)
            need = missing_file(kind, cfg)
            if need:
                path, _ = QFileDialog.getOpenFileName(self.win, f"Choose the {need} for this scene", "", FILES[need])
                if path:
                    cfg[need] = path
                    save_scene(self.s, kind, cfg)
                else:
                    self._set_scene_box("game")
        self._refresh()
        self._apply_scene()

    # for the scene editor
    def _open_editor(self):
        if self.editor is None:
            self.editor = SceneEditor(self)
        kind = self.cmb_scene.currentData()
        self.editor.open_scene(kind if kind != "game" else self.editor.kind)
        self.editor.show()
        self.editor.raise_()

    def scene_logo(self):
        return str(self.s.value("live_logo_path", "") or "")

    def set_scene_logo(self, kind, on):
        """The quick switch on a scene's card. A scene that is on air changes at once."""
        cfg = load_scene(self.s, kind)
        if cfg["logo_on"] != on:
            cfg["logo_on"] = on
            save_scene(self.s, kind, cfg)
            if self.editor is not None and self.editor.kind == kind:
                self.editor.open_scene(kind)
            if self.scene_on_air() == kind:
                self._apply_scene()

    def scene_on_air(self):
        return self.cmb_scene.currentData() if self.engine.active and self.engine._scene_on else None

    def scene_edited(self, kind):
        if self.scene_on_air() == kind:
            self._note("Scene changed. Press 'Show changes to viewers' to send it.")

    def show_scene_changes(self):
        self._apply_scene()

    def _set_scene_box(self, kind):
        self.cmb_scene.blockSignals(True)
        self.cmb_scene.setCurrentIndex(max(0, self.cmb_scene.findData(kind)))
        self.cmb_scene.blockSignals(False)

    def _scene_key(self, pix, w, h, shape="wide"):
        """(what the chosen scene's picture depends on, its settings)."""
        kind = self.cmb_scene.currentData()
        cfg = load_scene(self.s, kind)
        logo = self.scene_logo()

        def stamp(path):
            return (path, os.path.getmtime(path)) if path and os.path.isfile(path) else ""
        look = [cfg[k] for k in ("title", "line", "bg", "accent", "color")] if kind in TITLED else []
        counts = cfg["minutes"] > 0
        mine = own_logo(cfg, logo)
        look += [stamp(mine), cfg["logo_at"], cfg["logo_size"], cfg["logo_op"]] if mine else []
        return (kind, shape, *look, cfg["color"], cfg["accent"], cfg["bg"], stamp(cfg["picture"]) if kind != "video" else "",
                moving_file(kind, cfg), self.engine.colour, counts, pix, w, h), cfg

    def _draw_still(self, key, cfg, logo):
        """Make the scene's raw picture (and countdown digits, and the text layer for a background video)
        unless it is there already. Runs on a worker thread while live, so the game feed is never held up."""
        if key in self._stills:
            return True
        kind, colour, counts, (pix, w, h) = key[0], key[-5], key[-4], key[-3:]
        bw, _bh, bx, _by = crop_box(w, h, key[1])     # drawn inside the part viewers get, so no title is cut off
        pics = [in_strip(render_scene(kind, bw, h, cfg, logo, (d,) * 4 if counts else None), w, h, bx)
                for d in range(10 if counts else 1)]
        raw = stills_bytes(find_ffmpeg(), pics, pix, w, h, colour) if pics[0] is not None else None
        if not raw:
            return False
        made = {"still": raw[0], "bands": None, "layer": None}
        if counts:
            rows = countdown_place(bw, h)[1]
            made["bands"] = [band(r, pix, w, h, *rows) for r in raw]
        if moving_file(kind, cfg) and (kind in TITLED or own_logo(cfg, logo)):
            png, x, y = text_layer(kind, bw, h, cfg, logo, counts, self._layers)
            made["layer"] = (png, x + bx, y)
        if len(self._stills) >= 6:
            self._stills.clear()
        self._stills[key] = made
        return True

    def _make_still(self, pix, w, h, shape="wide"):
        """The chosen scene as the stream engine wants it (see StreamEngine.make_still)."""
        key, cfg = self._scene_key(pix, w, h, shape)
        bw, _bh, bx, _by = crop_box(w, h, shape)
        if not self._draw_still(key, cfg, self.scene_logo()):
            return None
        kind, made = key[0], self._stills[key]
        scene = {"still": made["still"], "logo": shows_game_logo(cfg)}
        if made["bands"]:
            m = cfg["minutes"]
            if self._count_end is None or self._count_end[:2] != (kind, m):
                self._count_end = (kind, m, time.time() + m * 60)
            cells, rows, _ = countdown_place(bw, h)
            scene["countdown"] = (made["bands"], [(a + bx, b + bx) for a, b in cells], rows, self._count_end[2],
                                  tuple(x + bx for x in plate_columns(bw, h)))
        video = moving_file(kind, cfg)
        music = cfg["music"] if kind != "video" and os.path.isfile(cfg["music"]) else ""
        if video:
            scene["media"] = {"path": video, "video": True, "volume": cfg["volume"], "loop": cfg["loop"],
                              "fill": kind in TITLED,
                              "overlay": made["layer"], "music": music}
        elif music:
            scene["media"] = {"path": music, "video": False, "volume": cfg["volume"]}
        return scene

    def video_frame(self, path, done):
        """A picture from a video, for the editor's preview: done(QImage), later."""
        def grab():
            png = subprocess.run([find_ffmpeg() or "ffmpeg", "-v", "error", "-nostdin", "-i", path, "-vf",
                                  "thumbnail=30,scale=960:-2", "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
                                 capture_output=True, timeout=20, creationflags=NO_WINDOW).stdout
            return QImage.fromData(png)
        self._bg(grab, lambda res: done(res[1] if res[0] else QImage()))

    def _apply_scene(self):
        """Put the chosen scene on air (only while a stream is running)."""
        if not self.engine.active:
            return
        shapes = []
        for e in (self.engine, *self.sides):
            if e.active:
                shape = self._shape(e)
                shapes.append(shape)
                e.make_still = lambda pix, w, h, shape=shape: self._make_still(pix, w, h, shape)
        fmt = self.engine._fmt
        if self.chk_direct.isChecked() or self.cmb_scene.currentData() == "game" or fmt is None:
            self._scene_on_air()
            return
        todo = [self._scene_key(*fmt, shape) for shape in shapes]
        logo = self.scene_logo()

        def done(_res):                      # only if nothing else was chosen while it was being drawn
            if self.engine.active and self.engine._fmt == fmt and self._scene_key(*fmt, shapes[0])[0] == todo[0][0]:
                self._scene_on_air()
        self._bg(lambda: [self._draw_still(key, cfg, logo) for key, cfg in todo], done)

    def _scene_on_air(self):
        kind = "game" if self.chk_direct.isChecked() else self.cmb_scene.currentData()
        if kind == "game":
            self.engine.set_scene(False)
            for e in self.sides:
                if e.active:
                    e.set_scene(False)
            self._note("Viewers see the game feed.")
        elif self.engine.set_scene(True, self.chk_mute.isChecked()):
            for e in self.sides:
                if e.active:
                    e.set_scene(True, self.chk_mute.isChecked())
            self._note(f"Viewers see: {scene_name(kind)}" + (" · game sound muted" if self.chk_mute.isChecked() else ""))
        else:
            self._set_scene_box("game")
            self._note("That scene picture could not be made: viewers see the game feed.")
        self._refresh()

    # ------------------------------------------------ helpers
    def _bg(self, fn, done):
        done = self._followed(done)

        def work():
            try:
                res = (True, fn())
            except YouTubeError as e:
                res = (False, str(e))
            except Exception as e:      # noqa: BLE001 - shown to the user, never crashes the app
                res = (False, f"{type(e).__name__}: {e}")
            self._back.emit(done, res)
        threading.Thread(target=work, daemon=True).start()

    def _store_token(self, token):
        secret_store.save(self.s, "yt_refresh", token)

    def _capture_mode(self):
        res = self.win.cmb_res.currentData() or (1920, 1080)
        fps = float(self.win.cmb_fps.currentData() or 60)
        return int(res[0]), int(res[1]), fps

    def _out_mode(self):
        """(width, height, fps) the stream will be sent at with the current choices."""
        if self.kick.only:
            return self.kick.mode()
        w, h, fps = self._capture_mode()
        return output_mode(w, h, fps, self.cmb_out.currentData() or 0, self.cmb_ofps.currentData() or 0,
                           self._shape())

    def _codec(self):
        return "h264" if self.kick.only else self.cmb_codec.currentData()

    def _beside(self, sides=None):
        """[(width, height, fps, format)] of what is encoded beside the main stream. sides False: nothing (a recording)."""
        if sides is False:
            return []
        return ([(*self._portrait_mode(), "")] if self.dual else []) + ([(*self.kick.mode(), "h264")] if self.kick.beside else [])

    def _enc_key(self, sides=None):
        """What an encoder test holds for. sides: with the streams beside the main one (None: as set)."""
        w, h, fps = self._out_mode()
        cards = ",".join(self.cmb_gpu.itemData(i) for i in range(1, self.cmb_gpu.count()))
        codec = self._codec()
        return f"{self.cmb_gpu.currentData() or 'auto'}|{cards}|{w}x{h}|{fps:g}" + (f"|{codec}" if codec else "") \
            + "".join("|+{}x{}|{:g}".format(*a) + (f"|{a[3]}" if a[3] else "") for a in self._beside(sides))

    def _enc_slot(self, sides):
        return "live_encoder_dual" if self._beside(sides) else "live_encoder"

    def _gpu_name(self, gid):
        return next((self.cmb_gpu.itemText(i) for i in range(1, self.cmb_gpu.count())
                     if self.cmb_gpu.itemData(i) == gid), "a card that is no longer there")

    def _cached_encoder(self, sides=None):
        v = str(self.s.value(self._enc_slot(sides), "") or "").split("||")
        if len(v) == 2 and v[0] == self._enc_key(sides):
            try:
                enc, preset, got, gid = v[1].split("|")
                return enc, preset, float(got), gid
            except ValueError:
                pass
        return None

    def _save_encoder(self, e, sides=None):
        self.s.setValue(self._enc_slot(sides), f"{self._enc_key(sides)}||{e[0]}|{e[1]}|{e[2]:.1f}|{e[3]}")

    def _pick(self, report=None, sides=None):
        """The best encoder that keeps up. report: where the 'Testing …' progress goes (default: the message line)."""
        report = report or self._note
        w, h, fps = self._out_mode()
        also = self._beside(sides)
        both = "".join(" plus the {}x{} {}".format(*a[:2], "stream to Kick" if a[3] else "portrait stream") for a in also)
        want, codec = self.cmb_gpu.currentData(), self._codec()
        kind = {"hevc": " in H.265", "h264": " in H.264"}.get(codec, "")
        other = {"hevc": "Choose H.264 or Automatic, or", "h264": "Choose" if self.kick.only else "Choose H.265 or Automatic, or"}.get(codec, "Choose")
        cards = [c for c in list_gpus() if not want or c["id"] == want]
        if want and not cards:
            raise YouTubeError("The chosen encoding GPU was not found. Choose another one, or Automatic.")
        e = pick_encoder(find_ffmpeg(), w, h, fps, gpus=cards, software=not want, codec=codec, also=also,
                         headroom=1.0 if want else 1.35,       # the user's own choice may run close to its limit
                         progress=lambda t: self._back.emit(report, f"Testing {t}…"))
        if e is None and want:
            raise YouTubeError(f"{cards[0]['name']} cannot keep up with {w}x{h} at {fps:g} fps{both}{kind}. {other} another "
                               "encoding GPU, or a lower stream resolution or frame rate"
                               + (", or fewer streams at once." if also else "."))
        if e is None:
            raise YouTubeError(f"No video encoder on this PC keeps up with {w}x{h} at {fps:g} fps{both}{kind}. "
                               f"{other} a lower stream resolution or frame rate"
                               + (", or fewer streams at once." if also else "."))
        return e

    TEST_LOOK = {"busy": (CYAN, "⏳"), "ok": (GREEN, "✓"), "fail": (RED, "✕")}

    def _test_result(self, text, kind="busy"):
        """Show the Test encoder progress or result in its own box under the button."""
        col, mark = self.TEST_LOOK[kind]
        self.lbl_test.setStyleSheet(f"QLabel {{ color: {col}; background: rgba(255,255,255,0.04); border: 1px solid {col};"
                                    " border-radius: 8px; padding: 8px 10px; font-size: 9pt; }")
        self.lbl_test.setText(f"{mark}  {text}" if text else "")
        self.lbl_test.setVisible(bool(text))

    def _test_encoder(self, force=False):
        if self._busy or not self.idle:
            return
        self._tested_key = self._enc_key()
        if not find_ffmpeg():
            self._test_result("FFmpeg was not found. Install FFmpeg or put ffmpeg.exe beside the app.", "fail")
            return
        self._busy = True
        w, h, fps = self._out_mode()
        self._test_result(f"Testing the encoders for {w}x{h} at {fps:g} fps" + (" and the other streams together…" if self._beside() else "…"))
        self._refresh()

        def done(res):
            self._busy = False
            ok, val = res
            if ok:
                self._save_encoder(val)
                gpu = f" on {self._gpu_name(val[3])}" if val[3] else ""
                self._test_result(f"Test passed: {ENCODER_LABEL.get(val[0], val[0])} · {val[1]}{gpu}, "
                                  f"{val[2]:.0f} fps possible{' with all streams at once' if self._beside() else ''} "
                                  f"({fps:g} needed). Go live will use it.", "ok")
            else:
                self._test_result(f"Test failed: {val}", "fail")
            self._refresh()
        self._bg(lambda: self._pick(lambda t: self._test_result(t)), done)

    # ------------------------------------------------ Google account
    def _load_client(self):
        path, _ = QFileDialog.getOpenFileName(self.win, "OAuth client file from Google Cloud Console", "",
                                              "JSON files (*.json)")
        if not path:
            return
        try:
            cid, sec = read_client_file(path)
        except (OSError, ValueError, YouTubeError) as e:
            self._note(f"Could not use that file: {e}")
            return
        secret_store.save(self.s, "yt_client", json.dumps({"id": cid, "secret": sec}))
        self.yt.client_id, self.yt.client_secret = cid, sec
        self._note("Google sign-in is set up. Press Sign in with Google.")
        self._refresh()

    def _sign_clicked(self):
        if self._signing:
            self.yt.cancel_sign_in()
            return
        if self.yt.signed_in:
            self._channel, self.ads_ok = "", None
            self._bg(self.yt.sign_out, lambda _r: (self._note("Signed out of YouTube."), self._refresh()))
            return
        self._signing = True
        self._refresh()

        def done(res):
            self._signing = False
            ok, val = res
            if ok:
                self._channel = val
                self._note("")
                self._check_ads()
            else:
                self._note(val)
            self._refresh()
        self._bg(lambda: self.yt.sign_in(webbrowser.open), done)

    def _got_channel(self, res):
        ok, val = res
        if ok:
            self._channel = val
        elif not self.yt.signed_in:
            self._note(val)
        self._refresh()

    def _vis_changed(self):
        want = self.cmb_vis.currentData()
        self.s.setValue("live_privacy", want)
        self._next_line()
        if self.broadcast is None or not self.engine.active:
            return
        if want == "public" and not self._confirm("Make the stream public?",
                                                  "This shows the live stream on your channel to everyone."):
            self._set_vis(self.broadcast["privacy"])
            return
        ids = [b["id"] for b in (self.broadcast, self.broadcast2) if b]

        def done(res):
            ok, val = res
            if self.broadcast is None:
                return
            if ok:
                for b in (self.broadcast, self.broadcast2):
                    if b:
                        b["privacy"] = val
                self._refresh()
                self._note(f"Visibility is now {val.upper()}.")
            else:
                self._note(f"Visibility not changed: {val}")
                self._set_vis(self.broadcast["privacy"])
        self._bg(lambda: [self.yt.set_privacy(i, want) for i in ids][0], done)

    def _set_vis(self, key):
        self.cmb_vis.blockSignals(True)
        self.cmb_vis.setCurrentIndex(max(0, self.cmb_vis.findData(key)))
        self.cmb_vis.blockSignals(False)
        self._next_line()

    # ------------------------------------------------ go live / end
    @contextlib.contextmanager
    def answering(self, yes):
        """While a command from the command line is carried out, its "yes" (or the lack of it) answers instead of a
        question on the screen. Gives the list of what was asked."""
        asked = []
        self._answer = yes, asked
        try:
            yield asked
        finally:
            self._answer = None

    @contextlib.contextmanager
    def following(self, told):
        """told(result) is called when the background job started inside has ended and the page shows it. Gives a
        function that says whether one was started."""
        self._follow = told
        try:
            yield lambda: self._follow is None
        finally:
            self._follow = None

    def _followed(self, done):
        told, self._follow = self._follow, None
        return done if told is None else lambda res: (done(res), told(res))

    def _confirm(self, title, text):
        if self._answer is not None:
            self._answer[1].append(text)
            return self._answer[0]
        return QMessageBox.question(self.win, title, text + " Continue?") == QMessageBox.Yes

    def toggle(self):
        if self.streaming:
            self.end()
        elif self.finishing:
            self._close_broadcast()
        else:
            self.go_live()

    def go_live(self):
        if self._busy or self.finishing or not self.idle:
            return
        if not find_ffmpeg():
            self._note("FFmpeg was not found. Install FFmpeg or put ffmpeg.exe beside the app.")
            return
        use_yt, use_kick = not self.kick.only, self.kick.on
        signed = self.yt.signed_in and use_yt
        key = self.edt_key.text().strip()
        if use_kick and self.kick.missing():
            self._note(self.kick.missing())
            return
        if use_yt and not signed and not key:
            self._note("Paste your stream key first. Get key opens the page that shows it.")
            return
        dual, key2 = self.dual, self.edt_pkey.text().strip()
        if dual and not signed and (not key2 or key2 == key):
            self._note("Dual output needs a second, different stream key for the portrait stream. Paste it as the Portrait key, "
                       "or turn off Dual output.")
            return
        if not self.win.capturing:
            self.win.open_render()            # the stream needs the capture running
            if not self.win.capturing:
                return
        title = self.edt_title.text().strip() or "Live stream"
        planned = self.planned if signed else None
        privacy = planned["privacy"] if planned else self.cmb_vis.currentData()
        if self.panel is not None:
            self.panel.save()
        details = self.details()
        self.s.setValue("live_kbps", self.cmb_kbps.currentData())
        ask = []
        if signed and privacy == "public":
            ask.append("Visibility is PUBLIC: " + ("both streams" if dual else "the stream") + " will show on your YouTube channel "
                       "to everyone.")
        if use_kick:
            ask.append("The stream starts on your Kick channel, open to everyone there: this app cannot make it private.")
        if ask and not self._confirm("Go live in public?", " ".join(ask)):
            return
        self._busy = True
        self._refresh()
        self.lbl_state.setText("PREPARING…")
        cached, pair = self._cached_encoder(), pairs(self.s).get(planned["id"]) if planned else None
        want = self.kick.wanted() if use_kick else None

        def prepare():
            enc = cached or self._pick()
            to_kick, trouble = "", []
            if use_kick:
                self._back.emit(self._note, "Connecting to Kick…")
                try:
                    to_kick, trouble = self.kick.prepare(want)
                except YouTubeError as e:
                    if not use_yt:
                        raise
                    trouble = [f"Only YouTube is live, not Kick: {e}"]
            self._back.emit(self._note, "Creating the YouTube broadcast…" if signed else "Connecting…")
            if not signed:
                return enc, None, None, to_kick, trouble
            b = self.yt.use_broadcast(planned["id"]) if planned else \
                self.yt.create_broadcast(title, privacy, details["description"], details)
            b2 = None
            if dual:
                try:
                    if pair:
                        try:
                            b2 = self.yt.use_broadcast(pair, STREAM_TITLE_2)
                        except YouTubeError:         # it was deleted or used meanwhile: make a new one
                            pass
                    if b2 is None:
                        name, d2 = for_portrait(b["title"], details)
                        b2 = self.yt.create_broadcast(name, b["privacy"], details["description"], d2, stream=STREAM_TITLE_2)
                except YouTubeError as e:    # the main stream can still go on
                    b["warnings"].append(f"Only the landscape stream is live. The portrait stream was not created: {e}")
            return enc, b, b2, to_kick, trouble

        def ready(res):
            self._busy = False
            ok, val = res
            if not ok:
                self.lbl_state.setText("OFFLINE")
                self._note(val)
                self._refresh()
                return
            enc, b, b2, to_kick, trouble = val
            self._save_encoder(enc)
            if not self.win.capturing:       # the capture was stopped meanwhile
                if b:
                    self._bg(lambda: [self.yt.end_broadcast(x["id"]) for x in (b, b2) if x], lambda _r: None)
                self.lbl_state.setText("OFFLINE")
                self._note("Not started: the capture was stopped.")
                self._refresh()
                return
            self.broadcast, self.broadcast2 = b, b2
            self._pline = self._watch2 = self._kline = self.kick.watching = ""
            self._hold = HOLD["normal"] if planned else HOLD.get(details["latency"], HOLD["normal"])
            if use_yt:
                self.planned = None
            if b:
                self._set_vis(b["privacy"])
            url = to_kick if not use_yt else b["url"] if b else f"{YOUTUBE_INGEST}/{key}"
            self._note("Starting the encoder…")
            self._count_end = None
            self.engine.start(url, **self._engine_args(enc))
            if dual and (b2 or not b) and self.engine.active:
                self.engine2.start(b2["url"] if b2 else f"{YOUTUBE_INGEST}/{key2}", **self._portrait_args(enc))
            if use_yt and to_kick and self.engine.active:
                self.engine3.start(to_kick, **self.kick.args(self._engine_args(enc), self.kick.encoder(enc[0])))
            self._apply_scene()
            warn = " ".join(dict.fromkeys([w for x in (b, b2) if x for w in x["warnings"]] + trouble))
            if use_yt and use_kick and not to_kick:
                self._kline = "⚠ Kick: not started"
            if warn:
                self._note(warn)
            if dual and b and not b2:
                self._pline = "⚠ Portrait stream: not started"
            self._refresh()
        self._bg(prepare, ready)

    def end(self, why=""):
        if self.engine.state == "off" or not self.engine.streaming:
            return
        self._closing = [b for b in (self.broadcast, self.broadcast2) if b]
        self._why = why or "Stream ended."
        self._two = [e for e in self.sides if e.active]
        self._ending = True
        self._note("Sending everything captured until now…")
        for e in (self.engine, *self.sides):
            e.stop()

    @property
    def finishing(self):
        """Everything was sent; the broadcast stays open until its viewers, who are behind, have seen it."""
        return self._close_at is not None

    def _sent(self):
        """The stream processes are done. Closing the broadcast now would cut off what viewers have not seen yet."""
        self._ending = False
        if not all(e.all_sent for e in (self.engine, *self._two)):
            self._why += " Not everything could be sent: the connection was too slow or was lost."
        if self._closing:
            self._close_at = time.time() + self._hold
            self._wait.start()
            self._wait_for_viewers()
        else:
            self._note(self._why)

    def _wait_for_viewers(self):
        left = int(self._close_at - time.time() + 0.999)
        if left <= 0:
            self._close_broadcast()
            return
        self.lbl_state.setText(f"FINISHING…  {left} s")
        self._note(f"{self._why} Viewers are still watching the last seconds; the broadcast closes in {left} s.")

    def _close_broadcast(self):
        todo, self._closing, self._close_at = self._closing, [], None
        self._wait.stop()
        self.lbl_state.setText("OFFLINE")
        self._bg(lambda: [self.yt.end_broadcast(b["id"]) for b in todo], lambda r: None if r[0] else self._note(
            f"{self._why} YouTube closes the broadcast by itself in about a minute ({r[1]})"))
        self._note(self._why)
        self._refresh()

    def capture_stopped(self):
        """The Render Screen closed: without capture there is nothing to send."""
        if self.streaming:
            self.end("Stream ended: the capture was stopped.")
        elif self.engine.active:
            self.engine.stop()               # a recording-only run: finish the file

    def shutdown(self):
        """App is closing: finish the upload cleanly. YouTube ends the broadcast itself when the stream stops."""
        if not self.idle:
            for e in (self.engine, *self.sides):
                e.stop()
            deadline = time.time() + 20
            while not self.idle and time.time() < deadline:
                time.sleep(0.05)
        deadline = time.time() + 45          # let a recording become its MP4 (else the .part.ts file stays)
        while (self.engine.recording or self.engine.saving) and time.time() < deadline:
            time.sleep(0.05)

    # ------------------------------------------------ live status
    def _on_state(self, state):
        if not self.engine.streaming and state != "off":
            self._refresh()                  # a recording-only run is not "live"
            return
        if state == "live":
            self.clock.start()
            if self.broadcast or (self.kick.on and self.kick.api.signed_in):
                self.poll.start()
        elif state == "off":
            self.clock.stop()
            self.poll.stop()
            self.lbl_state.setText("OFFLINE")
            self.lbl_state.setStyleSheet("")
            self.broadcast = None
            self.yt_line = ""
            self._set_vis(self.s.value("live_privacy", "private"))      # a scheduled stream may have had another one
            if self.ads_ok is None and self.yt.signed_in:
                self._check_ads()            # now there is a stream to ask about
            if not self.idle:
                for e in self.sides:
                    e.stop()                 # never a side stream on its own (it may be sending its end already)
                self.lbl_state.setText("ENDING…")
            elif self._ending:
                self._sent()
        elif state == "starting":
            self.lbl_state.setText("CONNECTING…")
        elif state == "ending":
            self.lbl_state.setText("ENDING…")
        self._refresh()

    # the portrait stream of Dual output
    def _on_state2(self, state):
        if state == "off":
            self.broadcast2, self._watch2 = None, ""
        self._side_off(state)

    def _side_off(self, state):
        if state == "off" and self.idle and not self.finishing:
            self.lbl_state.setText("OFFLINE")
            if self._ending:
                self._sent()
        self._refresh()

    # Kick's stream beside YouTube's
    def _on_state3(self, state):
        self._side_off(state)

    def _on_stats3(self, s):
        if not self.engine3.active:
            return
        m = self.engine3.out_mode
        self._kline = (f"Kick{' {}x{}'.format(*m) if m else ''}: {s.get('fps', 0):.0f} fps · {s.get('kbps', 0) / 1000:.1f} Mbps · "
                       f"repeated {s.get('repeated', 0)} · skipped {s.get('skipped', 0)}{self.kick.watching}")
        if s.get("net_wait", 0) > 0.8:
            self._kline += "\n⚠ The upload cannot carry Kick too: lower a bitrate, or stream to one place."

    def _on_failed3(self, text):
        self._kline = f"⚠ The stream to Kick stopped: {text} YouTube goes on."
        if self.engine.active:
            self._note(self._kline)

    def _on_stats2(self, s):
        if not self.engine2.active:
            return
        m = self.engine2.out_mode
        self._pline = (f"Portrait{' {}x{}'.format(*m) if m else ''}: {s.get('fps', 0):.0f} fps · {s.get('kbps', 0) / 1000:.1f} Mbps · "
                       f"repeated {s.get('repeated', 0)} · skipped {s.get('skipped', 0)}{self._watch2}")
        if s.get("net_wait", 0) > 0.8:
            self._pline += "\n⚠ The upload cannot carry the portrait stream too: lower a bitrate, or turn off Dual output."

    def _on_failed2(self, text):
        self._pline = f"⚠ The portrait stream stopped: {text} The landscape stream goes on."
        if self.engine.active:
            self._note(self._pline)

    def _tick(self):
        if self.engine.state != "live" or not self.engine.streaming:
            return
        t = int(time.time() - self.engine.started_at) if self.engine.started_at else 0
        vis = self.broadcast["privacy"].upper() if self.broadcast else "KICK" if self.kick.only else "STREAM KEY"
        if self.engine._scene_on:
            vis += f"  ·  {scene_name(self.cmb_scene.currentData())}"
        self.lbl_state.setText(f"● LIVE  {t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}  ·  {vis}")
        self.lbl_state.setStyleSheet(f"color: {ACCENT};")

    def _on_stats(self, s):
        if self.engine.state not in ("live", "starting"):
            return
        enc = ENCODER_LABEL.get(s.get("encoder", ""), s.get("encoder", ""))
        m = self.engine.out_mode
        size = f"{m[0]}x{m[1]} at {m[2]:g} fps\n" if m else ""
        self.lbl_enc.setText(f"{size}Encoder: {enc} · {s.get('preset', '')}")
        verb = "Sending" if self.engine.streaming else "Recording"
        line = (f"{verb} {s.get('fps', 0):.0f} fps · {s.get('kbps', 0) / 1000:.1f} Mbps · "
                f"{s.get('bytes', 0) / 1048576:.0f} MB{' sent' if self.engine.streaming else ''}"
                f"{' · REC' if s.get('recording') and self.engine.streaming else ''}\n"
                f"Frames repeated {s.get('repeated', 0)} · skipped {s.get('skipped', 0)}")
        if s.get("speed", 1) and s.get("speed", 1) < 0.97 and s.get("frames", 0) > 300:
            line += "\nThe encoder or upload is not keeping up: lower the stream resolution, frame rate or bitrate."
        if s.get("net_wait", 0) > 0.8:
            line += (f"\n⚠ The internet upload is not keeping up: only {s['kbps'] / 1000:.1f} Mbps gets out, so viewers "
                     "see the video stop and load. End the stream and choose a lower video bitrate.")
        if self._pline and self.engine.streaming:
            line += f"\n{self._pline}"
        if self._kline and self.engine.streaming:
            line += f"\n{self._kline}"
        yt = self.kick.watching.replace(" · ", "Kick: ", 1) if self.kick.only else self.yt_line
        self.lbl_stats.setText(line + (f"\n{yt}" if yt else ""))

    def _poll_youtube(self):
        if self.engine.active and self.engine.streaming:
            self.kick.poll()
        b = self.broadcast
        if not b or not self.engine.active:
            return

        def done(res):
            ok, val = res
            if not ok or self.broadcast is None:
                return
            bits = []
            if val.get("life"):
                bits.append(f"YouTube: {val['life']}")
            if val.get("health"):
                bits.append(f"health {val['health']}")
            if val.get("viewers") is not None:
                bits.append(f"{val['viewers']} watching")
            self.yt_line = " · ".join(bits)
            if self.panel is not None:
                self.panel._refresh()
            if val.get("privacy") and val["privacy"] != self.broadcast["privacy"]:
                self.broadcast["privacy"] = val["privacy"]      # changed in YouTube Studio
                self._set_vis(val["privacy"])
        self._bg(lambda: self.yt.info(b["id"], b["stream_id"]), done)
        if self.broadcast2:
            bid = self.broadcast2["id"]
            self._bg(lambda: self.yt.viewers(bid), lambda r: setattr(
                self, "_watch2", f" · {r[1]} watching" if r[0] and r[1] is not None and self.broadcast2 else ""))

    def _on_failed(self, text):
        self.yt_line = ""
        self.lbl_state.setText("OFFLINE")
        self._note(f"The {'stream' if self.engine.streaming else 'recording'} stopped: {text}")
        self._refresh()
