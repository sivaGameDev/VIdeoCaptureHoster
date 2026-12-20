# SPDX-License-Identifier: GPL-3.0-only
"""Start-up setup dialog and the "Render Screen" output window with its stats panel."""
import time
from collections import deque

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QImage, QKeySequence, QLinearGradient, QPainter, \
    QPen, QShortcut
from PySide6.QtMultimedia import QMediaDevices, QVideoFrameFormat
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from display_capture import is_display, video_devices
from fsr_view import FsrVideoView
from gpus import drawing_corner, label, list_gpus, screen_gpus, windows_start_at
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QListWidget, QListWidgetItem, QPushButton, QSlider, QVBoxLayout, QWidget)

MONO = "Consolas"
C_BG = QColor(17, 15, 28, 240)
C_BORDER = QColor(52, 46, 78)
C_LABEL = QColor(208, 204, 224)
C_VALUE = QColor(242, 242, 248)
C_DIM = QColor(141, 136, 166)
C_CYAN = QColor(79, 227, 255)
C_ORANGE = QColor(255, 179, 71)
C_GREEN = QColor(74, 222, 128)
C_PINK = QColor(255, 92, 160)
C_TEAL = QColor(45, 212, 191)

PIXFMT_NAMES = {
    QVideoFrameFormat.PixelFormat.Format_NV12: "NV12 (raw)",
    QVideoFrameFormat.PixelFormat.Format_YUYV: "YUY2 (raw)",
    QVideoFrameFormat.PixelFormat.Format_UYVY: "UYVY (raw)",
    QVideoFrameFormat.PixelFormat.Format_Jpeg: "MJPEG (compressed)",
}
PIXFMT_PREF = list(PIXFMT_NAMES)

# Every item the stats panel can show: (key, name in the setup list, group).
# A divider is drawn wherever two neighbouring visible items belong to different groups.
PANEL_ITEMS = [
    ("fps", "FPS", "cap"), ("frame", "FRAME TIME", "cap"), ("low1", "1% LOW", "cap"),
    ("longest", "LONGEST FRAME", "cap"), ("hitches", "HITCHES", "cap"),
    ("output", "OUTPUT RESOLUTION", "out"), ("fsr", "FSR 1 UPSCALING", "out"), ("fgen", "FRAME GENERATION", "out"), ("target", "TARGET FPS", "out"), ("format", "FORMAT", "out"),
    ("audio", "AUDIO", "out"),
    ("dropped", "DROPPED FRAMES", "frames"), ("frames", "FRAMES RECEIVED", "frames"),
    ("gpu", "GPU USAGE", "gpu"), ("decode", "VIDEO DECODE", "gpu"), ("vram", "VRAM", "gpu"),
    ("shared", "SHARED GPU MEMORY", "gpu"),
    ("cpu", "CPU USAGE", "cpu"), ("cpu_clock", "CPU CLOCK", "cpu"), ("free_ram", "FREE RAM", "cpu"),
    ("ram_page", "RAM + PAGE FILE LEFT", "cpu"),
    ("hw_cpu", "HARDWARE · CPU NAME", "hw"), ("hw_clock", "HARDWARE · CPU CLOCK/THREADS", "hw"),
    ("hw_ram", "HARDWARE · RAM", "hw"), ("hw_gpu", "HARDWARE · GPU", "hw"),
    ("g_frame", "GRAPH · FRAME MS", "graph"), ("g_fps", "GRAPH · FPS", "graph"), ("g_cpu", "GRAPH · CPU", "graph"),
    ("g_ram", "GRAPH · RAM", "graph"), ("g_vram", "GRAPH · VRAM", "graph"),
]
ITEM_NAME = {k: n for k, n, _ in PANEL_ITEMS}
ITEM_GROUP = {k: g for k, _, g in PANEL_ITEMS}
DEFAULT_KEYS = [k for k, _, _ in PANEL_ITEMS]
PRESETS = {
    "FULL": DEFAULT_KEYS,
    "PERFORMANCE": ["fps", "frame", "low1", "longest", "hitches", "dropped", "g_frame", "g_fps"],
    "MINIMAL": ["fps", "frame", "low1"],
    "SYSTEM": ["cpu", "cpu_clock", "free_ram", "gpu", "vram", "g_cpu", "g_ram", "g_vram"],
    "HARDWARE": ["hw_cpu", "hw_clock", "hw_ram", "hw_gpu", "cpu", "gpu"],
}
CORNERS = ["TOP LEFT", "TOP CENTER", "TOP RIGHT", "BOTTOM LEFT", "BOTTOM CENTER", "BOTTOM RIGHT"]
LAYOUTS = ["VERTICAL", "HORIZONTAL"]
DENSITIES = ["COMPACT", "NORMAL"]
# spacing per density: row heights, fonts, padding, graph boxes and column widths
DENSITY = {
    "NORMAL": dict(W=292, row=16.5, sep=9, small=13.5, graph=40, strip=19.5, graph_box=34, strip_box=16,
                   strip_lab=64, font=12, font_s=10, ls=0.6, pad_x=11, pad_top=15, pad_bot=4, pad_bot_h=6,
                   gap=23, sep_off=3, row_rise=2, cols=(180, 230, 250)),
    "COMPACT": dict(W=226, row=12, sep=5, small=10.5, graph=27, strip=13, graph_box=23, strip_box=11,
                    strip_lab=46, font=10, font_s=9, ls=0.2, pad_x=7, pad_top=9, pad_bot=3, pad_bot_h=4,
                    gap=13, sep_off=2, row_rise=1, cols=(140, 180, 200)),
}
SIZES = ["AUTO", "75%", "100%", "125%", "150%", "175%", "200%"]


def auto_scale(window_height):
    """Panel scale that follows the Render Screen height (1.0 at ~1000 px tall)."""
    return max(0.75, min(2.0, window_height / 1000.0))


def preset_items(name):
    """[(key, shown)] with the preset's items first (in its order), the rest hidden."""
    keys = PRESETS.get(name, DEFAULT_KEYS)
    return [(k, True) for k in keys] + [(k, False) for k in DEFAULT_KEYS if k not in keys]


def parse_items(text):
    """Read the saved 'key:1,key:0,...' list; unknown keys are dropped, new ones added hidden."""
    if not text:
        return preset_items("FULL")
    out, seen = [], set()
    for part in str(text).split(","):
        k, _, v = part.partition(":")
        if k in ITEM_NAME and k not in seen:
            out.append((k, v != "0"))
            seen.add(k)
    out += [(k, k in ("fsr", "fgen")) for k in DEFAULT_KEYS if k not in seen]  # new lines start visible
    return out


def serialize_items(items):
    return ",".join(f"{k}:{1 if on else 0}" for k, on in items)


CAPTURE_WORDS = ("capture", "usb3 video", "hdmi", "elgato", "avermedia", "cam link", "game", "video")
WEBCAM_WORDS = ("webcam", "web cam", "camera", "cam", "facetime", "integrated")

SETUP_STYLE = f"""
QDialog#setup {{ background: #110F1C; }}
QDialog#setup * {{ font-family: '{MONO}'; font-size: 10pt; color: #D0CCE0; }}
QLabel#h1 {{ font-size: 13pt; font-weight: 700; color: white; }}
QLabel#step {{ color: #8D88A6; font-size: 8.5pt; }}
QLabel#sec {{ color: #4FE3FF; font-size: 8.5pt; font-weight: 700; padding-top: 6px; }}
QFrame#line {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #FF5CA0, stop:0.5 #A78BFA, stop:1 #4FE3FF);
               min-height: 3px; max-height: 3px; border: none; }}
QComboBox {{ background: #1B1830; border: 1px solid #342E4E; border-radius: 3px; padding: 5px 8px; }}
QComboBox:hover {{ border-color: #4FE3FF; }}
QComboBox QAbstractItemView {{ background: #1B1830; selection-background-color: #FF5CA0;
                               border: 1px solid #342E4E; }}
QPushButton {{ background: #1B1830; border: 1px solid #342E4E; border-radius: 3px; padding: 8px 16px;
               font-weight: 700; }}
QPushButton:hover {{ border-color: #4FE3FF; }}
QPushButton#go {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #FF5CA0, stop:1 #4FE3FF);
                  color: #110F1C; border: none; }}
QPushButton#go:disabled {{ background: #2A2640; color: #5A5670; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid #342E4E; background: #1B1830; }}
QCheckBox::indicator:checked {{ background: #4FE3FF; border-color: #4FE3FF; }}
QPushButton#tool {{ padding: 4px 8px; }}
QListWidget {{ background: #1B1830; border: 1px solid #342E4E; border-radius: 3px; padding: 4px; outline: none; }}
QListWidget::item {{ padding: 3px 4px; }}
QListWidget::item:selected {{ background: #2E2850; color: white; }}
QListWidget::item:hover {{ background: #241F3C; }}
QListWidget::indicator {{ width: 13px; height: 13px; border: 1px solid #4A4366; background: #110F1C; }}
QListWidget::indicator:checked {{ background: #4FE3FF; border-color: #4FE3FF; }}
QWidget:disabled {{ color: #5A5670; }}
QSlider::groove:horizontal {{ height: 4px; background: #342E4E; }}
QSlider::sub-page:horizontal {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #FF5CA0, stop:1 #4FE3FF); }}
QSlider::handle:horizontal {{ background: white; width: 10px; margin: -5px 0; }}
"""


