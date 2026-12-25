# SPDX-License-Identifier: GPL-3.0-only
"""The workspaces of the new design. They show and drive the controls the app already has (the Render
Screen settings form, the Go Live controller, the monitors); none of them has a backend of its own."""
import os
import platform
import time

from PySide6.QtCore import QSize, Qt, QTimer, qVersion
from PySide6.QtGui import QColor, QGuiApplication, QPixmap
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QVBoxLayout, QWidget)

import theme as T
from amd_ccs import GlassPanel, asset, fmt_bytes
from render_screen import PANEL_ITEMS, serialize_items
from scenes import SCENES, load_scene, moving_file, render_scene
from stream_engine import find_ffmpeg
from ui_widgets import CardGrid, Gauge, OverlayEditor, Page, SceneCard, Slot, Tile, button, put_text, restyle, row
from version import VERSION

SHORTCUTS = (("Space", "Open or close the Render Screen (start or stop display capture)"), ("F11", "Fullscreen Render Screen"),
             ("F12", "Screenshot"), ("Ctrl + R", "Start or stop recording"))
SCREEN_KEYS = (("Esc", "Leave fullscreen"), ("F2", "Stats panel on or off"), ("F", "FSR upscaling on or off"),
               ("G", "Frame generation on or off"), ("H", "Panel vertical or horizontal"),
               ("D", "Panel compact or normal"), ("-  and  +", "Panel smaller or larger"), ("0", "Panel size automatic"),
               ("[  and  ]", "Panel more solid or more transparent"))


def keys_into(body, keys):
    g = QGridLayout()
    g.setVerticalSpacing(7)
    for r, (key, what) in enumerate(keys):
        g.addWidget(QLabel(key, objectName="key", alignment=Qt.AlignCenter), r, 0)
        g.addWidget(QLabel(what, objectName="muted"), r, 1)
    g.setColumnStretch(1, 1)
    body.addLayout(g)


