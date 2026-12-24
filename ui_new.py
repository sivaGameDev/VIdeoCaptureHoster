# SPDX-License-Identifier: GPL-3.0-only
"""The new design of the main window. Everything that captures, streams, records and measures is inherited from
amd_ccs.MainWindow and live_panel.LiveController; this file only arranges and shows it differently."""
import ctypes
import json
import sys
import time

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSlider,
                               QStackedWidget, QVBoxLayout, QWidget)

import amd_ccs as core
import theme as T
from live_panel import LiveController
from render_screen import SetupDialog
from ui_pages import (AudioPage, CapturePage, DashboardPage, OverlayPage, PerformancePage, ScenesPage, SettingsPage,
                      StreamingPage, YouTubePage)
from ui_widgets import Chip, Toast, WheelGuard, put_text

NAV = (("dashboard", "Dashboard"), ("capture", "Capture"), ("audio", "Audio"), ("streaming", "Streaming"),
       ("overlay", "Overlay"), ("scenes", "Scenes"), ("performance", "Performance"), ("settings", "Settings"), ("youtube", "YouTube"))
STREAMING, YOUTUBE = 3, 8
MENU = (0, 1, 2, 3, YOUTUBE, 4, 5, 6, 7)     # the order they are shown in; YouTube only while signed in


class NewLive(LiveController):
    """The same controller; it only tells the window when something changed."""

    def _refresh(self):
        super()._refresh()
        self.win.touch()

    def _on_state(self, state):
        super()._on_state(state)
        self.win.stream_state(state)

    def _note(self, text):
        super()._note(text)
        self.win.live_note(text)

    def _on_stats(self, s):
        super()._on_stats(s)
        if self.engine.streaming and self.engine.state == "live":
            self.win.pages[STREAMING].stats(s)
            # the numbers have their own tiles: keep only the warning and what YouTube says
            self.lbl_stats.setText("\n".join(self.lbl_stats.text().split("\n")[2:]))

    def open_dashboard(self):
        if self.yt.signed_in:
            self.win.go(YOUTUBE)

    def _open_editor(self):
        super()._open_editor()
        self.editor.setStyleSheet("")

    def scene_edited(self, kind):
        super().scene_edited(kind)
        self.win.touch()


class Root(QWidget):
    def set_frame_image(self, _img):         # the old window's backdrop; this one is plain
        pass