def _classify(device):
    if is_display(device):
        return DISPLAY
    n = device.description().lower()
    if any(w in n for w in WEBCAM_WORDS) and not any(w in n for w in ("capture", "usb3 video", "hdmi", "cam link")):
        return "Webcam"
    if any(w in n for w in CAPTURE_WORDS):
        return "Capture card"
    return "Other video device"


DISPLAY = "Display capture"


class SetupDialog(QDialog):
    """Every Render Screen setting. Shown inside the main window (embedded=True) with one button that
    opens / closes the Render Screen; can still be used as a dialog."""

    goClicked = Signal()       # embedded: open / close the Render Screen
    applyClicked = Signal()    # embedded: re-open the Render Screen with the changed settings
    rescanClicked = Signal()
    statsGpuChanged = Signal(str)

    def __init__(self, settings, parent=None, embedded=False):
        super().__init__(parent)
        self.embedded = embedded
        if embedded:
            self.setWindowFlags(Qt.Widget)
        self.setObjectName("setup")
        self.setWindowTitle("Render Screen setup")
        self.setStyleSheet(SETUP_STYLE)
        self.setMinimumWidth(900 if embedded else 1000)
        self.settings = settings
        self._busy = False

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 16)
        v.setSpacing(0)
        v.addWidget(QFrame(objectName="line"))
        body = QVBoxLayout()
        body.setContentsMargins(20, 14, 20, 0)
        body.setSpacing(6)
        v.addLayout(body)
        body.addWidget(QLabel("RENDER SCREEN", objectName="h1"))
        body.addWidget(QLabel("Pick each setting, then open the output." if not embedded else
                              "Pick each setting and open the output. Changes made while it is open apply with "
                              "APPLY CHANGES.", objectName="step"))

        g = QGridLayout()
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(7)
        r = 0

        def sec(text):
            nonlocal r
            g.addWidget(QLabel(text, objectName="sec"), r, 0, 1, 2)
            r += 1

        def row(label, w):
            nonlocal r
            g.addWidget(QLabel(label), r, 0)
            g.addWidget(w, r, 1)
            r += 1

        self.cmb_type, self.cmb_dev, self.cmb_res, self.cmb_fps, self.cmb_pix = (QComboBox() for _ in range(5))
        self.cmb_ain, self.cmb_aout, self.cmb_screen, self.cmb_mode = (QComboBox() for _ in range(4))
        sec("1  SOURCE")
        row("SOURCE TYPE", self.cmb_type)
        row("DEVICE", self.cmb_dev)
        sec("2  VIDEO")
        row("RESOLUTION", self.cmb_res)
        row("FPS / HZ", self.cmb_fps)
        row("FORMAT", self.cmb_pix)
        # what the selected device can send at all (the list above is never capped by this app)
        self.lbl_cardmax = QLabel("", objectName="step")
        self.lbl_cardmax.setWordWrap(True)
        g.addWidget(self.lbl_cardmax, r, 0, 1, 2)
        r += 1
        sec("3  AUDIO")
        row("INPUT", self.cmb_ain)
        row("OUTPUT", self.cmb_aout)
        sec("4  SCREEN")
        row("DISPLAY", self.cmb_screen)
        row("WINDOW", self.cmb_mode)
        self.cmb_rgpu, self.cmb_sgpu = QComboBox(), QComboBox()
        self.cmb_rgpu.addItem("AUTO · GPU OF THE CHOSEN DISPLAY", "")
        self.cmb_sgpu.addItem("AUTO · DEDICATED GPU", "")
        with_screen = {c for _p, c, _m in screen_gpus()}
        for c in list_gpus():
            self.cmb_sgpu.addItem(label(c), c["id"])
            self.cmb_rgpu.addItem(label(c) + ("" if c["id"] in with_screen else " · no screen connected"), c["id"])
            if c["id"] not in with_screen:
                self.cmb_rgpu.model().item(self.cmb_rgpu.count() - 1).setEnabled(False)
        for cmb, key in ((self.cmb_rgpu, "rs_gpu"), (self.cmb_sgpu, "stats_gpu")):
            i = cmb.findData(str(settings.value(key, "") or ""))
            cmb.setCurrentIndex(i if i > 0 and cmb.model().item(i).isEnabled() else 0)
        self.cmb_rgpu.setToolTip("The graphics card that draws the Render Screen, upscaling and frame generation.\n"
                                 "AUTO is the smoothest: the picture does not have to travel to another card. A card "
                                 "can only be chosen while a screen is connected to it.")
        self.cmb_sgpu.setToolTip("Whose load, video memory and name the GPU statistics show.")
        self.cmb_sgpu.currentIndexChanged.connect(self._stats_gpu)
        row("GPU", self.cmb_rgpu)
        self.lbl_card = QLabel("", objectName="step")
        g.addWidget(self.lbl_card, r, 1)
        r += 1
        self.cmb_fsr = QComboBox()
        self.cmb_fsr.addItem("OFF", "OFF")
        self.cmb_fsr.addItem("FSR 1 · UPSCALE + SHARPEN", "FSR1")
        self.cmb_fsr.setToolTip("AMD FidelityFX Super Resolution 1 on the GPU: EASU upscales the capture to the size it fills "
                                "on screen, RCAS sharpens it. Key F on the Render Screen turns it on/off.")
        self._select_text(self.cmb_fsr, "FSR 1 · UPSCALE + SHARPEN" if settings.value("rs_fsr", "OFF") == "FSR1" else "OFF")
        row("UPSCALING", self.cmb_fsr)
        sharp_row = QHBoxLayout()
        self.sld_sharp = QSlider(Qt.Horizontal)
        self.sld_sharp.setRange(0, 100)
        self.sld_sharp.setValue(int(settings.value("rs_sharp", 80)))
        self.lbl_sharp = QLabel(f"{self.sld_sharp.value()}%")
        self.lbl_sharp.setFixedWidth(40)
        self.sld_sharp.valueChanged.connect(lambda v: self.lbl_sharp.setText(f"{v}%"))
        sharp_row.addWidget(self.sld_sharp, 1)
        sharp_row.addWidget(self.lbl_sharp)
        g.addWidget(QLabel("SHARPNESS"), r, 0)
        g.addLayout(sharp_row, r, 1)
        r += 1
        self.cmb_fgen = QComboBox()
        self.cmb_fgen.addItem("OFF", "OFF")
        self.cmb_fgen.addItem("ON · MATCH SCREEN HZ", "ON")
        self.cmb_fgen.setToolTip("Makes in-between pictures on the GPU from the motion between two captured frames, "
                                 "so a 60 FPS feed fills a 120/144 Hz screen. Adds one frame of delay; fast motion "
                                 "can smear. The panel still shows the real capture FPS. Key G on the Render Screen.")
        self._select_text(self.cmb_fgen, "ON · MATCH SCREEN HZ" if settings.value("rs_fgen", "OFF") == "ON" else "OFF")
        g.addWidget(QLabel("FRAME GEN"), r, 0)
        g.addWidget(self.cmb_fgen, r, 1)
        r += 1
        self.cmb_fsr.currentIndexChanged.connect(
            lambda _: self.sld_sharp.setEnabled(self.cmb_fsr.currentData() == "FSR1"))
        self.sld_sharp.setEnabled(self.cmb_fsr.currentData() == "FSR1")
        g.setColumnStretch(1, 1)
        g.setRowStretch(r, 1)

        # Right column: what the stats panel shows, in which order, and where.
        sg = QGridLayout()
        sg.setHorizontalSpacing(12)
        sg.setVerticalSpacing(7)
        r = 0
        sg.addWidget(QLabel("5  STATS PANEL", objectName="sec"), r, 0, 1, 2)
        r += 1
        self.chk_stats = QCheckBox("SHOW STATS PANEL")
        self.chk_stats.setChecked(settings.value("rs_stats", True, bool))
        sg.addWidget(self.chk_stats, r, 0, 1, 2)
        r += 1
        sg.addWidget(QLabel("GPU SHOWN"), r, 0)
        sg.addWidget(self.cmb_sgpu, r, 1)
        r += 1
        self.cmb_layout = QComboBox()
        for lo in LAYOUTS:
            self.cmb_layout.addItem(lo, lo)
        self._select_text(self.cmb_layout, str(settings.value("rs_orient", "VERTICAL")))
        sg.addWidget(QLabel("LAYOUT"), r, 0)
        sg.addWidget(self.cmb_layout, r, 1)
        r += 1
        self.cmb_density = QComboBox()
        for dn in DENSITIES:
            self.cmb_density.addItem(dn, dn)
        self._select_text(self.cmb_density, str(settings.value("rs_density", "COMPACT")))
        self.cmb_density.setToolTip("COMPACT = tight rows, small text  ·  NORMAL = roomier  (key D on the Render Screen)")
        sg.addWidget(QLabel("DENSITY"), r, 0)
        sg.addWidget(self.cmb_density, r, 1)
        r += 1
        self.cmb_corner = QComboBox()
        for c in CORNERS:
            self.cmb_corner.addItem(c, c)
        saved_corner = str(settings.value("rs_corner", "TOP LEFT"))
        if saved_corner.startswith("CUSTOM"):
            self.cmb_corner.addItem("WHERE I DRAGGED IT", saved_corner)
            self.cmb_corner.setCurrentIndex(self.cmb_corner.count() - 1)
        else:
            self._select_text(self.cmb_corner, saved_corner)
        sg.addWidget(QLabel("POSITION"), r, 0)
        sg.addWidget(self.cmb_corner, r, 1)
        r += 1
        self.cmb_size = QComboBox()
        for sz in SIZES:
            self.cmb_size.addItem("AUTO (FITS WINDOW)" if sz == "AUTO" else sz, sz)
        self._select_size(str(settings.value("rs_scale", "AUTO")))
        sg.addWidget(QLabel("SIZE"), r, 0)
        sg.addWidget(self.cmb_size, r, 1)
        r += 1
        self.cmb_preset = QComboBox()
        for name in list(PRESETS) + ["CUSTOM"]:
            self.cmb_preset.addItem(name, name)
        sg.addWidget(QLabel("PRESET"), r, 0)
        sg.addWidget(self.cmb_preset, r, 1)
        r += 1
        alpha_row = QHBoxLayout()
        self.sld_alpha = QSlider(Qt.Horizontal)
        self.sld_alpha.setRange(0, 90)
        self.sld_alpha.setValue(int(settings.value("rs_alpha", 15)))
        self.lbl_alpha = QLabel(f"{self.sld_alpha.value()}%")
        self.lbl_alpha.setFixedWidth(40)
        self.sld_alpha.valueChanged.connect(lambda v: self.lbl_alpha.setText(f"{v}%"))
        alpha_row.addWidget(self.sld_alpha, 1)
        alpha_row.addWidget(self.lbl_alpha)
        sg.addWidget(QLabel("TRANSPARENCY"), r, 0)
        sg.addLayout(alpha_row, r, 1)
        r += 1
        sg.addWidget(QLabel("ITEMS · TICK TO SHOW, DRAG TO REORDER", objectName="step"), r, 0, 1, 2)
        r += 1
        self.lst_items = QListWidget()
        self.lst_items.setDragDropMode(QAbstractItemView.InternalMove)
        self.lst_items.setDefaultDropAction(Qt.MoveAction)
        self.lst_items.setMinimumHeight(250)
        sg.addWidget(self.lst_items, r, 0, 1, 2)
        sg.setRowStretch(r, 1)
        r += 1
        tools = QHBoxLayout()
        tools.setSpacing(6)
        for text, fn in (("▲", lambda: self._move_item(-1)), ("▼", lambda: self._move_item(1)),
                         ("ALL", lambda: self._check_all(True)), ("NONE", lambda: self._check_all(False)),
                         ("RESET", lambda: self._apply_preset("FULL"))):
            b = QPushButton(text, objectName="tool")
            b.clicked.connect(fn)
            tools.addWidget(b)
        sg.addLayout(tools, r, 0, 1, 2)
        sg.setColumnStretch(1, 1)
        self._stats_widgets = [self.cmb_layout, self.cmb_density, self.cmb_corner, self.cmb_size, self.cmb_preset, self.sld_alpha, self.lst_items]
        self.chk_stats.toggled.connect(lambda on: [w.setEnabled(on) for w in self._stats_widgets])

        cols = QHBoxLayout()
        cols.setSpacing(28)
        cols.addLayout(g, 1)
        cols.addLayout(sg, 1)
        body.addLayout(cols)

        self._fill_items(parse_items(settings.value("rs_items", "")))
        saved_preset = settings.value("rs_preset", "FULL")
        self.cmb_preset.blockSignals(True)
        self._select_text(self.cmb_preset, saved_preset)
        self.cmb_preset.blockSignals(False)
        self.cmb_preset.currentIndexChanged.connect(
            lambda: self.cmb_preset.currentData() != "CUSTOM" and self._apply_preset(self.cmb_preset.currentData()))
        self.lst_items.itemChanged.connect(self._mark_custom)
        self.lst_items.model().rowsMoved.connect(self._mark_custom)
        for w in self._stats_widgets:
            w.setEnabled(self.chk_stats.isChecked())

        btns = QHBoxLayout()
        if embedded:
            rescan = QPushButton("⟳ RESCAN DEVICES")
            rescan.setToolTip("Look again for capture cards, webcams, audio devices and screens")
            rescan.clicked.connect(self.rescanClicked)
            btns.addWidget(rescan)
        btns.addStretch()
        if embedded:
            self.btn_apply = QPushButton("APPLY CHANGES")
            self.btn_apply.setToolTip("Re-open the Render Screen with the settings above")
            self.btn_apply.clicked.connect(lambda: self.save() and self.applyClicked.emit())
            self.btn_apply.hide()
            btns.addWidget(self.btn_apply)
        else:
            cancel = QPushButton("CANCEL")
            cancel.clicked.connect(self.reject)
            btns.addWidget(cancel)
        self.btn_go = QPushButton("▶  OPEN RENDER SCREEN", objectName="go")
        self.btn_go.setMinimumWidth(240)
        self.btn_go.clicked.connect(self._accept)
        btns.addWidget(self.btn_go)
        body.addSpacing(10)
        body.addLayout(btns)

        self.running = self.run_display = False
        self.devices = video_devices()
        types = []
        for d in self.devices:
            t = _classify(d)
            if t not in types:
                types.append(t)
        order = ["Capture card", "Webcam", "Other video device", DISPLAY]
        types.sort(key=order.index)
        for t in types:
            self.cmb_type.addItem(t.upper(), t)
        want_type = settings.value("rs_type", "Capture card")
        if types in ([], [DISPLAY]) and want_type != DISPLAY:     # never choose the desktop for the user
            self.cmb_type.insertItem(0, "CAPTURE CARD", "Capture card")
        idx = self.cmb_type.findData(want_type)
        self.cmb_type.setCurrentIndex(max(0, idx))

        self.cmb_ain.addItem("NONE (NO AUDIO)", None)
        for d in QMediaDevices.audioInputs():
            self.cmb_ain.addItem(d.description(), d)
        self._select_text(self.cmb_ain, settings.value("audio_in", ""))
        default_out = QMediaDevices.defaultAudioOutput()
        for d in QMediaDevices.audioOutputs():
            self.cmb_aout.addItem(d.description(), d)
        if not self._select_text(self.cmb_aout, settings.value("audio_out", "")):
            for i in range(self.cmb_aout.count()):
                if self.cmb_aout.itemData(i).id() == default_out.id():
                    self.cmb_aout.setCurrentIndex(i)

        for i, s in enumerate(QGuiApplication.screens()):
            geo = s.geometry()
            self.cmb_screen.addItem(f"{i + 1}: {s.name()}  {geo.width()}x{geo.height()} @ {s.refreshRate():.0f}HZ", i)
        self.cmb_screen.setCurrentIndex(min(int(settings.value("rs_screen", 0)), self.cmb_screen.count() - 1))
        for m in ("WINDOWED", "FULLSCREEN"):
            self.cmb_mode.addItem(m, m)
        self._select_text(self.cmb_mode, settings.value("rs_mode", "WINDOWED"))

        self.cmb_type.currentIndexChanged.connect(self._fill_devices)
        self.cmb_dev.currentIndexChanged.connect(self._fill_res)
        self.cmb_res.currentIndexChanged.connect(self._fill_fps)
        self.cmb_fps.currentIndexChanged.connect(self._fill_pix)
        self._fill_devices()

    # ------------------------------------------------ stats panel items
    def _fill_items(self, items):
        self.lst_items.blockSignals(True)
        self.lst_items.clear()
        for key, shown in items:
            it = QListWidgetItem(ITEM_NAME[key])
            it.setData(Qt.UserRole, key)
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable | Qt.ItemIsDragEnabled)
            it.setCheckState(Qt.Checked if shown else Qt.Unchecked)
            self.lst_items.addItem(it)
        self.lst_items.blockSignals(False)

    def current_items(self):
        out = []
        for i in range(self.lst_items.count()):
            it = self.lst_items.item(i)
            out.append((it.data(Qt.UserRole), it.checkState() == Qt.Checked))
        return out

    def _apply_preset(self, name):
        self._fill_items(preset_items(name))
        self.cmb_preset.blockSignals(True)
        self._select_text(self.cmb_preset, name)
        self.cmb_preset.blockSignals(False)
        return True

    def _mark_custom(self, *_):
        self.cmb_preset.blockSignals(True)
        self._select_text(self.cmb_preset, "CUSTOM")
        self.cmb_preset.blockSignals(False)

    def _move_item(self, step):
        row = self.lst_items.currentRow()
        new = row + step
        if row < 0 or not (0 <= new < self.lst_items.count()):
            return
        it = self.lst_items.takeItem(row)
        self.lst_items.insertItem(new, it)
        self.lst_items.setCurrentRow(new)
        self._mark_custom()

    def _check_all(self, on):
        self.lst_items.blockSignals(True)
        for i in range(self.lst_items.count()):
            self.lst_items.item(i).setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.lst_items.blockSignals(False)
        self._mark_custom()

    def _select_size(self, want):
        """Sizes made with the keys or the mouse wheel (e.g. 110%) are not in the list: add them."""
        if self.cmb_size.findData(want) < 0 and want.endswith("%"):
            self.cmb_size.addItem(want, want)
        self.cmb_size.setCurrentIndex(max(0, self.cmb_size.findData(want)))

    def sync(self, name, v):
        """Something was changed on the Render Screen itself: show it here too."""
        if name == "rs_corner":
            if str(v).startswith("CUSTOM"):
                i = self.cmb_corner.findText("WHERE I DRAGGED IT")
                if i < 0:
                    i = self.cmb_corner.count()
                    self.cmb_corner.addItem("WHERE I DRAGGED IT", v)
                self.cmb_corner.setItemData(i, v)
                self.cmb_corner.setCurrentIndex(i)
            else:
                self._select_text(self.cmb_corner, v)
        elif name == "rs_orient":
            self._select_text(self.cmb_layout, v)
        elif name == "rs_density":
            self._select_text(self.cmb_density, v)
        elif name == "rs_scale":
            self._select_size(str(v))
        elif name == "rs_alpha":
            self.sld_alpha.setValue(int(v))
        elif name == "rs_fsr":
            self.cmb_fsr.setCurrentIndex(self.cmb_fsr.findData("FSR1" if v else "OFF"))
        elif name == "rs_fgen":
            self.cmb_fgen.setCurrentIndex(self.cmb_fgen.findData("ON" if v else "OFF"))

    @staticmethod
    def _select_text(cmb, text):
        i = cmb.findText(text) if text else -1
        if i >= 0:
            cmb.setCurrentIndex(i)
            return True
        return False

    def _fill_devices(self):
        t = self.cmb_type.currentData()
        self.cmb_dev.blockSignals(True)
        self.cmb_dev.clear()
        want = bytes(self.settings.value("video_id", b"") or b"")
        sel = 0
        for d in self.devices:
            if _classify(d) == t:
                if bytes(d.id()) == want:
                    sel = self.cmb_dev.count()
                self.cmb_dev.addItem(d.description(), d)
        if not self.cmb_dev.count():
            self.cmb_dev.addItem("NO DEVICE FOUND", None)
        self.cmb_dev.setCurrentIndex(sel)
        self.cmb_dev.blockSignals(False)
        self.btn_go.setEnabled(self.cmb_dev.currentData() is not None)
        self._show_kind()
        self._fill_res()

    def _formats(self):
        d = self.cmb_dev.currentData()
        return d.videoFormats() if d else []

    def _fill_res(self):
        res = sorted({(f.resolution().width(), f.resolution().height()) for f in self._formats()},
                     key=lambda x: x[0] * x[1], reverse=True)
        self.cmb_res.blockSignals(True)
        self.cmb_res.clear()
        for w, h in res:
            self.cmb_res.addItem(f"{w}X{h}", (w, h))
        self._select_text(self.cmb_res, self.settings.value("resolution", "1920x1080").upper())
        self.cmb_res.blockSignals(False)
        self._show_card_max()
        self._fill_fps()

    def _show_card_max(self):
        """e.g. 'THIS DEVICE SENDS UP TO 1920X1080 @ 60HZ · 2560X1440 @ 30HZ'"""
        best = {}
        for f in self._formats():
            key = (f.resolution().width(), f.resolution().height())
            best[key] = max(best.get(key, 0), f.maxFrameRate())
        if not best:
            self.lbl_cardmax.setText("NO CAPTURE CARD FOUND.  CONNECT ONE AND PRESS RESCAN DEVICES, OR CHOOSE DISPLAY CAPTURE "
                                     "AS THE SOURCE TYPE TO USE A SCREEN OF THIS PC."
                                     if self.cmb_type.findData(DISPLAY) >= 0 else "")
            return
        top_hz = max(best.values())
        fastest = max((k for k, v in best.items() if v == top_hz), key=lambda k: k[0] * k[1])
        biggest = max(best, key=lambda k: k[0] * k[1])
        parts = [f"{fastest[0]}X{fastest[1]} @ {top_hz:g}HZ"]
        if biggest != fastest:
            parts.append(f"{biggest[0]}X{biggest[1]} @ {best[biggest]:g}HZ")
        if is_display(self.cmb_dev.currentData()):
            self.lbl_cardmax.setText("EVERYTHING ON THIS DISPLAY IS SHOWN TO VIEWERS, NOTIFICATIONS TOO.  THE SOUND IS THE CHOSEN "
                                     "AUDIO INPUT, NOT THE PC'S OWN SOUND.  30 FPS NEEDS ABOUT HALF THE PROCESSOR POWER.")
            return
        self.lbl_cardmax.setText("THIS DEVICE SENDS UP TO " + "  ·  ".join(parts) +
                                 ("  (HIGHER HZ IS NOT OFFERED BY THE DEVICE OVER USB)" if top_hz <= 60 else ""))

    def _fill_fps(self):
        res = self.cmb_res.currentData()
        fps = sorted({round(f.maxFrameRate(), 2) for f in self._formats()
                      if res and (f.resolution().width(), f.resolution().height()) == res}, reverse=True)
        self.cmb_fps.blockSignals(True)
        self.cmb_fps.clear()
        for x in fps:
            self.cmb_fps.addItem(f"{x:g} HZ  ·  {x:g} FPS", x)
        want = float(self.settings.value("fps", 60))
        for i in range(self.cmb_fps.count()):
            if abs(self.cmb_fps.itemData(i) - want) < 0.01:
                self.cmb_fps.setCurrentIndex(i)
        self.cmb_fps.blockSignals(False)
        self._fill_pix()

    def _fill_pix(self):
        res, fps = self.cmb_res.currentData(), self.cmb_fps.currentData()
        pixs = {f.pixelFormat() for f in self._formats()
                if res and fps and (f.resolution().width(), f.resolution().height()) == res
                and abs(f.maxFrameRate() - fps) < 0.01}
        ordered = [p for p in PIXFMT_PREF if p in pixs] + [p for p in pixs if p not in PIXFMT_PREF]
        self.cmb_pix.clear()
        for p in ordered:
            self.cmb_pix.addItem(PIXFMT_NAMES.get(p, p.name.replace("Format_", "")), p)
        self._select_text(self.cmb_pix, self.settings.value("pixfmt", ""))

    def _stats_gpu(self):
        self.settings.setValue("stats_gpu", self.cmb_sgpu.currentData())
        self.statsGpuChanged.emit(self.cmb_sgpu.currentData())

    def show_card(self, name):
        """What the driver says is drawing the Render Screen right now."""
        self.lbl_card.setText(f"Drawing now: {name}" if name else "")

    def for_display(self):
        """The chosen source is a display: it is captured without a Render Screen."""
        return self.cmb_type.currentData() == DISPLAY

    def _show_kind(self):
        display = self.run_display if self.running else self.for_display()
        what = "DISPLAY CAPTURE" if display else "RENDER SCREEN"
        self.btn_go.setText((("■  STOP " if display else "■  CLOSE ") if self.running else
                             ("▶  START " if display else "▶  OPEN ")) + what)
        for w in (self.cmb_screen, self.cmb_mode, self.cmb_rgpu, self.cmb_fsr, self.cmb_fgen):
            w.setEnabled(not self.for_display())
        self.sld_sharp.setEnabled(not self.for_display() and self.cmb_fsr.currentData() == "FSR1")

    def set_running(self, running, display=False):
        """Embedded: the button opens or closes the Render Screen, or starts or stops display capture."""
        self.running, self.run_display = running, display
        self._show_kind()
        if self.embedded:
            self.btn_apply.setVisible(running)

    def _accept(self):
        if self.embedded:
            if getattr(self, "running", False) or self.save():
                self.goClicked.emit()
            return
        if self.save():
            self.accept()

    def save(self):
        """Store every setting. False if there is no video device to use."""
        d = self.cmb_dev.currentData()
        if d is None:
            return False
        s = self.settings
        s.setValue("rs_type", self.cmb_type.currentData())
        s.setValue("video_id", bytes(d.id()))
        res = self.cmb_res.currentData()
        if res:
            s.setValue("resolution", f"{res[0]}x{res[1]}")
        if self.cmb_fps.currentData():
            s.setValue("fps", self.cmb_fps.currentData())
        if self.cmb_pix.currentText():
            s.setValue("pixfmt", self.cmb_pix.currentText())
        s.setValue("audio_in", self.cmb_ain.currentText() if self.cmb_ain.currentData() is not None
                   else "None (no audio)")
        s.setValue("audio_out", self.cmb_aout.currentText())
        s.setValue("rs_screen", self.cmb_screen.currentData())
        s.setValue("rs_mode", self.cmb_mode.currentData())
        s.setValue("rs_gpu", self.cmb_rgpu.currentData())
        s.setValue("rs_fsr", self.cmb_fsr.currentData())
        s.setValue("rs_fgen", self.cmb_fgen.currentData())
        s.setValue("rs_sharp", self.sld_sharp.value())
        s.setValue("rs_stats", self.chk_stats.isChecked())
        s.setValue("rs_alpha", self.sld_alpha.value())
        s.setValue("rs_corner", self.cmb_corner.currentData())
        s.setValue("rs_orient", self.cmb_layout.currentData())
        s.setValue("rs_density", self.cmb_density.currentData())
        s.setValue("rs_scale", self.cmb_size.currentData())
        s.setValue("rs_preset", self.cmb_preset.currentData())
        s.setValue("rs_items", serialize_items(self.current_items()))
        return True