class DashboardPage(Page):
    def __init__(self, win):
        super().__init__("Dashboard", "Everything at a glance")
        self.win = win
        grid = CardGrid(3, 330)
        self.body.addWidget(grid)

        c = grid.add(GlassPanel("Capture status"))
        self.cap_name = QLabel("", objectName="statValue")
        self.cap_name.setWordWrap(True)
        c.body.addWidget(self.cap_name)
        self.cap_lines = [QLabel("", objectName="muted") for _ in range(3)]
        for lab in self.cap_lines:
            c.body.addWidget(lab)
        self.cap_state = QLabel("")
        c.body.addWidget(self.cap_state)

        c = grid.add(GlassPanel("Stream status"))
        c.body.addWidget(QLabel("YouTube", objectName="statValue"))
        self.st_lines = [QLabel("", objectName="muted") for _ in range(2)]
        self.st_state = QLabel("")
        for lab in (self.st_lines[0], self.st_state, self.st_lines[1]):
            lab.setWordWrap(True)
            c.body.addWidget(lab)

        c = grid.add(GlassPanel("System performance · whole PC"))
        h = QHBoxLayout()
        h.setSpacing(2)
        self.gauges = {k: Gauge(n, col) for k, n, col in (("cpu", "CPU", "#ED1C24"), ("gpu", "GPU", T.ORANGE),
                                                          ("ram", "RAM", T.BLUE), ("vram", "VRAM", "#C2187A"),
                                                          ("fps", "FPS", T.GREEN))}
        for gauge in self.gauges.values():
            gauge.setMinimumWidth(56)
            h.addWidget(gauge)
        c.body.addLayout(h)

        c = grid.add(GlassPanel("Quick actions"), 3)
        h = QHBoxLayout()
        h.setSpacing(10)
        self.btn_screen = button("OPEN RENDER SCREEN", win.toggle_render, "primary", "screen", "quick")
        self.btn_live = button("GO LIVE", win.quick_live, "", "live", "quick")
        self.btn_rec = button("RECORD", win.toggle_record, "", "record", "quick")
        self.btn_shot = button("SCREENSHOT", win.screenshot, "", "camera", "quick")
        for b in (self.btn_screen, self.btn_live, self.btn_rec, self.btn_shot):
            h.addWidget(b, 1)
        c.body.addLayout(h)
        h = QHBoxLayout()
        self.btn_dash = button("YouTube details", lambda: win.live.open_dashboard(), "pill", "youtube",
                               tip="Title, visibility, description, thumbnail, scheduled streams and chat.")
        h.addWidget(button("Scene editor", lambda: win.live._open_editor(), "pill", "edit"))
        h.addWidget(self.btn_dash)
        h.addWidget(button("Output folder", lambda: os.startfile(win._out_dir()), "pill", "folder"))
        h.addStretch(1)
        c.body.addLayout(h)

        c = grid.add(GlassPanel("Recent activity"), 2)
        self.activity = QListWidget()
        self.activity.setSelectionMode(QListWidget.NoSelection)
        self.activity.setFocusPolicy(Qt.NoFocus)
        self.activity.setObjectName("activity")
        self.activity.setMinimumHeight(260)
        c.body.addWidget(self.activity)
        c = grid.add(GlassPanel("Keyboard shortcuts"))
        keys_into(c.body, SHORTCUTS)
        self.body.addStretch(1)

    def log(self, text, color):
        it = QListWidgetItem(f"{time.strftime('%H:%M:%S')}    {text}")
        it.setForeground(QColor(color or T.TEXT))
        self.activity.insertItem(0, it)
        while self.activity.count() > 30:
            self.activity.takeItem(30)

    def sync(self):
        w, live = self.win, self.win.live
        text, color = w.capture_state()
        put_text(self.cap_name, w.lbl_source.text())
        f = w.last_frame
        res = w.cmb_res.currentData()
        fps = w.cmb_fps.currentData()
        size = f"{f.width()} × {f.height()}" if f is not None and f.isValid() else f"{res[0]} × {res[1]}" if res else "—"
        for lab, t in zip(self.cap_lines, (size, f"{fps:g} FPS" if fps else "—", w.cmb_pix.currentText() or "—")):
            put_text(lab, t)
        put_text(self.cap_state, f"● {text}")
        self.cap_state.setStyleSheet(f"color: {color}; font-weight: 700;")
        signed = live.yt.signed_in
        put_text(self.st_lines[0], f"Account: {live._channel or 'connected'}" if signed else
                 "Stream key: saved" if live.edt_key.text().strip() else "Stream key: not set yet")
        put_text(self.st_state, w.stream_text())
        self.st_state.setStyleSheet(f"color: {w.stream_color()}; font-weight: 700;")
        put_text(self.st_lines[1], w.last_stream_text())
        opened, streaming = w.capturing, live.streaming
        display = w.on_display if opened else w.setup_form.for_display()
        put_text(self.btn_screen, ("STOP" if opened else "START") + " DISPLAY CAPTURE" if display else
                 "CLOSE RENDER SCREEN" if opened else "OPEN RENDER SCREEN")
        self.btn_screen.setEnabled((opened or w.setup_form.cmb_dev.currentData() is not None) and not streaming)
        self.btn_screen.setToolTip("Locked while live: closing it would cut the stream." if streaming else
                                   "The display is captured without a window of its own (Space)." if display else
                                   "The game picture opens in its own window (Space).")
        put_text(self.btn_live, "END STREAM" if streaming else "CLOSE NOW" if live.finishing else "GO LIVE" if live.btn_go.isEnabled() else w.stream_text())
        self.btn_live.setEnabled(live.btn_go.isEnabled())
        restyle(self.btn_live, "danger" if streaming else "")
        rec = live.engine.recording
        put_text(self.btn_rec, "STOP RECORDING" if rec else "RECORD")
        restyle(self.btn_rec, "recording" if rec else "")
        self.btn_rec.setEnabled(opened)
        self.btn_rec.setToolTip("" if opened else "Start the capture first.")
        self.btn_shot.setEnabled(f is not None)
        self.btn_shot.setToolTip("" if f is not None else "Start the capture first.")
        self.btn_dash.setVisible(signed)
        real = w.real_fps()
        self.gauges["fps"].set(100 * real / fps if real and fps else None, f"{real:.0f}" if real is not None else "—")

    def system(self, d):
        for key, pct in (("cpu", d.get("cpu")), ("gpu", d.get("gpu")), ("ram", d.get("ram"))):
            self.gauges[key].set(pct, "N/A" if pct is None else f"{pct:.0f}%")
        used, total = d.get("vram_used"), d.get("vram_total")
        ok = used is not None and total
        self.gauges["vram"].set(100 * used / total if ok else None, f"{100 * used / total:.0f}%" if ok else "N/A")
        self.gauges["vram"].setToolTip(f"{fmt_bytes(used)} of {fmt_bytes(total)}" if ok else "")


class FormPage(Page):
    """A page that holds controls of the Render Screen settings form, with the APPLY button."""

    def __init__(self, win, title, text):
        super().__init__(title, text)
        self.win = win
        self.slots = {}
        self.btn_apply = button("APPLY CHANGES", win.apply_render, "primary",
                                tip="Re-open the Render Screen with the settings on this page.")
        self.head.addWidget(self.btn_apply)

    def slot(self, name):
        self.slots[name] = Slot()
        return self.slots[name]

    def fill(self, form):
        for name, s in self.slots.items():
            w = getattr(form, name)
            w.setMinimumWidth(0)
            self.win.guard(w)
            s.put(w)

    def sync(self):
        self.btn_apply.setVisible(self.win.capturing)
        live = self.win.live.streaming
        self.btn_apply.setEnabled(not live and self.win.form_changed)
        self.btn_apply.setToolTip("Locked while live: applying restarts the capture." if live else
                                  "Re-open the Render Screen with the changed settings." if self.win.form_changed else
                                  "Nothing has been changed.")