class NewWindow(core.MainWindow):
    ui_style = "new"
    live_class = NewLive

    def __init__(self):
        self.ready = False
        self.sys_now = {}
        self.form_changed = False
        self._was_live = None                # the running stream, for "last stream"
        self._signed = None
        self._devices = None
        super().__init__()
        self.setMinimumSize(900, 600)
        self.ready = True
        self._signed = self.live.yt.signed_in
        self.monitor.updated.connect(self._system)
        self.log("CaptureStream started")
        self.touch()
        if str(self.settings.value("start_render", "false")).lower() == "true":
            QTimer.singleShot(1500, lambda: None if self.capturing or self.setup_form.for_display() else self.open_render())

    # ------------------------------------------------ building
    def _build_ui(self):
        self._guard = WheelGuard(self)
        self._touch = QTimer(self, singleShot=True, interval=0, timeout=self._sync)
        self._form_timer = QTimer(self, singleShot=True, interval=150, timeout=self._keep_form)
        self.root = Root(objectName="root")
        self.root.setAttribute(Qt.WA_StyledBackground)
        self.setCentralWidget(self.root)
        outer = QVBoxLayout(self.root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # labels the shared code writes to, shown here in other ways
        self._hidden = QWidget(self.root)
        self._hidden.hide()
        for name in ("lbl_info", "lbl_live", "lbl_foot"):
            setattr(self, name, QLabel("", self._hidden))

        outer.addWidget(self._header())
        mid = QHBoxLayout()
        mid.setSpacing(0)
        mid.addWidget(self._sidebar())
        self.stack = QStackedWidget()
        mid.addWidget(self.stack, 1)
        outer.addLayout(mid, 1)
        outer.addWidget(self._statusbar())

        for panel in (self._build_source_panel(), self._build_live_panel(), self._build_controls_panel(),
                      self._build_audio_panel()):
            panel.setParent(self._hidden)    # their controls are placed on the pages; what is left stays hidden
        self.setup_form = None
        self.pages = [P(self) for P in (DashboardPage, CapturePage, AudioPage, StreamingPage, OverlayPage, ScenesPage,
                                        PerformancePage, SettingsPage, YouTubePage)]
        for p in self.pages:
            self.stack.addWidget(p)
        self.toast = Toast(self.root)
        self._build_setup_form()
        self.stack.currentChanged.connect(lambda _i: self.touch())

    def _header(self):
        bar = QFrame(objectName="header")
        bar.setFixedHeight(62)
        h = QHBoxLayout(bar)
        h.setContentsMargins(16, 0, 16, 0)
        h.setSpacing(12)
        pm = QPixmap(core.asset("CaptureStream.png"))
        if not pm.isNull():
            logo, dpr = QLabel(), self.devicePixelRatioF()
            pm = pm.scaledToHeight(int(40 * dpr), Qt.SmoothTransformation)
            pm.setDevicePixelRatio(dpr)
            logo.setPixmap(pm)
            h.addWidget(logo)
        h.addWidget(QLabel(f"Capture<span style='color:{T.PINK}'>Stream</span>", objectName="brand"))
        line = QFrame(objectName="vline")
        line.setFixedHeight(26)
        h.addWidget(line)
        self.lbl_source = QLabel("", objectName="muted")
        h.addWidget(self.lbl_source)
        h.addStretch(1)
        self.chip_cap, self.chip_fmt = Chip(), Chip()
        h.addWidget(self.chip_cap)
        h.addWidget(self.chip_fmt)
        h.addStretch(1)
        self.chip_rec = Chip("● REC", T.RED)
        self.chip_rec.hide()
        self.chip_live = Chip("● OFFLINE", T.DIM)
        h.addWidget(self.chip_rec)
        h.addWidget(self.chip_live)
        return bar

    def _sidebar(self):
        side = QFrame(objectName="sidebar")
        side.setFixedWidth(212)
        v = QVBoxLayout(side)
        v.setContentsMargins(10, 14, 10, 14)
        v.setSpacing(4)
        self.nav = QButtonGroup(self)
        for i in MENU:
            ic, name = NAV[i]
            b = QPushButton(f"  {name}", objectName="nav")
            b.setCheckable(True)
            b.setIcon(T.icon(ic, T.DIM, T.CYAN))
            b.setIconSize(QSize(18, 18))
            b.setFocusPolicy(Qt.TabFocus)
            self.nav.addButton(b, i)
            v.addWidget(b)
        v.addStretch(1)
        self.nav.button(0).setChecked(True)
        self.nav.idClicked.connect(lambda i: self.stack.setCurrentIndex(i))
        return side

    def _statusbar(self):
        bar = QFrame(objectName="statusbar")
        bar.setFixedHeight(28)
        h = QHBoxLayout(bar)
        h.setContentsMargins(16, 0, 16, 0)
        h.setSpacing(18)
        self.st_cap, self.st_mid, self.lbl_rec, self.lbl_uptime = (QLabel("") for _ in range(4))
        h.addWidget(self.st_cap)
        h.addStretch(1)
        h.addWidget(self.st_mid)
        h.addStretch(1)
        h.addWidget(self.lbl_rec)
        h.addWidget(self.lbl_uptime)
        return bar

    def _build_setup_form(self):
        """The settings form stays the owner of its controls and rules; the pages borrow the controls."""
        old = self.setup_form
        if old is not None:
            old.save()
        f = SetupDialog(self.settings, parent=self._hidden, embedded=True)
        f.hide()
        self.setup_form = f
        for p in self.pages:
            if hasattr(p, "fill"):
                p.fill(f)
        for c in (f.cmb_type, f.cmb_dev, f.cmb_res, f.cmb_fps, f.cmb_pix, f.cmb_ain, f.cmb_aout, f.cmb_screen, f.cmb_mode,
                  f.cmb_rgpu, f.cmb_fsr, f.cmb_fgen):
            c.currentIndexChanged.connect(self._form_edited)
        f.sld_sharp.valueChanged.connect(self._form_edited)
        f.set_running(self.capturing, self.on_display)
        f.show_card(self.render.card if self.render is not None else "")
        f.statsGpuChanged.connect(lambda gid: setattr(self.monitor, "gpu_id", gid))
        if old is not None:
            old.deleteLater()

    def _form_edited(self, *_):
        self.form_changed = True
        self._form_timer.start()
        self.touch()

    def _keep_form(self):
        """Render Screen closed: a choice counts at once. While it is open it waits for APPLY CHANGES."""
        if not self.capturing and self.setup_form.save():
            self._load_saved()
        self.touch()

    def _load_saved(self):
        self._prefer_saved = True
        try:
            self._refresh_video_devices()
            self._refresh_audio_devices()
        finally:
            self._prefer_saved = False

    def guard(self, w):
        if isinstance(w, (QComboBox, QSlider)):
            w.setFocusPolicy(Qt.StrongFocus)
            w.installEventFilter(self._guard)

    def _reflow(self, force=False):          # the old window's column layout; the pages arrange themselves
        pass

    def showEvent(self, e):
        super().showEvent(e)
        if sys.platform == "win32":          # a dark title bar in the app's own colour (Windows 11; ignored before it)
            try:
                for attr, val in ((20, 1), (35, 0x211315), (36, 0xF5F2F2)):      # dark mode, caption, text (BGR)
                    v = ctypes.c_int(val)
                    ctypes.windll.dwmapi.DwmSetWindowAttribute(int(self.winId()), attr, ctypes.byref(v), 4)
            except OSError:
                pass

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.toast.isVisible():
            self.toast.place()

    # ------------------------------------------------ showing state
    def go(self, i):
        self.nav.button(i).setChecked(True)
        self.stack.setCurrentIndex(i)

    def touch(self):
        """Show the current state soon (many changes at once still draw only once)."""
        if self.ready:
            self._touch.start()

    def _sync(self):
        text, color = self.capture_state()
        self.chip_cap.show_state(f"● {text}", color)
        f, res, fps = self.last_frame, self.cmb_res.currentData(), self.cmb_fps.currentData()
        real = self.real_fps()
        size = f"{f.width()} × {f.height()}" if f is not None and f.isValid() else f"{res[0]} × {res[1]}" if res else "—"
        rate = f"{real:.0f} fps" if real is not None else f"{fps:g} Hz" if fps else "—"
        self.chip_fmt.show_state(f"{size}  ·  {rate}", T.TEXT if real is not None else T.DIM)
        self.chip_live.show_state(self.stream_text(), self.stream_color())
        self.chip_rec.setVisible(self.live.engine.recording)
        put_text(self.st_cap, f"● {text.capitalize()}  ·  {self.lbl_source.text()}")
        self.st_cap.setStyleSheet(f"color: {color};")
        d = self.cmb_ain.currentData()
        sound = f"Audio {d.preferredFormat().sampleRate() / 1000:g} kHz" if d is not None else "No audio"
        put_text(self.st_mid, f"{size}  ·  {rate}  ·  {sound}")
        self.stack.currentWidget().sync()
        signed = self.live.yt.signed_in
        self.nav.button(YOUTUBE).setVisible(signed)
        if not signed and self.stack.currentIndex() == YOUTUBE:
            self.go(STREAMING)
        if signed != self._signed:
            self._signed = signed
            self.log("YouTube account connected" if signed else "YouTube account signed out", T.GREEN if signed else None)

    def capture_state(self):
        """(words, colour) for what the capture is really doing."""
        if self.camera is not None and self.camera.isActive():
            if self.frame_times and time.perf_counter() - self.frame_times[-1] < 1.0:
                return "CAPTURE ACTIVE", T.GREEN
            return "NO SIGNAL", T.YELLOW
        if self.cmb_video.currentData() is None:
            return "NO CAPTURE DEVICE", T.RED
        return "CAPTURE CONNECTED", T.GREEN

    def real_fps(self):
        if self.camera is None or not self.camera.isActive():
            return None
        return self.capture_metrics(time.perf_counter())["fps"]

    def stream_text(self):
        """LIVE only once the server has accepted the stream; a recording alone is never shown as live."""
        L = self.live
        if L._busy and L.engine.state == "off" and L.lbl_state.text() == "PREPARING…":
            return "● PREPARING…"
        if L.finishing:
            return "● FINISHING…"
        if L._ending and L.engine.state == "off":      # the portrait stream still sends its last seconds
            return "● ENDING…"
        if not L.engine.streaming or L.engine.state == "off":
            return "● OFFLINE"
        return {"live": "● LIVE", "starting": "● CONNECTING…", "ending": "● ENDING…"}.get(L.engine.state, "● OFFLINE")

    def stream_color(self):
        t = self.stream_text()
        return T.PINK if t == "● LIVE" else T.DIM if t == "● OFFLINE" else T.YELLOW

    def last_stream_text(self):
        try:
            d = json.loads(str(self.settings.value("last_stream", "") or "{}"))
            return f"Last stream: {d['when']}, {d['secs'] // 3600}:{d['secs'] % 3600 // 60:02d}:{d['secs'] % 60:02d} long"
        except (ValueError, KeyError, TypeError):
            return "Last stream: none yet"

    def stream_state(self, state):
        e = self.live.engine
        if state == "live" and e.streaming and self._was_live is None:
            self._was_live = time.time()
            self.log("Stream started", T.PINK)
        elif state == "off" and self._was_live is not None:
            t, self._was_live = self._was_live, None
            self.settings.setValue("last_stream", json.dumps({"when": time.strftime("%d %b %Y %H:%M", time.localtime(t)),
                                                              "secs": int(time.time() - t)}))
            self.log("Stream ended", None)
        self.touch()

    def live_note(self, text):
        """What the Go Live code says is shown on the Streaming page; elsewhere as a message."""
        if self.ready and text and self.stack.currentIndex() != STREAMING:
            self._toast(text)

    def log(self, text, color=None):
        if self.ready:
            self.pages[0].log(text, color)

    # ------------------------------------------------ actions
    def quick_live(self):
        """GO LIVE on the Dashboard: start (or end), and show the page that tells how it goes."""
        self.go(STREAMING)
        self.live.toggle()

    def pick_scene(self, kind):
        c = self.live.cmb_scene
        c.setCurrentIndex(c.findData(kind))
        self.touch()

    def open_render(self):
        super().open_render()
        self.form_changed = False
        self.touch()

    def close_render(self):
        super().close_render()
        self._form_timer.start()

    def _on_render_closed(self):
        super()._on_render_closed()
        self._form_timer.start()

    # ------------------------------------------------ the shared code reports here
    def _toast(self, msg):
        self.toast.say(msg)

    def _refresh_video_devices(self):
        super()._refresh_video_devices()
        now = {d.description() for d in QMediaDevices.videoInputs()}
        if self._devices is not None and now != self._devices:
            for name in now - self._devices:
                self.log(f"Capture device connected: {name}", T.GREEN)
            for name in self._devices - now:
                self.log(f"Capture device disconnected: {name}", T.YELLOW)
            self._toast("The capture devices changed. Press Rescan devices on the Capture page to see them.")
        self._devices = now
        self.touch()

    def _rescan(self):
        super()._rescan()
        self.touch()

    def _on_active(self, active):
        super()._on_active(active)
        self.touch()

    def _update_live_stats(self):
        super()._update_live_stats()
        if not self.isMinimized():
            self.touch()

    def _system(self, d):
        self.sys_now = d
        if self.stack.currentIndex() == 0 and not self.isMinimized():
            self.pages[0].system(d)

    def _on_rec_state(self, on):
        super()._on_rec_state(on)
        self.log("Recording started" if on else "Recording stopped", T.RED if on else None)
        self.touch()