def _fmt_gb(n):
    return f"{(n or 0) / 1024 ** 3:.1f}"


class StatsPanel(QWidget):
    """The stats panel. Normally drawn inside the video picture (render_image); only shown as its own
    always-on-top window if OpenGL is unavailable."""

    W = 292
    ROW_H = {"row": 16.5, "sep": 9, "small": 13.5, "graph": 40, "strip": 19.5}
    sizeChanged = Signal()
    changed = Signal()              # the picture needs redrawing
    dragMoved = Signal(QPoint)      # new global top-left while dragging
    dragFinished = Signal()
    wheelScaled = Signal(float)     # Ctrl + wheel: +0.1 / -0.1

    def __init__(self, owner):
        super().__init__(owner, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint |
                         Qt.WindowDoesNotAcceptFocus)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip("Drag to move · Ctrl + mouse wheel to resize")
        self._drag_off = None
        self.orientation = "VERTICAL"
        self._base_w = self.W
        self.cols = []
        self._col_widths = []
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.transparency = 15  # percent, 0 = solid
        self.scale = 1.0
        self.eff_scale = 1.0          # scale actually used: shrunk if the panel would not fit the window
        self.fit = None               # (max width, max height) in pixels, set by the Render Screen
        self._base_h = 100
        self.density = "COMPACT"
        self._apply_density()
        self.cap = {}
        self.fsr_text = "OFF"
        self.fgen_text = "OFF"
        self.sys = {}
        self.hw = {}
        self.hist = {k: deque([0.0] * 120, maxlen=120) for k in ("frame", "fps", "cpu", "ram", "vram")}
        self.rows = []
        self._rebuild()

    def push_capture(self, cap):
        self.cap = cap
        target = cap.get("target") or 60
        self.hist["frame"].append(cap.get("frame_ms", 0.0))
        self.hist["fps"].append(min(1.0, cap.get("fps", 0.0) / target) * 100)
        self.hist["cpu"].append(self.sys.get("cpu", 0.0))
        ram_total = self.sys.get("ram_total") or 1
        self.hist["ram"].append(100.0 * (self.sys.get("ram_used") or 0) / ram_total)
        vt = self.sys.get("vram_total") or 0
        self.hist["vram"].append(100.0 * (self.sys.get("vram_used") or 0) / vt if vt else 0.0)
        self._rebuild()

    def set_fit(self, max_w, max_h):
        fit = (max(50, int(max_w)), max(50, int(max_h)))
        if fit != self.fit:
            self.fit = fit
            self._rebuild()

    def set_scale(self, s):
        s = max(0.5, min(2.5, float(s)))
        if abs(s - self.scale) > 1e-3:
            self.scale = s
            self._rebuild()

    def set_transparency(self, pct):
        self.transparency = max(0, min(90, int(pct)))
        self.update()
        self.changed.emit()

    def push_system(self, d):
        self.sys = d

    def set_hw(self, hw):
        self.hw = hw or {}

    # ------------------------------------------------ mouse
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_off = e.globalPosition().toPoint() - self.pos()
            self.setCursor(Qt.ClosedHandCursor)
            e.accept()

    def mouseMoveEvent(self, e):
        if self._drag_off is not None:
            self.dragMoved.emit(e.globalPosition().toPoint() - self._drag_off)
            e.accept()

    def mouseReleaseEvent(self, e):
        if self._drag_off is not None:
            self._drag_off = None
            self.setCursor(Qt.OpenHandCursor)
            self.dragFinished.emit()
            e.accept()

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.wheelScaled.emit(0.1 if e.angleDelta().y() > 0 else -0.1)
            e.accept()
        else:
            e.ignore()

    def _apply_density(self):
        M = self.M = DENSITY[self.density]
        self.W = M["W"]
        self.ROW_H = {k: M[k] for k in ("row", "sep", "small", "graph", "strip")}
        self.f = QFont(MONO)
        self.f.setPixelSize(M["font"])
        self.f.setCapitalization(QFont.AllUppercase)
        self.f.setLetterSpacing(QFont.AbsoluteSpacing, M["ls"])
        self.fs = QFont(self.f)
        self.fs.setPixelSize(M["font_s"])

    def set_density(self, d):
        d = "NORMAL" if str(d).upper() == "NORMAL" else "COMPACT"
        if d != self.density:
            self.density = d
            self._apply_density()
            self._rebuild()

    def set_orientation(self, o):
        o = "HORIZONTAL" if str(o).upper() == "HORIZONTAL" else "VERTICAL"
        if o != self.orientation:
            self.orientation = o
            self._rebuild()

    def set_items(self, items):
        """items: [(key, shown)] in display order."""
        self.items = list(items)
        self._rebuild()

    def _item_rows(self, key):
        c, s, hw = self.cap, self.sys, self.hw
        dash = "—"
        target = c.get("target") or 0

        def row(label, value, color=C_VALUE):
            return [("row", label, value, color)]

        if key == "fps":
            return row("FPS", f"{c['fps']:.1f}" if c.get("fps") is not None else dash, C_CYAN)
        if key == "frame":
            return row("FRAME", f"{c['frame_ms']:.1f} MS" if c.get("frame_ms") else dash)
        if key == "low1":
            return row("1% LOW", f"{c['low1']:.1f}" if c.get("low1") else dash, C_ORANGE)
        if key == "longest":
            return row("LONGEST", f"{c['longest_ms']:.0f} MS" if c.get("longest_ms") else dash, C_DIM)
        if key == "hitches":
            return row("HITCHES", str(c.get("hitches", 0)), C_DIM)
        if key == "fgen":
            t = self.fgen_text
            return row("FRAME GEN", t, C_DIM if (t == "OFF" or t.startswith(("NO GAIN", "UNAV"))) else C_GREEN)
        if key == "fsr":
            t = self.fsr_text
            return row("FSR 1", t, C_DIM if t in ("OFF", "FSR UNAVAILABLE") else C_GREEN)
        if key == "output":
            return row("OUTPUT", c.get("resolution", dash))
        if key == "target":
            return row("TARGET", f"{target:g} FPS" if target else dash, C_DIM)
        if key == "format":
            return row("FORMAT", c.get("format", dash), C_DIM)
        if key == "audio":
            return row("AUDIO", c.get("audio", "OFF"), C_DIM)
        if key == "dropped":
            d = c.get("dropped")
            return row("DROPPED", "—" if d is None else str(d), C_DIM if d is None else C_GREEN if d == 0 else C_ORANGE)
        if key == "frames":
            return row("FRAMES", str(c.get("frames", 0)))
        if key == "gpu":
            return row("GPU PC", f"{s['gpu']:.0f}%" if s.get("gpu") is not None else dash)
        if key == "decode":
            eng = s.get("gpu_engines") or {}
            return row("VIDEO DECODE", f"{eng['VideoDecode']:.0f}%" if "VideoDecode" in eng else dash, C_DIM)
        if key == "vram":
            v = s.get("vram_used")
            return row("VRAM", f"{_fmt_gb(v)}/{_fmt_gb(s.get('vram_total'))} GB" if v is not None else dash)
        if key == "shared":
            v = s.get("shared_used")
            return row("SHARED", f"{_fmt_gb(v)} GB" if v is not None else dash, C_DIM)
        if key == "cpu":
            return row("CPU PC", f"{s['cpu']:.0f}%" if s.get("cpu") is not None else dash)
        if key == "cpu_clock":
            return row("CPU CLOCK", f"{s['cpu_mhz'] / 1000:.2f} GHZ" if s.get("cpu_mhz") else dash, C_DIM)
        if key == "free_ram":
            if not s.get("ram_total"):
                return row("FREE RAM", dash)
            return row("FREE RAM", f"{_fmt_gb(s['ram_avail'])}/{s['ram_total'] / 1024 ** 3:.0f} GB")
        if key == "ram_page":
            left = (s.get("ram_avail") or 0) + max(0, (s.get("swap_total") or 0) - (s.get("swap_used") or 0))
            return [("small", "RAM + PAGE FILE LEFT", f"{_fmt_gb(left)} GB" if s else dash)]
        if key.startswith("hw_"):
            if not hw:
                return [("small", ITEM_NAME[key].replace("HARDWARE · ", "") + "  …", "")]
            if key == "hw_cpu":
                name = hw.get("cpu_name", "").replace("(R)", "").replace("(TM)", "")
                return [("small", f"CPU {name}", "")]
            if key == "hw_clock":
                return [("small", f"CPU {hw.get('cpu_ghz', 0):.2f} GHZ  {hw.get('threads', 0)} THREADS", "")]
            if key == "hw_ram":
                ram = f"RAM {hw.get('ram_total', 0) / 1024 ** 3:.0f} GB"
                if hw.get("ram_mts"):
                    ram += f"  {hw['ram_mts']} MT/S"
                if hw.get("ram_sticks"):
                    ram += f"  {hw['ram_sticks']} STICKS"
                return [("small", ram, "")]
            if key == "hw_gpu":
                gpu = hw.get("gpu_name", "").replace("AMD ", "")
                return [("small", f"GPU {gpu}  {hw.get('vram_total', 0) / 1024 ** 3:.0f} GB", "")]
        if key == "g_frame":
            return [("graph", "FRAME MS", "frame", C_TEAL)]
        if key == "g_fps":
            return [("strip", "FPS/" + (f"{target:g}" if target else "60"), "fps", C_CYAN)]
        if key == "g_cpu":
            return [("strip", "CPU", "cpu", C_PINK)]
        if key == "g_ram":
            return [("strip", "RAM/PC", "ram", C_ORANGE)]
        if key == "g_vram":
            return [("strip", "VRAM", "vram", C_TEAL)]
        return []

    def _rebuild(self):
        R = []
        last_group = None
        for key, shown in getattr(self, "items", preset_items("FULL")):
            if not shown:
                continue
            group = ITEM_GROUP.get(key)
            if last_group is not None and group != last_group:
                R.append(("sep",))
            R += self._item_rows(key)
            last_group = group
        if not R:
            R = [("small", "NO ITEMS SELECTED", "")]
        self.rows = R
        # Horizontal layout: every group between dividers becomes its own column.
        cols, cur = [], []
        for it in R:
            if it[0] == "sep":
                if cur:
                    cols.append(cur)
                cur = []
            else:
                cur.append(it)
        if cur:
            cols.append(cur)
        self.cols = cols
        if getattr(self, "orientation", "VERTICAL") == "HORIZONTAL":
            self._col_widths = [self._col_width(c) for c in cols]
            M = self.M
            base_w = M["pad_x"] * 2 + sum(self._col_widths) + M["gap"] * (len(cols) - 1)
            base_h = M["pad_top"] + max(sum(self.ROW_H[i[0]] for i in c) for c in cols) + M["pad_bot_h"]
        else:
            base_w = self.W
            base_h = self.M["pad_top"] + sum(self.ROW_H[i[0]] for i in R) + self.M["pad_bot"]
        old = self.size()
        self._base_w, self._base_h = int(base_w), int(base_h)
        eff = self.scale
        if self.fit:
            eff = min(eff, self.fit[0] / max(1, self._base_w), self.fit[1] / max(1, self._base_h))
        self.eff_scale = max(0.35, eff)
        self.setFixedSize(int(self._base_w * self.eff_scale), int(self._base_h * self.eff_scale))
        if self.size() != old:
            self.sizeChanged.emit()
        self.update()
        self.changed.emit()

    def _col_width(self, items):
        narrow, graphs, hw = self.M["cols"]
        kinds = {i[0] for i in items}
        if kinds & {"graph", "strip"}:
            return graphs
        if "small" in kinds and any(str(i[1]).startswith(("CPU AMD", "CPU INTEL", "GPU ", "RAM ")) for i in items):
            return hw
        return narrow

    def paintEvent(self, _):
        self._paint(QPainter(self))

    def render_image(self, dpr=1.0):
        """The panel as a transparent picture at device pixels, for drawing inside the video."""
        img = QImage(max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr)),
                     QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.transparent)
        self._paint(QPainter(img))
        return img

    def _paint(self, p):
        p.setRenderHint(QPainter.Antialiasing, False)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        keep = 1.0 - self.transparency / 100.0
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(self.rect(), Qt.transparent)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        p.scale(self.eff_scale, self.eff_scale)
        w, h = self._base_w, self._base_h
        p.setCompositionMode(QPainter.CompositionMode_Source)
        bg = QColor(C_BG)
        bg.setAlpha(int(C_BG.alpha() * keep))
        p.fillRect(0, 0, w, h, bg)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        border = QColor(C_BORDER)
        border.setAlpha(int(110 + 145 * keep))
        p.setPen(border)
        p.drawRect(0, 0, w - 1, h - 1)
        grad = QLinearGradient(0, 0, w, 0)
        grad.setColorAt(0, QColor("#FF5CA0"))
        grad.setColorAt(0.5, QColor("#A78BFA"))
        grad.setColorAt(1, QColor("#4FE3FF"))
        p.fillRect(0, 0, w, 3, grad)
        M = self.M
        px, top = M["pad_x"], float(M["pad_top"])
        if self.orientation == "HORIZONTAL":
            x = px
            for i, col in enumerate(self.cols):
                cw = self._col_widths[i] if i < len(self._col_widths) else M["cols"][0]
                self._paint_items(p, col, x, x + cw, top, keep)
                x += cw
                if i < len(self.cols) - 1:
                    p.setPen(QColor(255, 255, 255, 30))
                    mid = x + M["gap"] / 2
                    p.drawLine(QPointF(mid, top - 3), QPointF(mid, h - M["pad_bot_h"] - 2))
                    x += M["gap"]
        else:
            self._paint_items(p, self.rows, px, w - px, top, keep)
        p.end()

    def _paint_items(self, p, items, x0, x1, y, keep):
        fm = QFontMetrics(self.f)
        fms = QFontMetrics(self.fs)
        M = self.M
        rise = M["row_rise"]
        for item in items:
            kind = item[0]
            if kind == "row":
                _, label, value, color = item
                p.setFont(self.f)
                p.setPen(C_LABEL)
                p.drawText(QPointF(x0, y + fm.ascent() - rise), label)
                p.setPen(color)
                vw = fm.horizontalAdvance(value)
                p.drawText(QPointF(x1 - vw, y + fm.ascent() - rise), value)
                y += M["row"]
            elif kind == "sep":
                p.setPen(QColor(255, 255, 255, 26))
                p.drawLine(QPointF(x0, y + M["sep_off"]), QPointF(x1, y + M["sep_off"]))
                y += M["sep"]
            elif kind == "small":
                _, left, right = item
                p.setFont(self.fs)
                p.setPen(C_DIM)
                text = fms.elidedText(left, Qt.ElideRight, x1 - x0 - (fms.horizontalAdvance(right) + 8 if right else 0))
                p.drawText(QPointF(x0, y + fms.ascent()), text)
                if right:
                    p.drawText(QPointF(x1 - fms.horizontalAdvance(right), y + fms.ascent()), right)
                y += M["small"]
            elif kind == "graph":
                _, label, key, color = item
                box = QRectF(x0, y, x1 - x0, M["graph_box"])
                p.fillRect(box, QColor(255, 255, 255, 10) if keep > 0.5 else QColor(0, 0, 0, 60))
                p.setFont(self.fs)
                p.setPen(C_LABEL)
                p.drawText(QPointF(x0 + 3, y + fms.ascent() + 1), label)
                data = list(self.hist[key])
                top = max(max(data) * 1.25, 1.0)
                p.setRenderHint(QPainter.Antialiasing, True)
                pen = QPen(color, 1.2, Qt.DotLine)
                p.setPen(pen)
                n = len(data)
                pts = [QPointF(box.left() + i * box.width() / (n - 1),
                               box.bottom() - 2 - (v / top) * (box.height() - fms.height() - 2)) for i, v in enumerate(data)]
                for a, b in zip(pts, pts[1:]):
                    p.drawLine(a, b)
                p.setRenderHint(QPainter.Antialiasing, False)
                y += M["graph"]
            elif kind == "strip":
                _, label, key, color = item
                box = QRectF(x0, y, x1 - x0, M["strip_box"])
                p.fillRect(box, QColor(255, 255, 255, 10))
                p.setFont(self.fs)
                p.setPen(C_LABEL)
                p.drawText(QPointF(x0 + 3, y + (M["strip_box"] + fms.ascent() - fms.descent()) / 2), label)
                data = list(self.hist[key])
                gx = box.left() + M["strip_lab"]
                gw = box.width() - M["strip_lab"] - 2
                bw = gw / len(data)
                for i, v in enumerate(data):
                    if v <= 0:
                        continue
                    bh = max(1.0, (box.height() - 4) * min(100.0, v) / 100.0)
                    p.fillRect(QRectF(gx + i * bw, box.bottom() - 2 - bh, max(1.0, bw - 0.3), bh), color)
                y += M["strip"]