class CapturePage(FormPage):
    def __init__(self, win):
        super().__init__(win, "Capture", "Choose the device and how its picture is shown")
        grid = CardGrid(2, 420)
        self.body.addWidget(grid)
        c = grid.add(GlassPanel("Source & device"))
        c.body.addWidget(row("Source type", self.slot("cmb_type")))
        c.body.addWidget(row("Device", self.slot("cmb_dev")))
        self.lbl_state = QLabel("")
        c.body.addWidget(row("Status", self.lbl_state))
        c.body.addWidget(button("Rescan devices", win._rescan, "", "refresh",
                                tip="Look again for capture cards, webcams, audio devices and screens."))
        c = grid.add(GlassPanel("Video settings"))
        c.body.addWidget(row("Resolution", self.slot("cmb_res")))
        c.body.addWidget(row("FPS / Hz", self.slot("cmb_fps")))
        c.body.addWidget(row("Video format", self.slot("cmb_pix")))
        c.body.addWidget(self.slot("lbl_cardmax"))
        c = grid.add(GlassPanel("Render Screen window"))
        c.body.addWidget(row("Display", self.slot("cmb_screen")))
        c.body.addWidget(row("Window", self.slot("cmb_mode")))
        c.body.addWidget(row("Drawing GPU", self.slot("cmb_rgpu")))
        c.body.addWidget(self.slot("lbl_card"))
        self.btn_open = button("OPEN RENDER SCREEN", win.toggle_render, "primary", "screen", "quick")
        c.body.addWidget(self.btn_open)
        c = grid.add(GlassPanel("Advanced processing"))
        c.body.addWidget(row("Upscaling", self.slot("cmb_fsr")))
        c.body.addWidget(row("Sharpness", self.slot("sld_sharp"), self.slot("lbl_sharp")))
        c.body.addWidget(row("Frame generation", self.slot("cmb_fgen")))
        note = QLabel("For your screen only. The stream and recordings always get the original picture.", objectName="small")
        note.setWordWrap(True)
        c.body.addWidget(note)
        self.body.addStretch(1)

    def sync(self):
        super().sync()
        text, color = self.win.capture_state()
        put_text(self.lbl_state, f"● {text}")
        self.lbl_state.setStyleSheet(f"color: {color}; font-weight: 700;")
        dash = self.win.pages[0].btn_screen
        put_text(self.btn_open, dash.text())
        self.btn_open.setEnabled(dash.isEnabled())
        self.btn_open.setToolTip(dash.toolTip())


class AudioPage(FormPage):
    def __init__(self, win):
        super().__init__(win, "Audio", "What you hear, and what the stream and recordings hear")
        grid = CardGrid(2, 420)
        self.body.addWidget(grid)
        self.status = {}
        for key, title, label in (("cmb_ain", "Audio input", "Input device"), ("cmb_aout", "Audio output", "Output device")):
            c = grid.add(GlassPanel(title))
            c.body.addWidget(row(label, self.slot(key)))
            self.status[key] = QLabel("", objectName="muted")
            c.body.addWidget(row("Status", self.status[key]))
        c = grid.add(GlassPanel("Audio control"), 2)
        c.body.addWidget(row("Volume", win.sld_vol, win.lbl_vol, win.chk_mute))
        win.lbl_vol.setFixedWidth(44)
        win.guard(win.sld_vol)
        note = QLabel("Volume and mute change only what you hear on this PC. Viewers and recordings always get the "
                      "full sound of the input device.", objectName="small")
        note.setWordWrap(True)
        c.body.addWidget(note)
        self.body.addStretch(1)

    def sync(self):
        super().sync()
        for key, lab in self.status.items():
            d = self.slots[key].widget.currentData()
            if d is None:
                put_text(lab, "No sound" if key == "cmb_ain" else "No output device found")
                continue
            here = any(x.id() == d.id() for x in (QMediaDevices.audioInputs() if key == "cmb_ain" else QMediaDevices.audioOutputs()))
            f = d.preferredFormat()
            put_text(lab, f"● Connected · {f.sampleRate() / 1000:g} kHz · "
                          f"{ {1: 'mono', 2: 'stereo'}.get(f.channelCount(), f'{f.channelCount()} channels')}"
                     if here else "● Disconnected: press Rescan devices on the Capture page")
            lab.setStyleSheet(f"color: {T.GREEN if here else T.RED};")