class _OutputVideo(QVideoWidget):
    doubleClicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAspectRatioMode(Qt.KeepAspectRatio)
        self.setStyleSheet("background: black;")

    def mouseDoubleClickEvent(self, e):
        self.doubleClicked.emit()


def place_panel(corner, custom, w, h, pw, ph, m=12):
    """Top-left of a pw x ph stats panel in a w x h picture."""
    if corner == "CUSTOM":
        x, y = round(custom[0] * max(0, w - pw)), round(custom[1] * max(0, h - ph))
    else:
        x = m if "LEFT" in corner else (w - pw) // 2 if "CENTER" in corner else w - pw - m
        y = m if "TOP" in corner else h - ph - m
    return max(0, x), max(0, y)


class RenderScreen(QWidget):
    """Output window: video filling the window, stats panel in the top-left corner."""

    closed = Signal()
    transparencyChanged = Signal(int)
    scaleChanged = Signal(str)
    positionChanged = Signal(str)
    orientationChanged = Signal(str)
    densityChanged = Signal(str)
    fsrChanged = Signal(bool)
    framegenChanged = Signal(bool)
    videoReplaced = Signal()        # fell back to Qt's video widget: re-point the capture session

    def __init__(self, show_stats=True, parent=None, fsr=False, sharpness=80, framegen=False):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("Render Screen")
        self.setStyleSheet("background: black;")
        self.resize(1600, 930)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        # Our OpenGL view draws the video (FSR 1 or a plain resize) and the stats panel into one picture,
        # so the panel is part of the feed: no separate window over a fullscreen video.
        self.fsr_view = True          # False only after falling back to Qt's video widget (no OpenGL 3.3)
        self.embedded = True          # stats drawn inside the video
        self.video = FsrVideoView(self)
        self.video.set_fsr(fsr)
        self.video.set_sharpness(sharpness)
        self.video.set_framegen(framegen)
        self.video.doubleClicked.connect(self.toggle_fullscreen)
        self.video.setMouseTracking(True)
        self.video.installEventFilter(self)
        lay.addWidget(self.video)
        self._lay = lay
        self._drag_off = None
        self.panel = StatsPanel(self)
        self.video.set_overlay(self.panel)
        self.panel.sizeChanged.connect(self._place_panel)
        self.panel.dragMoved.connect(self._on_panel_drag)
        self.panel.dragFinished.connect(lambda: self.positionChanged.emit(self.corner_value()))
        self.panel.wheelScaled.connect(self.nudge_scale)
        self.custom_pos = (0.0, 0.0)
        self.show_stats = show_stats
        self.corner = "TOP LEFT"
        self.size_mode = "AUTO"
        for key, fn in (("F2", self.toggle_stats), ("Escape", self.leave_fullscreen),
                        ("-", lambda: self.nudge_scale(-0.1)), ("=", lambda: self.nudge_scale(0.1)),
                        ("+", lambda: self.nudge_scale(0.1)), ("0", lambda: self.set_size_mode("AUTO", save=True)),
                        ("H", self.toggle_orientation), ("D", self.toggle_density), ("F", self.toggle_fsr), ("G", self.toggle_framegen),
                        ("]", lambda: self.nudge_transparency(10)), ("[", lambda: self.nudge_transparency(-10))):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(fn)

    def _start_at(self, x, y):
        """Let OpenGL start, unseen, on the screen at x, y: its graphics card then draws this window for good."""
        self.setWindowOpacity(0.0)
        self.move(x + 40, y + 40)
        self.resize(640, 360)
        with windows_start_at(x, y):
            self.show()
            end = time.monotonic() + 3
            while not self.video.isValid() and time.monotonic() < end:
                QGuiApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
                time.sleep(0.005)
        self.setWindowOpacity(1.0)

    @property
    def card(self):
        """The graphics card that draws this window, as its driver names itself ("" if unknown)."""
        return getattr(self.video, "card", "")

    def open_on(self, screen_index, fullscreen, gpu=""):
        """gpu: gpus.list_gpus() id of the card that draws; "" = the card the chosen screen is connected to."""
        screens = QGuiApplication.screens()
        scr = screens[screen_index] if 0 <= screen_index < len(screens) else QGuiApplication.primaryScreen()
        geo = scr.availableGeometry()
        if not self.isVisible() and isinstance(self.video, QOpenGLWidget):
            here = (scr.geometry().x(), scr.geometry().y())
            corner = drawing_corner(*here, gpu) or drawing_corner(*here)
            if corner:
                self._start_at(*corner)
        self.move(geo.topLeft() + QPoint(40, 40))
        self.resize(min(1600, geo.width() - 80), min(930, geo.height() - 80))
        if fullscreen:
            self.setScreen(scr)
            self.showFullScreen()
        else:
            self.show()
        self._place_panel()

    def toggle_fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()
        self._place_panel()

    def leave_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self._place_panel()

    def nudge_transparency(self, delta):
        self.panel.set_transparency(self.panel.transparency + delta)
        self.transparencyChanged.emit(self.panel.transparency)

    def set_size_mode(self, mode, save=False):
        """mode: 'AUTO' or a percentage such as '125%' / '1.25'."""
        mode = str(mode or "AUTO")
        if mode.upper() == "AUTO":
            self.size_mode = "AUTO"
            self.panel.set_scale(auto_scale(self.height()))
        else:
            try:
                v = float(mode.rstrip("%"))
                v = v / 100.0 if v > 3 else v
            except ValueError:
                v = 1.0
            self.size_mode = f"{round(v * 100)}%"
            self.panel.set_scale(v)
        self._place_panel()
        if save:
            self.scaleChanged.emit(self.size_mode)

    def nudge_scale(self, delta):
        self.set_size_mode(f"{round((self.panel.scale + delta) * 100)}%", save=True)

    def set_corner(self, corner):
        """A named position (TOP LEFT ... BOTTOM RIGHT) or 'CUSTOM:fx,fy' from a mouse drag."""
        corner = str(corner or "TOP LEFT")
        if corner.startswith("CUSTOM"):
            try:
                fx, fy = (float(v) for v in corner.split(":", 1)[1].split(","))
                self.custom_pos = (min(1.0, max(0.0, fx)), min(1.0, max(0.0, fy)))
                self.corner = "CUSTOM"
            except (ValueError, IndexError):
                self.corner = "TOP LEFT"
        else:
            self.corner = corner if corner in CORNERS else "TOP LEFT"
        self._place_panel()

    def corner_value(self):
        if self.corner == "CUSTOM":
            return f"CUSTOM:{self.custom_pos[0]:.4f},{self.custom_pos[1]:.4f}"
        return self.corner

    def _on_panel_drag(self, global_top_left):
        local = self.mapFromGlobal(global_top_left)
        free_w = max(1, self.width() - self.panel.width())
        free_h = max(1, self.height() - self.panel.height())
        x = min(max(0, local.x()), free_w)
        y = min(max(0, local.y()), free_h)
        self.corner = "CUSTOM"
        self.custom_pos = (x / free_w, y / free_h)
        self.panel.move(self.mapToGlobal(QPoint(x, y)))

    def set_orientation(self, o, save=False):
        self.panel.set_orientation(o)
        self._place_panel()
        if save:
            self.orientationChanged.emit(self.panel.orientation)

    def set_density(self, d, save=False):
        self.panel.set_density(d)
        self._place_panel()
        if save:
            self.densityChanged.emit(self.panel.density)

    def video_output(self):
        """What the capture session should draw into."""
        return self.video.videoSink() if self.fsr_view else self.video

    def fsr_status(self):
        return self.video.status_text() if self.fsr_view else "OFF"

    def _check_gl(self):
        """OpenGL 3.3 missing: use Qt's video widget and the stats panel as an overlay window instead."""
        if not self.fsr_view or self.video.ok is True:
            return
        print("Render Screen: OpenGL unavailable, using the standard video widget.", self.video.error)
        old = self.video
        self.video = _OutputVideo(self)
        self.video.doubleClicked.connect(self.toggle_fullscreen)
        self._lay.replaceWidget(old, self.video)
        old.hide()
        old.deleteLater()
        self.fsr_view = False
        self.embedded = False
        self.videoReplaced.emit()
        self._place_panel()

    # ---- mouse on the panel inside the picture: drag to move, Ctrl + wheel to resize
    def _panel_rect(self):
        pos = self.video._panel_pos if self.fsr_view else None
        return QRect(pos, self.panel.size()) if pos is not None else QRect()

    def eventFilter(self, obj, e):
        if obj is not self.video or not self.embedded:
            return False
        t = e.type()
        if t == QEvent.MouseButtonPress and e.button() == Qt.LeftButton:
            pt = e.position().toPoint()
            r = self._panel_rect()
            if r.contains(pt):
                self._drag_off = pt - r.topLeft()
                self.video.setCursor(Qt.ClosedHandCursor)
                return True
        elif t == QEvent.MouseMove:
            pt = e.position().toPoint()
            if self._drag_off is not None:
                self._drag_to(pt - self._drag_off)
                return True
            self.video.setCursor(Qt.OpenHandCursor if self._panel_rect().contains(pt) else Qt.ArrowCursor)
        elif t == QEvent.MouseButtonRelease and self._drag_off is not None:
            self._drag_off = None
            self.video.setCursor(Qt.OpenHandCursor)
            self.positionChanged.emit(self.corner_value())
            return True
        elif t == QEvent.Wheel and e.modifiers() & Qt.ControlModifier:
            if self._panel_rect().contains(e.position().toPoint()):
                self.nudge_scale(0.1 if e.angleDelta().y() > 0 else -0.1)
                return True
        return False

    def _drag_to(self, local_top_left):
        free_w = max(1, self.width() - self.panel.width())
        free_h = max(1, self.height() - self.panel.height())
        x = min(max(0, local_top_left.x()), free_w)
        y = min(max(0, local_top_left.y()), free_h)
        self.corner = "CUSTOM"
        self.custom_pos = (x / free_w, y / free_h)
        self._place_panel()

    def toggle_framegen(self):
        if self.fsr_view:
            self.video.set_framegen(not self.video.framegen)
            self.framegenChanged.emit(self.video.framegen)

    def toggle_fsr(self):
        if self.fsr_view:  # FSR view: switch between FSR 1 and a plain resize
            self.video.set_fsr(not self.video.fsr)
            self.fsrChanged.emit(self.video.fsr)

    def toggle_density(self):
        self.set_density("NORMAL" if self.panel.density == "COMPACT" else "COMPACT", save=True)

    def toggle_orientation(self):
        self.set_orientation("VERTICAL" if self.panel.orientation == "HORIZONTAL" else "HORIZONTAL", save=True)

    def toggle_stats(self):
        self.show_stats = not self.show_stats
        self._place_panel()

    def _place_panel(self):
        if not hasattr(self, "panel"):
            return  # still constructing
        if self.embedded:
            if self.show_stats:
                x, y = self._panel_xy()
                self.video.set_overlay_pos(QPoint(x, y))
            else:
                self.video.set_overlay_pos(None)
            return
        if self.show_stats and self.isVisible() and not self.isMinimized():
            x, y = self._panel_xy()
            self.panel.move(self.mapToGlobal(QPoint(x, y)))
            if not self.panel.isVisible():
                self.panel.show()
        else:
            self.panel.hide()

    def _panel_xy(self):
        return place_panel(self.corner, self.custom_pos, self.width(), self.height(), self.panel.width(),
                           self.panel.height())

    def update_title(self, fps, resolution):
        self.setWindowTitle(f"Render Screen | {fps:.1f} fps | {resolution}")
        self.panel.fsr_text = self.fsr_status()
        self.panel.fgen_text = self.video.framegen_status() if self.fsr_view else "UNAVAILABLE"

    def moveEvent(self, e):
        super().moveEvent(e)
        self._place_panel()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "panel"):
            self.panel.set_fit(self.width() - 24, self.height() - 24)  # never bigger than the window
            if getattr(self, "size_mode", "") == "AUTO":
                self.panel.set_scale(auto_scale(self.height()))
        self._place_panel()

    def changeEvent(self, e):
        super().changeEvent(e)
        self._place_panel()

    def showEvent(self, e):
        super().showEvent(e)
        self._place_panel()
        QTimer.singleShot(1500, self._check_gl)

    def hideEvent(self, e):
        self.panel.hide()
        super().hideEvent(e)

    def closeEvent(self, e):
        self.panel.hide()
        self.closed.emit()
        super().closeEvent(e)