class StreamingPage(Page):
    def __init__(self, win):
        super().__init__("Streaming", "Set up once, then go live with one button")
        self.win = win
        L = self.live = win.live
        for w in (L.cmb_shape, L.cmb_out, L.cmb_ofps, L.cmb_codec, L.cmb_kbps, L.cmb_rc, L.cmb_akbps, L.cmb_gpu, L.cmb_logo, L.cmb_lsize, L.cmb_lop, L.cmb_scene, L.cmb_cover, L.cmb_back, L.cmb_pout, L.cmb_pfps, L.cmb_pkbps, *L.kick.boxes):
            win.guard(w)
        cols = CardGrid(2, 430)
        self.body.addWidget(cols)
        left, right = QWidget(), QWidget()
        for side in (left, right):
            v = QVBoxLayout(side)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(12)
            cols.add(side)

        # ---- go live
        c = GlassPanel("Go live")
        right.layout().addWidget(c)
        c.body.addWidget(L.lbl_state)
        restyle(L.btn_go, look="large")
        c.body.addWidget(L.btn_go)
        c.body.addWidget(L.lbl_next)
        g = QGridLayout()
        g.setSpacing(8)
        self.tiles = {n: Tile(n) for n in ("Sending FPS", "Video bitrate", "Data sent", "Repeated frames", "Skipped frames",
                                           "Duration", "Visibility", "Live on")}
        for i, t in enumerate(self.tiles.values()):
            g.addWidget(t, i // 4, i % 4)
        for i in range(4):
            g.setColumnStretch(i, 1)
        c.body.addLayout(g)
        c.body.addWidget(L.lbl_stats)
        h = QHBoxLayout()
        for b in (L.btn_dash, L.btn_watch, L.btn_watch2, L.btn_studio):
            h.addWidget(b)
        c.body.addLayout(h)

        # ---- scenes while live
        c = GlassPanel("Live scene controls")
        right.layout().addWidget(c)
        self.lbl_scene = QLabel("", objectName="muted")
        self.lbl_scene.setWordWrap(True)
        c.body.addWidget(self.lbl_scene)
        g = QGridLayout()
        g.setSpacing(8)
        self.scene_btns = {}
        for i, (kind, name) in enumerate(SCENES):
            b = button(name, lambda k=kind: win.pick_scene(k), look="quick")
            b.setCheckable(True)
            self.scene_btns[kind] = b
            g.addWidget(b, i // 3, i % 3)
        c.body.addLayout(g)
        c.body.addWidget(L.chk_mute)

        c = GlassPanel("Encoder", right_widget=L.btn_test)
        right.layout().addWidget(c)
        c.body.addWidget(L.lbl_enc)
        c.body.addWidget(L.lbl_test)
        right.layout().addStretch(1)

        # ---- left: account, details, extras
        c = GlassPanel("Account")
        left.layout().addWidget(c)
        c.body.addWidget(row("Stream to", L.kick.cmb_dest))
        self.row_key = row("Stream key", L.edt_key, L.btn_key)
        c.body.addWidget(self.row_key)
        self.row_pkey = row("Portrait key", L.edt_pkey)
        c.body.addWidget(self.row_pkey)
        h = QHBoxLayout()
        h.addWidget(L.lbl_account, 1)
        h.addWidget(L.btn_sign)
        c.body.addLayout(h)
        c.body.addWidget(L.btn_setup)
        c.body.addWidget(L.lbl_hint)
        self.kick_card = c = GlassPanel("Kick")
        left.layout().addWidget(c)
        c.body.addWidget(L.kick.form)

        c = GlassPanel("Stream settings")
        left.layout().addWidget(c)
        for name, w in (("Shape", L.cmb_shape), ("Resolution", L.cmb_out),
                        ("Frame rate", L.cmb_ofps), ("Video format", L.cmb_codec), ("Video bitrate", L.cmb_kbps), ("Bitrate mode", L.cmb_rc), ("Audio bitrate", L.cmb_akbps),
                        ("Encoding GPU", L.cmb_gpu)):
            c.body.addWidget(row(name, w))

        c = GlassPanel("Portrait · dual output")
        left.layout().addWidget(c)
        c.body.addWidget(L.chk_dual)
        self.lbl_dual = QLabel("Goes live twice at once: the normal landscape stream and a portrait one for phones, each with "
                               "its own page and chat.", objectName="small")
        self.lbl_dual.setWordWrap(True)
        c.body.addWidget(self.lbl_dual)
        self.dual_rows = [row("Resolution", L.cmb_pout), row("Frame rate", L.cmb_pfps), row("Video bitrate", L.cmb_pkbps)]
        self.row_cover, self.row_back = row("Scale", L.cmb_cover), row("Empty space", L.cmb_back)
        for r in (self.row_cover, self.row_back, *self.dual_rows):
            c.body.addWidget(r)
        c.body.addWidget(L.lbl_dual)
        c.body.addWidget(L.chk_dprev)
        c.body.addWidget(L.dual_preview)

        c = GlassPanel("Stream configuration")
        left.layout().addWidget(c)
        c.body.addWidget(L.chk_direct)
        self.lbl_direct = QLabel("", objectName="small")
        self.lbl_direct.setWordWrap(True)
        c.body.addWidget(self.lbl_direct)
        self.extra_rows = [row("Logo", L.cmb_logo, L.btn_logo), row("Logo size", L.cmb_lsize), row("Logo opacity", L.cmb_lop),
                           row("Scene", L.cmb_scene, L.btn_scene_edit)]
        for r in self.extra_rows:
            c.body.addWidget(r)
        self.extra_rows.append(L.chk_preview)
        c.body.addWidget(L.chk_preview)
        c.body.addWidget(L.logo_preview)               # L.show_preview decides when it is there
        left.layout().addStretch(1)
        self.body.addStretch(1)
        self.lockable = [(w, w.toolTip()) for w in (L.cmb_shape, L.cmb_out, L.cmb_ofps, L.cmb_codec, L.cmb_kbps, L.cmb_rc, L.cmb_akbps, L.cmb_gpu, L.chk_direct,
                                                    L.cmb_logo, L.btn_logo, L.cmb_lsize, L.cmb_lop, L.chk_preview, L.edt_key, L.btn_test,
                                                    L.btn_sign, L.chk_dual, L.cmb_cover, L.cmb_back, L.cmb_pout, L.cmb_pfps, L.cmb_pkbps, L.edt_pkey, L.chk_dprev, L.kick.cmb_dest,
                                                    L.kick.edt_server, L.kick.edt_key, L.kick.cmb_kbps, L.kick.btn_sign)]

    def sync(self):
        L = self.live
        direct, signed = L.chk_direct.isChecked(), L.yt.signed_in
        self.row_key.setVisible(not signed and not L.kick.only)
        self.kick_card.setVisible(L.kick.on)
        dual = L.dual
        self.row_pkey.setVisible(dual and not signed)
        self.row_cover.setVisible(L.portrait)
        self.row_back.setVisible(L.portrait and L.cmb_cover.currentData() != 100)
        for r in self.dual_rows:
            r.setVisible(dual)
        for r in self.extra_rows:
            r.setVisible(not direct)
        put_text(self.lbl_direct, "The captured picture goes straight to the encoder, untouched. Untick to use a logo and "
                 "waiting scenes." if direct else "The logo and scenes below are added to the stream and recordings.")
        restyle(L.btn_go, "danger" if L.streaming else "primary")
        if L.btn_go.text() == "…":
            L.btn_go.setText(L.lbl_state.text())
        running = not L.idle or L._busy or L.finishing
        why = "Locked while live. End the stream to change this." if L.streaming else "Locked while recording. Stop it to change this."
        for w, tip in self.lockable:
            if w.isEnabled():
                t = tip
            elif running:
                t = why
            elif L.kick.only and w in (L.cmb_shape, L.cmb_codec, L.cmb_kbps, L.cmb_rc, L.chk_dual):
                t = "Kick gets landscape H.264 at a constant bitrate. Its bitrate is in the Kick box."
            elif w is L.cmb_shape:
                t = "With Dual output on, this stream is the landscape one."
            else:
                t = tip
            if w is not L.btn_logo and w.toolTip() != t:
                w.setToolTip(t)
        on_air = L.streaming and L.engine.state == "live"
        now = L.cmb_scene.currentData()
        for kind, b in self.scene_btns.items():
            b.setChecked(kind == now)
            b.setEnabled(not direct)
            b.setToolTip("Scenes are off in Direct stream. Untick it under Stream configuration before going live." if direct else "")
        L.chk_mute.setVisible(True)
        L.chk_mute.setEnabled(not direct)
        put_text(self.lbl_scene, "Direct stream is on: viewers always see the game, so scenes are off." if direct else
                 f"Viewers see: {dict(SCENES)[now]}" if on_air else f"The stream will start with: {dict(SCENES)[now]}")
        t = self.tiles
        if on_air:
            s = int(time.time() - L.engine.started_at)
            t["Duration"].set(f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if L.engine.started_at else "—")
            t["Visibility"].set(L.broadcast["privacy"].upper() if L.broadcast else "PUBLIC" if L.kick.only else "STREAM KEY")
            t["Live on"].set({"youtube": "YouTube", "kick": "Kick"}.get(L.kick.cmb_dest.currentData()) or
                             ("YouTube + Kick" if L.engine3.active else "YouTube"))
            t["Live on"].setToolTip(L.yt_line)
        else:
            for tile in t.values():
                tile.set("—")

    def stats(self, s):
        t = self.tiles
        t["Sending FPS"].set(f"{s.get('fps', 0):.0f}")
        t["Video bitrate"].set(f"{s.get('kbps', 0) / 1000:.1f} Mbps")
        t["Data sent"].set(f"{s.get('bytes', 0) / 1048576:.0f} MB")
        t["Repeated frames"].set(str(s.get("repeated", 0)))
        t["Skipped frames"].set(str(s.get("skipped", 0)))


class YouTubePage(Page):
    """What YouTube shows about the stream. Only there while signed in."""

    def __init__(self, win):
        super().__init__("YouTube", "What viewers see about your stream. Saved as you type and used by the next Go Live")
        self.panel = win.live.youtube_panel()
        for w in self.panel.boxes:
            win.guard(w)
        self.body.addWidget(self.panel)
        self.body.addStretch(1)

    def sync(self):
        pass                                 # the Go Live code refreshes the panel itself


class OverlayPage(FormPage):
    GROUPS = (("cap", "Capture"), ("out", "Output"), ("frames", "Frames"), ("gpu", "GPU"), ("cpu", "CPU"),
              ("hw", "Hardware"), ("graph", "Graphs"))

    def __init__(self, win):
        super().__init__(win, "Overlay", "The stats panel on your Render Screen. Changes show at once; viewers never see it")
        self.btn_apply.hide()
        self.timer = QTimer(self, singleShot=True, interval=30, timeout=self.apply)
        self._quiet = False
        grid = CardGrid(3, 320)
        self.body.addWidget(grid)
        left, right = QWidget(), QWidget()
        for side, span in ((left, 2), (right, 1)):
            v = QVBoxLayout(side)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(12)
            grid.add(side, span)

        def card(side, title):
            p = GlassPanel(title)
            side.layout().addWidget(p)
            return p
        c = card(left, "Preview · drag to move, drag the round handle to resize")
        self.editor = OverlayEditor()
        self.editor.moved.connect(lambda v: self.win.setup_form.sync("rs_corner", v))
        self.editor.resized.connect(lambda v: self.win.setup_form.sync("rs_scale", v))
        c.body.addWidget(self.editor)
        c = card(right, "Panel settings")
        c.body.addWidget(self.slot("chk_stats"))
        for label, name in (("Preset", "cmb_preset"), ("Position", "cmb_corner"), ("Layout", "cmb_layout"),
                            ("Density", "cmb_density"), ("Size", "cmb_size")):
            c.body.addWidget(row(label, self.slot(name), width=100))
        c.body.addWidget(row("Transparency", self.slot("sld_alpha"), self.slot("lbl_alpha"), width=100))
        c.body.addWidget(row("GPU shown", self.slot("cmb_sgpu"), width=100))
        c = card(left, "Statistics")
        g = QGridLayout()
        g.setHorizontalSpacing(18)
        g.setVerticalSpacing(10)
        self.checks = {}
        for i, (key, name) in enumerate(self.GROUPS):
            v = QVBoxLayout()
            v.setSpacing(5)
            v.addWidget(QLabel(name.upper(), objectName="panelTitle"))
            for k, text, grp in PANEL_ITEMS:
                if grp == key:
                    chk = QCheckBox(_nice(text))
                    chk.toggled.connect(lambda on, k=k: self._tick(k, on))
                    self.checks[k] = chk
                    v.addWidget(chk)
            v.addStretch(1)
            g.addLayout(v, i // 4, i % 4)
        c.body.addLayout(g)
        c = card(right, "Order · drag to reorder")
        right.layout().setStretchFactor(c, 1)
        c.outer.setStretch(1, 1)
        c.outer.setStretch(2, 0)
        c.body.addWidget(self.slot("lst_items"))
        h = QHBoxLayout()
        h.setSpacing(6)
        for text, fn, tip in (("▲", lambda: win.setup_form._move_item(-1), "Move up"),
                              ("▼", lambda: win.setup_form._move_item(1), "Move down"),
                              ("All", lambda: win.setup_form._check_all(True), "Show every statistic"),
                              ("None", lambda: win.setup_form._check_all(False), "Hide every statistic"),
                              ("Reset", lambda: win.setup_form._apply_preset("FULL"), "Back to the FULL preset")):
            h.addWidget(button(text, fn, "pill", tip=tip), 1)
        c.body.addLayout(h)
        self.body.addStretch(1)

    def fill(self, form):
        super().fill(form)
        go = lambda *_a: self.timer.start()
        form.chk_stats.toggled.connect(go)
        for c in (form.cmb_layout, form.cmb_density, form.cmb_corner, form.cmb_size, form.cmb_preset):
            c.currentIndexChanged.connect(go)
        form.sld_alpha.valueChanged.connect(go)
        m = form.lst_items.model()
        for sig in (m.dataChanged, m.rowsInserted, m.rowsRemoved, m.rowsMoved, m.modelReset):
            sig.connect(go)
        go()

    def _tick(self, key, on):
        if self._quiet:
            return
        lst = self.win.setup_form.lst_items
        for i in range(lst.count()):
            if lst.item(i).data(Qt.UserRole) == key:
                lst.item(i).setCheckState(Qt.Checked if on else Qt.Unchecked)

    def apply(self):
        """Keep the panel's settings, and show them in the preview and on the open Render Screen."""
        f, s = self.win.setup_form, self.win.settings
        items = f.current_items()
        vals = {"rs_stats": f.chk_stats.isChecked(), "rs_alpha": f.sld_alpha.value(), "rs_corner": f.cmb_corner.currentData(),
                "rs_orient": f.cmb_layout.currentData(), "rs_density": f.cmb_density.currentData(),
                "rs_scale": f.cmb_size.currentData(), "rs_preset": f.cmb_preset.currentData(), "rs_items": serialize_items(items)}
        for k, v in vals.items():
            s.setValue(k, v)
        self._quiet = True
        for key, on in items:
            self.checks[key].setChecked(on)
            self.checks[key].setEnabled(vals["rs_stats"])
        self._quiet = False
        e = self.editor
        e.shown = vals["rs_stats"]
        r = self.win.render
        for p in [e.panel] + ([r.panel] if r is not None else []):
            p.set_items(items)
            p.set_transparency(vals["rs_alpha"])
            p.set_orientation(vals["rs_orient"])
            p.set_density(vals["rs_density"])
        e.set_place(vals["rs_corner"])
        e.set_size_mode(vals["rs_scale"])
        if r is not None:
            r.show_stats = vals["rs_stats"]
            r.set_size_mode(vals["rs_scale"])
            r.set_corner(vals["rs_corner"])

    def sync(self):
        w, e = self.win, self.editor
        if w.render is not None:
            size = w.render.size()
        else:
            screens = QGuiApplication.screens()
            i = w.setup_form.cmb_screen.currentData() or 0
            geo = screens[min(i, len(screens) - 1)]
            full = w.setup_form.cmb_mode.currentData() == "FULLSCREEN"
            a = geo.availableGeometry()
            size = geo.geometry().size() if full else QSize(min(1600, a.width() - 80), min(930, a.height() - 80))
        e.set_target(size)
        p = e.panel
        if not p.hw and w.hw:
            p.set_hw(w.hw)
        p.push_system(w.sys_now)
        if w.render is not None:
            p.fsr_text, p.fgen_text = w.render.panel.fsr_text, w.render.panel.fgen_text
            p.push_capture(w.capture_metrics(time.perf_counter()))
        else:
            f = w.setup_form
            p.fsr_text = "OFF" if f.cmb_fsr.currentData() == "OFF" else "ON"
            p.fgen_text = "OFF" if f.cmb_fgen.currentData() == "OFF" else "ON"
            p.push_capture({"target": w.cmb_fps.currentData() or 0})   # nothing is measured: values show a dash


def _nice(text):
    """'HARDWARE · CPU NAME' -> 'CPU name'"""
    text = text.split("· ")[-1]
    keep = {"FPS", "GPU", "CPU", "RAM", "VRAM", "FSR", "1%"}
    words = [w if w in keep or w.startswith("CPU") else w.lower() for w in text.split(" ")]
    return " ".join([words[0] if words[0] in keep else words[0][:1].upper() + words[0][1:]] + words[1:])


class ScenesPage(Page):
    def __init__(self, win):
        super().__init__("Scenes", "What viewers see instead of the game. Click a scene to switch, also while live")
        self.win = win
        self._frames = {}
        self._drawn = {}
        self.notice = QFrame(objectName="notice")
        h = QHBoxLayout(self.notice)
        h.setContentsMargins(12, 8, 12, 8)
        self.lbl_notice = QLabel("", objectName="muted")
        self.lbl_notice.setWordWrap(True)
        h.addWidget(self.lbl_notice, 1)
        self.btn_allow = button("Turn on scenes", lambda: win.live.chk_direct.setChecked(False), "pill")
        h.addWidget(self.btn_allow)
        self.body.addWidget(self.notice)
        grid = CardGrid(3, 290)
        self.body.addWidget(grid)
        self.cards = {}
        for kind, name in SCENES:
            self.cards[kind] = grid.add(SceneCard(kind, name, win.pick_scene, self.edit, win.live.set_scene_logo))
        self.cards["game"].thumb.setPixmap(T.pixmap("game", 64, T.PURPLE))
        self.cards["game"].thumb.setToolTip("The live game picture. It is only shown on the Render Screen.")
        self.body.addStretch(1)

    def edit(self, kind):
        self.win.live._open_editor()
        self.win.live.editor.open_scene(kind)

    def sync(self):
        L = self.win.live
        direct = L.chk_direct.isChecked()
        locked = not L.chk_direct.isEnabled()
        self.notice.setVisible(direct)
        put_text(self.lbl_notice, "Direct stream is on, so viewers always see the untouched game picture and scenes are off."
                 + (" It can be changed when you are not live or recording." if locked else ""))
        self.btn_allow.setEnabled(not locked)
        now, air = L.cmb_scene.currentData(), L.streaming and L.engine.state == "live"
        for kind, card in self.cards.items():
            card.set_active(kind == now, kind == now and air)
            card.btn_show.setEnabled(not direct and kind != now)
            put_text(card.btn_show, "Switch to this scene" if air else "Start with this scene")
            card.btn_show.setToolTip("Scenes are off while Direct stream is on." if direct else "")
            if kind != "game":
                self._draw(kind, card)

    def _draw(self, kind, card):
        """The scene's real picture, drawn again only when its settings or the card's width changed."""
        L = self.win.live
        cfg = load_scene(L.s, kind)
        if card.chk_logo.isChecked() != cfg["logo_on"]:
            card.chk_logo.blockSignals(True)
            card.chk_logo.setChecked(cfg["logo_on"])
            card.chk_logo.blockSignals(False)
        game_logo = L.game_logo()
        video = moving_file(kind, cfg)
        if video and video not in self._frames:
            self._frames[video] = None
            L.video_frame(video, lambda pic: (self._frames.__setitem__(video, pic), self.win.touch()))
        key = (str(cfg), L.scene_logo(), str(game_logo), self._frames.get(video) is not None)
        if self._drawn.get(kind) == key:
            return
        self._drawn[kind] = key
        m = cfg["minutes"]
        img = None
        if kind != "video" or video:
            img = render_scene(kind, 800, 450, cfg, L.scene_logo(), (m // 10, m % 10, 0, 0) if m else None,
                               video_frame=self._frames.get(video), game_logo=game_logo)
        if img is None:
            card.picture(None)
            card.thumb.setPixmap(QPixmap())
            card.thumb.setText("No video chosen" if kind == "video" else "No picture chosen")
            return
        card.picture(QPixmap.fromImage(img))


class PerformancePage(Page):
    def __init__(self, win):
        super().__init__("Performance", "Measured on the whole PC. A dash or N/A means it cannot be measured")
        self.win = win
        grid = CardGrid(3, 320)
        self.body.addWidget(grid)
        video = win._build_stream_panel()
        g = QGridLayout()
        g.setSpacing(8)
        self.tiles = {n: Tile(n) for n in ("Dropped frames", "Hitches", "1% low")}
        for i, t in enumerate(self.tiles.values()):
            g.addWidget(t, 0, i)
            g.setColumnStretch(i, 1)
        video.body.addLayout(g)
        net, disk = win._build_io_panel(), GlassPanel("Disk · whole PC")
        net.title.setText("NETWORK · WHOLE PC")
        disk.body.addWidget(win.disk_row)
        disk.body.addWidget(win.disk_detail)
        for p in (video, win._build_cpu_panel(), win._build_gpu_panel(), win._build_mem_panel(), net, disk):
            grid.add(p)
        self.body.addStretch(1)

    def sync(self):
        w, t = self.win, self.tiles
        if w.camera is None or not w.frames_total:
            for tile in t.values():
                tile.set("—")
            return
        m = w.capture_metrics(time.perf_counter())
        t["Dropped frames"].set("—" if m["dropped"] is None else str(m["dropped"]))
        t["Hitches"].set(str(m["hitches"]))
        t["1% low"].set(f"{m['low1']:.1f}" if m["low1"] else "—")


class SettingsPage(Page):
    def __init__(self, win):
        super().__init__("Settings", "Everything is saved by itself")
        self.win = win
        grid = CardGrid(2, 420)
        self.body.addWidget(grid)
        c = grid.add(GlassPanel("Appearance"))
        lab = QLabel("Both designs use the same settings, stream and recordings. Switch as often as you like.", objectName="muted")
        lab.setWordWrap(True)
        c.body.addWidget(lab)
        h = QHBoxLayout()
        new = button("New design", None, look="quick")
        new.setCheckable(True)
        new.setChecked(True)
        new.clicked.connect(lambda: new.setChecked(True))
        self.btn_old = button("Classic design", lambda: win.change_ui("old"), look="quick",
                              tip="Opens the old window in place of this one. Its 'Try the new UI' button brings you back.")
        h.addWidget(new, 1)
        h.addWidget(self.btn_old, 1)
        c.body.addLayout(h)

        c = grid.add(GlassPanel("Start-up"))
        self.chk_auto = QCheckBox("Open the Render Screen when the app starts")
        self.chk_auto.setChecked(str(win.settings.value("start_render", "false")).lower() == "true")
        self.chk_auto.toggled.connect(lambda on: win.settings.setValue("start_render", "true" if on else "false"))
        c.body.addWidget(self.chk_auto)
        self.lbl_dev = QLabel("", objectName="muted")
        c.body.addWidget(row("Capture device", self.lbl_dev, button("Change", lambda: win.go(1), "pill")))

        c = grid.add(GlassPanel("Folders"), 2)
        self.paths = {}
        for kind, name in (("rec", "Recordings"), ("shot", "Screenshots")):
            lab = self.paths[kind] = QLabel("", objectName="muted")
            lab.setWordWrap(True)
            c.body.addWidget(row(name, lab, button("Change…", lambda k=kind: self.choose(k), "pill"),
                                 button("Default", lambda k=kind: self.keep(k, ""), "pill"),
                                 button("Open", lambda k=kind: os.startfile(win._out_dir(k)), "pill", "folder")))

        c = grid.add(GlassPanel("Keyboard shortcuts"))
        keys_into(c.body, SHORTCUTS)
        c = grid.add(GlassPanel("Keys on the Render Screen"))
        keys_into(c.body, SCREEN_KEYS)

        c = grid.add(GlassPanel("About CaptureStream"), 2)
        h = QHBoxLayout()
        logo = QLabel()
        pm = QPixmap(asset("CaptureStream.png"))
        if not pm.isNull():
            dpr = win.devicePixelRatioF()
            pm = pm.scaledToHeight(int(64 * dpr), Qt.SmoothTransformation)
            pm.setDevicePixelRatio(dpr)
            logo.setPixmap(pm)
        h.addWidget(logo)
        v = QVBoxLayout()
        v.addWidget(QLabel(f"Capture<span style='color:{T.PINK}'>Stream</span> {VERSION}", objectName="brand"))
        v.addWidget(QLabel("CAPTURE  •  STREAM  •  RECORD  •  MONITOR", objectName="panelTitle"))
        v.addWidget(QLabel(f"FFmpeg: {find_ffmpeg() or 'not found'}\nQt {qVersion()} · Python {platform.python_version()}",
                           objectName="small"))
        v.addWidget(QLabel("Free software under the GNU General Public License, version 3. It comes with no warranty.\n"
                           "See LICENSE and THIRD-PARTY-NOTICES.md, which come with the app.", objectName="small"))
        h.addLayout(v, 1)
        c.body.addLayout(h)
        self.body.addStretch(1)

    def choose(self, kind):
        path = QFileDialog.getExistingDirectory(self.win, "Choose a folder", self.win._out_dir(kind))
        if path:
            self.keep(kind, path)

    def keep(self, kind, path):
        self.win.settings.setValue(f"{kind}_dir", path)
        self.sync()

    def sync(self):
        put_text(self.lbl_dev, self.win.setup_form.cmb_dev.currentText())
        for kind, lab in self.paths.items():
            put_text(lab, self.win._out_dir(kind))
        busy = not self.win.live.idle
        self.btn_old.setEnabled(not busy)
        self.btn_old.setToolTip("End the stream or recording first." if busy else
                                "Opens the old window in place of this one. Its 'Try the new UI' button brings you back.")
