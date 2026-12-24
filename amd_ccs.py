# SPDX-License-Identifier: GPL-3.0-only
"""CaptureStream.

Live preview of any webcam / capture device with audio passthrough, selectable
resolution, FPS and pixel format, recording and screenshots, plus live
whole-PC CPU / GPU / RAM / disk / network status in glass panels.
"""
import os
import sys

if "--stream-worker" in sys.argv[1:]:       # the exe started again as its own stream process (stream_engine.py)
    import stream_core
    stream_core.worker_main()
    sys.exit(0)

import threading
import time
from collections import deque

from PySide6.QtCore import QPointF, QRectF, QSettings, QSize, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import (QAction, QColor, QFont, QGuiApplication, QIcon, QImage, QKeySequence, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap, QRadialGradient)
from PySide6.QtMultimedia import (QAudioInput, QAudioOutput, QCamera, QMediaCaptureSession, QMediaDevices,
                                  QMediaFormat, QMediaRecorder, QVideoFrameFormat)
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QApplication, QBoxLayout, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QMainWindow, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSlider, QSplashScreen,
                               QStackedWidget,
                               QVBoxLayout, QWidget)

from display_capture import DisplayCapture, chosen_devices, is_display
from live_panel import LiveController
from render_screen import RenderScreen, SetupDialog, parse_items
from sysmon import SystemMonitor, hardware_info

APP_NAME = "CaptureStream"
SETTINGS_NAME = "AMD_CCS"          # the app's first name: kept, so everyone's saved settings stay
BRAND = "#FF0A8A"
ACCENT = "#ED1C24"
HINT = "Open Render Screen starts the output · F11 fullscreen · F12 screenshot · Ctrl+R record · Space open/close"

PIXFMT_NAMES = {
    QVideoFrameFormat.PixelFormat.Format_NV12: "NV12 (raw)",
    QVideoFrameFormat.PixelFormat.Format_YUYV: "YUY2 (raw)",
    QVideoFrameFormat.PixelFormat.Format_UYVY: "UYVY (raw)",
    QVideoFrameFormat.PixelFormat.Format_Jpeg: "MJPEG (compressed)",
}
# Raw formats first: lowest latency and no decode cost.
PIXFMT_PREF = [QVideoFrameFormat.PixelFormat.Format_NV12, QVideoFrameFormat.PixelFormat.Format_YUYV,
               QVideoFrameFormat.PixelFormat.Format_UYVY, QVideoFrameFormat.PixelFormat.Format_Jpeg]

STYLE = f"""
* {{ font-family: 'Segoe UI'; font-size: 10pt; color: #F2F2F5; }}
QMainWindow {{ background: #0B0A12; }}
#glass {{ background: rgba(255, 255, 255, 0.07); border: 1px solid rgba(255, 255, 255, 0.16);
          border-radius: 14px; }}
#glassStrong {{ background: rgba(14, 12, 22, 0.55); border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 14px; }}
#brand {{ font-size: 15pt; font-weight: 800; color: white; }}
#brandAccent {{ font-size: 15pt; font-weight: 800; color: {ACCENT}; }}
#panelTitle {{ color: rgba(255,255,255,0.62); font-size: 8.5pt; font-weight: 700; letter-spacing: 1px; }}
#muted {{ color: rgba(255,255,255,0.62); font-size: 9pt; }}
#small {{ color: rgba(255,255,255,0.55); font-size: 8.5pt; }}
#big {{ font-size: 17pt; font-weight: 800; color: white; }}
#statValue {{ font-size: 13pt; font-weight: 700; color: white; }}
QLabel {{ background: transparent; }}
QComboBox {{ background: rgba(0,0,0,0.35); border: 1px solid rgba(255,255,255,0.16); border-radius: 8px;
             padding: 5px 8px; min-height: 18px; }}
QComboBox:hover {{ border-color: {ACCENT}; }}
QLineEdit {{ background: rgba(0,0,0,0.35); border: 1px solid rgba(255,255,255,0.16); border-radius: 8px;
             padding: 5px 8px; min-height: 18px; selection-background-color: {ACCENT}; }}
QLineEdit:hover, QLineEdit:focus {{ border-color: {ACCENT}; }}
QLineEdit:disabled, QComboBox:disabled {{ color: rgba(255,255,255,0.4); }}
QPushButton:disabled {{ color: rgba(255,255,255,0.35); }}
QComboBox QAbstractItemView {{ background: #1A1824; selection-background-color: {ACCENT};
                               border: 1px solid #34313F; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QPushButton {{ background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.16);
               border-radius: 8px; padding: 7px 10px; font-weight: 600; }}
QPushButton:hover {{ background: rgba(255,255,255,0.14); border-color: {ACCENT}; }}
QPushButton#primary {{ background: {ACCENT}; border: none; color: white; }}
QPushButton#primary:hover {{ background: #FF3A41; }}
QPushButton#recording {{ background: rgba(237,28,36,0.35); border: 1px solid {ACCENT}; color: white; }}
QPushButton#plus {{ background: {ACCENT}; border: none; color: white; font-size: 16pt; font-weight: 800;
                    padding: 0px; border-radius: 17px; }}
QPushButton#plus:hover {{ background: #FF3A41; }}
QPushButton#pill {{ border-radius: 14px; padding: 5px 12px; }}
QSlider::groove:horizontal {{ height: 4px; background: rgba(255,255,255,0.18); border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: white; width: 14px; margin: -5px 0; border-radius: 7px; }}
QProgressBar {{ background: rgba(255,255,255,0.12); border: none; border-radius: 3px; }}
QProgressBar::chunk {{ border-radius: 3px; }}
QCheckBox {{ background: transparent; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid rgba(255,255,255,0.25);
                        background: rgba(0,0,0,0.3); }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 8px; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; }}
QScrollBar::handle {{ background: rgba(255,255,255,0.2); border-radius: 4px; min-height: 30px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
"""


# ---------------------------------------------------------------- formatting
def fmt_bytes(n):
    if n is None:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}" if unit in ("GB", "TB") else f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def fmt_rate(bps, bits=False):
    v = bps * 8 if bits else bps
    units = ("bps", "Kbps", "Mbps", "Gbps") if bits else ("B/s", "KB/s", "MB/s", "GB/s")
    for u in units:
        if v < 1000 or u == units[-1]:
            return f"{v:.0f} {u}" if v >= 100 or u == units[0] else f"{v:.1f} {u}"
        v /= 1000 if bits else 1024
    return ""


def fmt_uptime(sec):
    sec = int(sec)
    d, sec = divmod(sec, 86400)
    h, sec = divmod(sec, 3600)
    m, s = divmod(sec, 60)
    return f"{d}d {h:02d}:{m:02d}:{s:02d}" if d else f"{h:02d}:{m:02d}:{s:02d}"


# ---------------------------------------------------------------- widgets
class Sparkline(QWidget):
    """Rolling 60-sample graph. If autoscale, the top is the largest recent value."""

    def __init__(self, colors, autoscale=False, height=36, parent=None):
        super().__init__(parent)
        self.colors = [QColor(c) for c in (colors if isinstance(colors, (list, tuple)) else [colors])]
        self.series = [deque([0.0] * 60, maxlen=60) for _ in self.colors]
        self.autoscale = autoscale
        self.setFixedHeight(height)

    def push(self, *values):
        for s, v in zip(self.series, values):
            s.append(max(0.0, float(v or 0.0)))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        top = 100.0
        if self.autoscale:
            top = max([max(s) for s in self.series] + [1.0]) * 1.15
        p.setPen(QPen(QColor(255, 255, 255, 22), 1))
        for frac in (0.25, 0.5, 0.75):
            p.drawLine(QPointF(0, h * frac), QPointF(w, h * frac))
        for color, data in zip(self.colors, self.series):
            n = len(data)
            pts = [QPointF(i * w / (n - 1), h - 2 - min(1.0, v / top) * (h - 4)) for i, v in enumerate(data)]
            path = QPainterPath(pts[0])
            for pt in pts[1:]:
                path.lineTo(pt)
            fill = QPainterPath(path)
            fill.lineTo(w, h)
            fill.lineTo(0, h)
            grad = QLinearGradient(0, 0, 0, h)
            c1, c2 = QColor(color), QColor(color)
            c1.setAlpha(90)
            c2.setAlpha(0)
            grad.setColorAt(0, c1)
            grad.setColorAt(1, c2)
            p.fillPath(fill, grad)
            p.setPen(QPen(color, 1.7))
            p.drawPath(path)


class CoreBars(QWidget):
    """One small vertical bar per logical CPU core."""

    def __init__(self, color, parent=None):
        super().__init__(parent)
        self.color = QColor(color)
        self.values = []
        self.setFixedHeight(34)

    def set_values(self, values):
        self.values = list(values)
        self.update()

    def paintEvent(self, _):
        if not self.values:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        n = len(self.values)
        gap = 3
        bw = max(2.0, (self.width() - gap * (n - 1)) / n)
        h = self.height()
        for i, v in enumerate(self.values):
            x = i * (bw + gap)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 30))
            p.drawRoundedRect(QRectF(x, 0, bw, h), 2, 2)
            bh = max(2.0, h * min(100.0, v) / 100.0)
            c = QColor(self.color)
            c.setAlpha(140 + int(min(100.0, v)))
            p.setBrush(c)
            p.drawRoundedRect(QRectF(x, h - bh, bw, bh), 2, 2)


class MeterRow(QWidget):
    """label ......... value, with a thin bar under it."""

    def __init__(self, label, color, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        top = QHBoxLayout()
        self.lbl = QLabel(label, objectName="small")
        self.val = QLabel("—", objectName="small")
        top.addWidget(self.lbl)
        top.addStretch()
        top.addWidget(self.val)
        v.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        self.bar.setStyleSheet(f"QProgressBar::chunk {{ background: {color}; }}")
        v.addWidget(self.bar)

    def set(self, pct, text=None):
        self.bar.setValue(int(max(0.0, min(100.0, pct or 0.0)) * 10))
        self.val.setText(text if text is not None else f"{pct or 0:.0f}%")


class GlassPanel(QFrame):
    """Frosted-glass card with a small caps title."""

    def __init__(self, title, parent=None, right_widget=None):
        super().__init__(parent)
        self.setObjectName("glass")
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(14, 12, 14, 12)
        self.outer.setSpacing(8)
        head = QHBoxLayout()
        self.title = QLabel(title.upper(), objectName="panelTitle")
        head.addWidget(self.title)
        head.addStretch()
        if right_widget is not None:
            head.addWidget(right_widget)
        self.outer.addLayout(head)
        self.body = QVBoxLayout()
        self.body.setSpacing(6)
        self.outer.addLayout(self.body)
        self.outer.addStretch()


class StatHead(QWidget):
    """Big percentage + headline sparkline used at the top of each system panel."""

    def __init__(self, colors, autoscale=False, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        row = QHBoxLayout()
        self.value = QLabel("—", objectName="big")
        self.sub = QLabel("", objectName="muted")
        self.sub.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.sub.setWordWrap(True)
        row.addWidget(self.value)
        row.addStretch()
        row.addWidget(self.sub, 1)
        v.addLayout(row)
        self.spark = Sparkline(colors, autoscale=autoscale)
        v.addWidget(self.spark)


class GlassRoot(QWidget):
    """Window background: a static dark gradient, drawn once and cached. It used to show a blurred
    copy of the live video; that copy is no longer made, so the feed is only processed for the
    Render Screen."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.small = None  # tiny downscaled frame (the blur source)
        self._cache = None

    def set_frame_image(self, img):
        if img is None or img.isNull():
            self.small = None
        else:
            step = img.scaled(96, 54, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            self.small = step.scaled(24, 14, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self._cache = None
        self.update()

    def resizeEvent(self, e):
        self._cache = None
        super().resizeEvent(e)

    def _render(self):
        pm = QPixmap(self.size())
        p = QPainter(pm)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        if self.small is not None:
            mid = self.small.scaled(max(1, w // 8), max(1, h // 8), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            p.drawImage(QRectF(0, 0, w, h), mid)
            p.fillRect(self.rect(), QColor(8, 6, 14, 165))
        else:
            p.fillRect(self.rect(), QColor("#0B0A12"))
            for cx, cy, r, col in ((0.15, 0.1, 0.7, QColor(237, 28, 36, 70)),
                                   (0.9, 0.85, 0.8, QColor(194, 24, 122, 70)),
                                   (0.75, 0.15, 0.5, QColor(255, 120, 60, 40))):
                g = QRadialGradient(QPointF(w * cx, h * cy), max(w, h) * r)
                g.setColorAt(0, col)
                g.setColorAt(1, QColor(0, 0, 0, 0))
                p.fillRect(self.rect(), g)
        p.end()
        return pm

    def paintEvent(self, _):
        if self._cache is None or self._cache.size() != self.size():
            self._cache = self._render()
        QPainter(self).drawPixmap(0, 0, self._cache)


class VideoView(QVideoWidget):
    """Video surface: double-click toggles fullscreen, Esc leaves it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAspectRatioMode(Qt.KeepAspectRatio)
        self.setStyleSheet("background: black;")

    def mouseDoubleClickEvent(self, e):
        self.setFullScreen(not self.isFullScreen())

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Escape, Qt.Key_F11) and self.isFullScreen():
            self.setFullScreen(False)
        else:
            super().keyPressEvent(e)


def grid_row(grid, row, label, widget):
    grid.addWidget(QLabel(label, objectName="muted"), row, 0)
    grid.addWidget(widget, row, 1)


# ---------------------------------------------------------------- main window
class MainWindow(QMainWindow):
    ui_style = "old"                # ui_new.py has the other one; both run on the same code below
    live_class = LiveController

    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1640, 920)
        self.settings = QSettings(SETTINGS_NAME, SETTINGS_NAME)

        self.session = QMediaCaptureSession(self)
        self.devices = QMediaDevices(self)
        self.camera = None
        self.audio_in = None
        self.audio_out = QAudioOutput(self)
        self.session.setAudioOutput(self.audio_out)
        self.rec_started = 0.0

        self.frame_times = deque(maxlen=1500)
        self.last_frame = None
        self.frames_total = 0
        self.hitches = 0
        self.dropped = None                  # None: the source puts no time on its frames, so nobody can know
        self._stamp = None                   # the time the source put on the latest frame, in microseconds
        self.render = None  # the Render Screen output window, when open
        self.on_display = False              # a display is being captured: that has no Render Screen
        self.hw = {}
        threading.Thread(target=lambda: setattr(self, "hw", hardware_info()), daemon=True).start()
        self._tick = 0
        self._updating = False

        self._build_ui()
        self._prefer_saved = False

        self.devices.videoInputsChanged.connect(self._refresh_video_devices)
        self.devices.audioInputsChanged.connect(self._refresh_audio_devices)
        self.devices.audioOutputsChanged.connect(self._refresh_audio_devices)
        self._refresh_video_devices()
        self._refresh_audio_devices()

        self.fps_timer = QTimer(self, interval=500, timeout=self._update_live_stats)
        self.fps_timer.start()

        self.monitor = SystemMonitor(interval=1.0)
        self.monitor.gpu_id = str(self.settings.value("stats_gpu", "") or "")
        self.monitor.updated.connect(self._on_stats)
        self.monitor.start()

        self._install_shortcuts()
        self._cols = 0
        QTimer.singleShot(0, self._reflow)

    # ------------------------------------------------------------ UI
    def _build_ui(self):
        self.root = GlassRoot()
        self.setCentralWidget(self.root)
        outer = QVBoxLayout(self.root)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(10)

        # Header
        header = QFrame(objectName="glassStrong")
        hh = QHBoxLayout(header)
        hh.setContentsMargins(14, 8, 14, 8)
        hh.setSpacing(10)
        logo = QLabel()
        pm = QPixmap(asset("CaptureStream.png"))
        if not pm.isNull():
            dpr = self.devicePixelRatioF()
            pm = pm.scaledToHeight(int(38 * dpr), Qt.SmoothTransformation)
            pm.setDevicePixelRatio(dpr)
            logo.setPixmap(pm)
            hh.addWidget(logo)
        brand = QLabel(f"Capture<span style='color:{BRAND}'>Stream</span>", objectName="brand")
        brand.setTextFormat(Qt.RichText)
        hh.addWidget(brand)
        hh.addSpacing(12)
        self.lbl_source = QLabel("", objectName="muted")
        hh.addWidget(self.lbl_source)
        hh.addStretch()
        self.lbl_info = QLabel("", objectName="muted")
        hh.addWidget(self.lbl_info)
        self.lbl_live = QLabel("● OFFLINE")
        self.lbl_live.setStyleSheet("color: rgba(255,255,255,0.55); font-weight: 800;")
        hh.addWidget(self.lbl_live)
        new_ui = QPushButton("✨ Try the new UI", objectName="pill")
        new_ui.setToolTip("Switch to the new design. Your settings stay; you can switch back in its Settings page.")
        new_ui.setFocusPolicy(Qt.NoFocus)
        new_ui.clicked.connect(lambda: self.change_ui("new"))
        hh.addWidget(new_ui)
        outer.addWidget(header)

        # Body: glass panels in columns; the column count follows the window width.
        self.panel_scroll = QScrollArea()
        self.panel_scroll.setWidgetResizable(True)
        self.panel_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.panel_host = QWidget()
        self.panel_host.setAttribute(Qt.WA_TranslucentBackground)
        self.columns = QHBoxLayout(self.panel_host)
        self.columns.setContentsMargins(0, 0, 0, 0)
        self.columns.setSpacing(10)
        self.panel_scroll.setWidget(self.panel_host)
        # One panel: the Render Screen settings (with its open/close button) beside the live PC stats.
        body = QHBoxLayout()
        body.setSpacing(10)
        self.setup_scroll = QScrollArea()
        self.setup_scroll.setWidgetResizable(True)
        self.setup_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setup_scroll.setFrameShape(QFrame.NoFrame)
        self.setup_scroll.setStyleSheet("QScrollArea { background: transparent; }")
        self.setup_form = None
        self._build_setup_form()
        body.addWidget(self.setup_scroll, 3)
        body.addWidget(self.panel_scroll, 2)
        outer.addLayout(body, 1)

        # Footer
        foot = QFrame(objectName="glassStrong")
        fh = QHBoxLayout(foot)
        fh.setContentsMargins(14, 6, 14, 6)
        self.lbl_foot = QLabel(HINT, objectName="small")
        self.lbl_rec = QLabel("", objectName="small")
        self.lbl_uptime = QLabel("", objectName="small")
        fh.addWidget(self.lbl_foot)
        fh.addStretch()
        fh.addWidget(self.lbl_rec)
        fh.addSpacing(14)
        fh.addWidget(self.lbl_uptime)
        outer.addWidget(foot)

        # The source controls still drive the capture, but are set from the Render Screen setup
        # dialog, so this panel is kept off screen.
        self.source_panel = self._build_source_panel()
        self.source_panel.setParent(self.root)
        self.source_panel.hide()
        self.all_panels = [self._build_live_panel(), self._build_controls_panel(), self._build_stream_panel(),
                           self._build_audio_panel(),
                           self._build_cpu_panel(), self._build_gpu_panel(), self._build_mem_panel(),
                           self._build_io_panel()]
        for p in self.all_panels:
            p.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
            p.setMinimumWidth(300)

    def _build_setup_form(self):
        """(Re)build the embedded Render Screen settings from the saved settings."""
        if self.setup_form is not None:
            self.setup_form.save()
            self.setup_form.deleteLater()
        f = SetupDialog(self.settings, embedded=True)
        f.goClicked.connect(self.toggle_render)
        f.applyClicked.connect(self.apply_render)
        f.rescanClicked.connect(self._rescan)
        f.statsGpuChanged.connect(lambda gid: setattr(self.monitor, "gpu_id", gid))
        f.show_card(self.render.card if self.render is not None else "")
        f.set_running(self.capturing, self.on_display)
        self.setup_form = f
        self.setup_scroll.setWidget(f)

    def _rescan(self):
        self._build_setup_form()
        self._refresh_video_devices()
        self._refresh_audio_devices()

    def _build_source_panel(self):
        close = QPushButton("✕", objectName="pill")
        close.setFixedWidth(34)
        close.clicked.connect(lambda: self.source_panel.hide())
        p = GlassPanel("Video source", right_widget=close)
        self.source_panel = p
        self.cmb_video, self.cmb_res, self.cmb_fps, self.cmb_pix = QComboBox(), QComboBox(), QComboBox(), QComboBox()
        for c in (self.cmb_video, self.cmb_res, self.cmb_fps, self.cmb_pix):
            c.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            c.setMinimumContentsLength(10)
        g = QGridLayout()
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        grid_row(g, 0, "Device", self.cmb_video)
        grid_row(g, 1, "Resolution", self.cmb_res)
        grid_row(g, 2, "FPS", self.cmb_fps)
        grid_row(g, 3, "Format", self.cmb_pix)
        g.setColumnStretch(1, 1)
        p.body.addLayout(g)
        row = QHBoxLayout()
        rescan = QPushButton("⟳ Rescan")
        rescan.clicked.connect(lambda: (self._refresh_video_devices(), self._refresh_audio_devices()))
        use = QPushButton("▶ Use source", objectName="primary")
        use.clicked.connect(self.toggle_render)
        row.addWidget(rescan)
        row.addWidget(use, 1)
        p.body.addLayout(row)
        self.cmb_video.currentIndexChanged.connect(self._on_video_device)
        self.cmb_res.currentIndexChanged.connect(self._on_res)
        self.cmb_fps.currentIndexChanged.connect(self._on_fps)
        self.cmb_pix.currentIndexChanged.connect(self._apply_format)
        p.setVisible(False)
        return p

    def _build_audio_panel(self):
        # The audio devices are chosen in the Render Screen settings; the combos stay (hidden) because
        # they drive the capture session. This panel only shows volume and mute.
        p = GlassPanel("Audio")
        self.cmb_ain, self.cmb_aout = QComboBox(), QComboBox()
        for c in (self.cmb_ain, self.cmb_aout):
            c.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            c.setMinimumContentsLength(10)
        g = QGridLayout()
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        grid_row(g, 0, "Input", self.cmb_ain)
        grid_row(g, 1, "Output", self.cmb_aout)
        g.setColumnStretch(1, 1)
        holder = QWidget()
        holder.setLayout(g)
        holder.hide()
        p.body.addWidget(holder)
        self.cmb_ain.currentIndexChanged.connect(self._apply_audio_in)
        self.cmb_aout.currentIndexChanged.connect(self._apply_audio_out)
        vol = QHBoxLayout()
        self.sld_vol = QSlider(Qt.Horizontal)
        self.sld_vol.setRange(0, 100)
        self.sld_vol.setValue(int(self.settings.value("volume", 80)))
        self.lbl_vol = QLabel("", objectName="muted")
        self.lbl_vol.setFixedWidth(36)
        self.chk_mute = QCheckBox("Mute")
        vol.addWidget(self.sld_vol, 1)
        vol.addWidget(self.lbl_vol)
        vol.addWidget(self.chk_mute)
        p.body.addLayout(vol)
        self.sld_vol.valueChanged.connect(self._on_volume)
        self.chk_mute.toggled.connect(self.audio_out.setMuted)
        self._on_volume(self.sld_vol.value())
        return p

    def _build_live_panel(self):
        p = GlassPanel("Go live")
        self.live = self.live_class(self, p)
        self.live.engine.recordingChanged.connect(self._on_rec_state)
        self.live.engine.recorded.connect(self._on_recorded)
        return p

    def _build_controls_panel(self):
        p = GlassPanel("Controls")
        self.btn_full = QPushButton("⛶ Fullscreen")
        self.btn_full.clicked.connect(self.toggle_fullscreen)
        self.btn_shot = QPushButton("📷 Screenshot")
        self.btn_shot.clicked.connect(self.screenshot)
        self.btn_rec = QPushButton("⏺ Record")
        self.btn_rec.clicked.connect(self.toggle_record)
        self.btn_folder = QPushButton("📁 Folder")
        self.btn_folder.clicked.connect(lambda: os.startfile(self._out_dir()))
        g = QGridLayout()
        g.setSpacing(6)
        g.addWidget(self.btn_full, 0, 0)
        g.addWidget(self.btn_shot, 0, 1)
        g.addWidget(self.btn_rec, 1, 0)
        g.addWidget(self.btn_folder, 1, 1)
        p.body.addLayout(g)
        return p

    def _build_stream_panel(self):
        p = GlassPanel("Video feed")
        g = QGridLayout()
        g.setVerticalSpacing(2)
        self.lbl_fps = QLabel("—", objectName="big")
        self.lbl_res_now = QLabel("—", objectName="statValue")
        g.addWidget(QLabel("Real FPS", objectName="small"), 0, 0)
        g.addWidget(QLabel("Signal", objectName="small"), 0, 1)
        g.addWidget(self.lbl_fps, 1, 0)
        g.addWidget(self.lbl_res_now, 1, 1)
        p.body.addLayout(g)
        self.fps_spark = Sparkline("#4ADE80", autoscale=True, height=30)
        p.body.addWidget(self.fps_spark)
        self.lbl_fps_detail = QLabel("", objectName="small")
        self.lbl_fps_detail.setWordWrap(True)
        p.body.addWidget(self.lbl_fps_detail)
        return p

    def _build_cpu_panel(self):
        p = GlassPanel("CPU · whole PC")
        self.cpu_head = StatHead("#ED1C24")
        p.body.addWidget(self.cpu_head)
        self.cpu_cores = CoreBars("#ED1C24")
        p.body.addWidget(self.cpu_cores)
        self.cpu_detail = QLabel("", objectName="small")
        self.cpu_detail.setWordWrap(True)
        p.body.addWidget(self.cpu_detail)
        return p

    def _build_gpu_panel(self):
        p = GlassPanel("GPU · whole PC")
        self.gpu_head = StatHead("#FF8A00")
        p.body.addWidget(self.gpu_head)
        self.gpu_rows = {k: MeterRow(lbl, "#FF8A00") for k, lbl in
                         (("3D", "3D"), ("VideoDecode", "Video decode"), ("VideoEncode", "Video encode"),
                          ("Copy", "Copy"))}
        for r in self.gpu_rows.values():
            p.body.addWidget(r)
        self.vram_row = MeterRow("Dedicated VRAM", "#C2187A")
        p.body.addWidget(self.vram_row)
        return p

    def _build_mem_panel(self):
        p = GlassPanel("Memory · whole PC")
        self.mem_head = StatHead("#3DA9FC")
        p.body.addWidget(self.mem_head)
        self.swap_row = MeterRow("Page file", "#3DA9FC")
        p.body.addWidget(self.swap_row)
        return p

    def _build_io_panel(self):
        p = GlassPanel("Network & disk")
        self.net_head = StatHead(["#4ADE80", "#A78BFA"], autoscale=True)
        p.body.addWidget(self.net_head)
        self.disk_row = MeterRow("Disk active time", "#FACC15")
        p.body.addWidget(self.disk_row)
        self.disk_detail = QLabel("", objectName="small")
        p.body.addWidget(self.disk_detail)
        return p

    MIN_PANEL_W = 300

    def _reflow(self, force=False):
        """Lay the panels out in as many columns as fit the window, shortest column first."""
        avail = self.panel_scroll.viewport().width()
        sp = self.columns.spacing()
        cols = max(1, min(4, (avail + sp) // (self.MIN_PANEL_W + sp)))
        if cols == self._cols and not force:
            return
        self._cols = cols
        while self.columns.count():
            item = self.columns.takeAt(0)
            lay = item.layout()
            if lay is not None:
                while lay.count():
                    lay.takeAt(0)
                lay.deleteLater()
        col_layouts, heights = [], [0] * cols
        for _ in range(cols):
            v = QVBoxLayout()
            v.setSpacing(10)
            col_layouts.append(v)
            self.columns.addLayout(v, 1)
        for p in self.all_panels:
            i = heights.index(min(heights))
            col_layouts[i].addWidget(p)
            heights[i] += p.sizeHint().height() + 10
        for v in col_layouts:
            v.addStretch(1)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._reflow()

    def _install_shortcuts(self):
        for key, fn in ((QKeySequence("F11"), self.toggle_fullscreen), (QKeySequence("F12"), self.screenshot),
                        (QKeySequence("Ctrl+R"), self.toggle_record), (QKeySequence("Space"), self.toggle_render)):
            a = QAction(self)
            a.setShortcut(key)
            a.setShortcutContext(Qt.ApplicationShortcut)
            a.triggered.connect(fn)
            self.addAction(a)

    # ------------------------------------------------------------ devices
    def _refresh_video_devices(self):
        cur = self.cmb_video.currentData()
        cur_id = bytes(cur.id()) if (cur and not self._prefer_saved) else self.settings.value("video_id", b"")
        self._updating = True
        self.cmb_video.clear()
        sel = 0
        for d in chosen_devices(cur_id, cur):
            if bytes(d.id()) == bytes(cur_id or b""):
                sel = self.cmb_video.count()
            self.cmb_video.addItem(d.description(), d)
        if not self.cmb_video.count():
            self.cmb_video.addItem("No video devices found", None)
        self.cmb_video.setCurrentIndex(sel)
        self._updating = False
        self._on_video_device()

    def _refresh_audio_devices(self):
        if self._prefer_saved:
            want_in = self.settings.value("audio_in", "")
            want_out = self.settings.value("audio_out", "")
        else:
            want_in = self.cmb_ain.currentText() or self.settings.value("audio_in", "")
            want_out = self.cmb_aout.currentText() or self.settings.value("audio_out", "")
        self._updating = True
        self.cmb_ain.clear()
        self.cmb_ain.addItem("None (no audio)", None)
        sel_in = 0
        ins = QMediaDevices.audioInputs()
        cam_name = (self.cmb_video.currentText() or "").lower()
        for i, d in enumerate(ins, start=1):
            self.cmb_ain.addItem(d.description(), d)
            if d.description() == want_in:
                sel_in = i
        if not want_in:  # first run: guess the capture device's own audio
            for i, d in enumerate(ins, start=1):
                n = d.description().lower()
                if "usb3" in n or "capture" in n or "hdmi" in n or (cam_name and cam_name.split()[0] in n):
                    sel_in = i
                    break
        self.cmb_aout.clear()
        sel_out = 0
        default_out = QMediaDevices.defaultAudioOutput()
        for i, d in enumerate(QMediaDevices.audioOutputs()):
            self.cmb_aout.addItem(d.description(), d)
            if d.description() == want_out or (not want_out and d.id() == default_out.id()):
                sel_out = i
        self.cmb_ain.setCurrentIndex(sel_in)
        self.cmb_aout.setCurrentIndex(sel_out)
        self._updating = False
        self._apply_audio_in()
        self._apply_audio_out()

    def _formats(self):
        d = self.cmb_video.currentData()
        return d.videoFormats() if d else []

    def _on_video_device(self):
        if self._updating:
            return
        d = self.cmb_video.currentData()
        if d:
            self.settings.setValue("video_id", bytes(d.id()))
            self.lbl_source.setText(d.description())
        else:
            self.lbl_source.setText("No video device")
        resolutions = sorted({(f.resolution().width(), f.resolution().height()) for f in self._formats()},
                             key=lambda r: r[0] * r[1], reverse=True)
        want = self.settings.value("resolution", "1920x1080")
        self._updating = True
        self.cmb_res.clear()
        sel = 0
        for i, (w, h) in enumerate(resolutions):
            self.cmb_res.addItem(f"{w} × {h}", (w, h))
            if f"{w}x{h}" == want:
                sel = i
        self.cmb_res.setCurrentIndex(sel)
        self._updating = False
        self._on_res()

    def _on_res(self):
        if self._updating:
            return
        res = self.cmb_res.currentData()
        fps = sorted({round(f.maxFrameRate(), 2) for f in self._formats()
                      if res and (f.resolution().width(), f.resolution().height()) == res}, reverse=True)
        want = float(self.settings.value("fps", 60))
        self._updating = True
        self.cmb_fps.clear()
        sel = 0
        for i, r in enumerate(fps):
            self.cmb_fps.addItem(f"{r:g} Hz · {r:g} fps", r)
            if abs(r - want) < 0.01:
                sel = i
        self.cmb_fps.setCurrentIndex(sel)
        self._updating = False
        self._on_fps()

    def _on_fps(self):
        if self._updating:
            return
        res, fps = self.cmb_res.currentData(), self.cmb_fps.currentData()
        pixs = {f.pixelFormat() for f in self._formats()
                if res and fps and (f.resolution().width(), f.resolution().height()) == res
                and abs(f.maxFrameRate() - fps) < 0.01}
        ordered = [p for p in PIXFMT_PREF if p in pixs] + [p for p in pixs if p not in PIXFMT_PREF]
        want = self.settings.value("pixfmt", "")
        self._updating = True
        self.cmb_pix.clear()
        sel = 0
        for i, p in enumerate(ordered):
            name = PIXFMT_NAMES.get(p, p.name.replace("Format_", ""))
            self.cmb_pix.addItem(name, p)
            if name == want:
                sel = i
        self.cmb_pix.setCurrentIndex(sel)
        self._updating = False
        self._apply_format()

    def _selected_format(self):
        res, fps, pix = self.cmb_res.currentData(), self.cmb_fps.currentData(), self.cmb_pix.currentData()
        for f in self._formats():
            if ((f.resolution().width(), f.resolution().height()) == res and abs(f.maxFrameRate() - (fps or 0)) < 0.01
                    and f.pixelFormat() == pix):
                return f
        return None

    def _apply_format(self):
        if self._updating:
            return
        res, fps = self.cmb_res.currentData(), self.cmb_fps.currentData()
        if res:
            self.settings.setValue("resolution", f"{res[0]}x{res[1]}")
        if fps:
            self.settings.setValue("fps", fps)
        if self.cmb_pix.currentText():
            self.settings.setValue("pixfmt", self.cmb_pix.currentText())
        if self.camera is not None and self.camera.isActive():
            self.start_capture()

    def _apply_audio_in(self):
        if self._updating:
            return
        d = self.cmb_ain.currentData()
        self.settings.setValue("audio_in", self.cmb_ain.currentText())
        if d is None:
            self.session.setAudioInput(None)
            self.audio_in = None
            return
        if self.audio_in is None:
            self.audio_in = QAudioInput(self)
        self.audio_in.setDevice(d)
        self.session.setAudioInput(self.audio_in)

    def _apply_audio_out(self):
        if self._updating:
            return
        d = self.cmb_aout.currentData()
        if d is not None:
            self.audio_out.setDevice(d)
            self.settings.setValue("audio_out", self.cmb_aout.currentText())

    def _on_volume(self, v):
        self.audio_out.setVolume(v / 100.0)
        self.lbl_vol.setText(f"{v}%")
        self.settings.setValue("volume", v)

    # ------------------------------------------------------------ capture
    def start_capture(self):
        d = self.cmb_video.currentData()
        if d is None:
            self._toast("No video device selected.")
            return
        if self.camera is not None:
            self.camera.stop()
            self.camera.deleteLater()
        f, display = self._selected_format(), is_display(d)
        self.camera = DisplayCapture(d, f, self) if display else QCamera(d, self)
        self.camera.errorOccurred.connect(self._on_video_error)
        self.camera.activeChanged.connect(self._on_active)
        if display:
            self.camera.frameReady.connect(self._on_display_frame)
        elif f is not None:
            self.camera.setCameraFormat(f)
        self.session.setCamera(None if display else self.camera)
        # a capture card's sound is played here; with a display that would be the user's own microphone or PC sound
        self.session.setAudioInput(None if display else self.audio_in)
        self.frame_times.clear()
        self.frames_total = 0
        self.hitches = 0
        self.dropped = None                  # None: the source puts no time on its frames, so nobody can know
        self._stamp = None                   # the time the source put on the latest frame, in microseconds
        self.camera.start()

    def _on_display_frame(self, frame):
        if self.sender() is self.camera:
            self.camera.taken()
            self._on_frame(frame)

    @property
    def capturing(self):
        """The source is running: a capture card in its Render Screen, or a display."""
        return self.render is not None or self.on_display

    def _on_video_error(self, _error, msg):
        self._toast(f"Video error: {msg}")
        if self.on_display and not self.camera.isActive():       # it has given up
            QTimer.singleShot(0, self._display_ended)

    def _display_ended(self):
        if self.on_display:
            self.close_render()
            self.stop_capture()

    def stop_capture(self):
        if self.camera is not None:
            self.camera.stop()
            self.session.setCamera(None)
            self.camera.deleteLater()
            self.camera = None
        self._on_active(False)

    def toggle_capture(self):
        if self.camera is not None and self.camera.isActive():
            self.stop_capture()
        else:
            self.start_capture()

    def toggle_render(self):
        if self.capturing and self.live.streaming:
            self._toast("You are live: end the stream first (this would cut it).")
            return
        if self.capturing:
            self.close_render()
            self.stop_capture()
        else:
            self.open_render()

    def open_render(self):
        """Ask for source type, device, video, audio and screen, then open the Render Screen."""
        if not self.setup_form.save():
            self._toast("No video device to use: connect one and press Rescan devices.")
            return
        self.stop_capture()
        # Load the chosen settings into the main controls.
        self._prefer_saved = True
        try:
            self._refresh_video_devices()
            self._refresh_audio_devices()
        finally:
            self._prefer_saved = False
        if is_display(self.cmb_video.currentData()):             # already in front of the user: no second window
            self.on_display = True
            self.start_capture()
            self.setup_form.set_running(True, True)
            return
        self.render = RenderScreen(show_stats=self.settings.value("rs_stats", True, bool),
                                   fsr=self.settings.value("rs_fsr", "OFF") == "FSR1",
                                   sharpness=int(self.settings.value("rs_sharp", 80)),
                                   framegen=self.settings.value("rs_fgen", "OFF") == "ON")
        self.render.setWindowIcon(self.windowIcon())
        self.render.video.videoSink().videoFrameChanged.connect(self._on_frame)
        self.render.closed.connect(self._on_render_closed)
        self.render.videoReplaced.connect(self._on_render_video_replaced)
        self.render.panel.set_hw(self.hw)
        self.render.panel.set_transparency(int(self.settings.value("rs_alpha", 15)))
        self.render.panel.set_items(parse_items(self.settings.value("rs_items", "")))
        self.render.set_corner(self.settings.value("rs_corner", "TOP LEFT"))
        self.render.set_size_mode(self.settings.value("rs_scale", "AUTO"))
        self.render.set_orientation(self.settings.value("rs_orient", "VERTICAL"))
        self.render.set_density(self.settings.value("rs_density", "COMPACT"))
        self.render.positionChanged.connect(lambda v: self.settings.setValue("rs_corner", v))
        self.render.orientationChanged.connect(lambda v: self.settings.setValue("rs_orient", v))
        self.render.densityChanged.connect(lambda v: self.settings.setValue("rs_density", v))
        self.render.framegenChanged.connect(lambda v: self.settings.setValue("rs_fgen", "ON" if v else "OFF"))
        self.render.scaleChanged.connect(lambda v: self.settings.setValue("rs_scale", v))
        self.render.transparencyChanged.connect(lambda v: self.settings.setValue("rs_alpha", v))
        self.render.fsrChanged.connect(lambda v: self.settings.setValue("rs_fsr", "FSR1" if v else "OFF"))
        # keys and dragging on the Render Screen also move the controls, so APPLY never undoes them
        for sig, name in ((self.render.positionChanged, "rs_corner"), (self.render.orientationChanged, "rs_orient"),
                          (self.render.densityChanged, "rs_density"), (self.render.scaleChanged, "rs_scale"),
                          (self.render.transparencyChanged, "rs_alpha"), (self.render.fsrChanged, "rs_fsr"),
                          (self.render.framegenChanged, "rs_fgen")):
            sig.connect(lambda v, name=name: self.setup_form.sync(name, v))
        self.session.setVideoOutput(self.render.video_output())
        self.render.open_on(int(self.settings.value("rs_screen", 0)), self.settings.value("rs_mode") == "FULLSCREEN",
                            str(self.settings.value("rs_gpu", "") or ""))
        self.setup_form.show_card(self.render.card)
        self.start_capture()
        self.setup_form.set_running(True)

    def apply_render(self):
        """Re-open the Render Screen with the settings changed while it was open."""
        if self.live.streaming:
            self._toast("You are live: end the stream before applying changes (it restarts the capture).")
            return
        if self.capturing:
            self.close_render()
            self.stop_capture()
        self.open_render()

    def _on_render_video_replaced(self):
        if self.render is not None:
            self.render.video.videoSink().videoFrameChanged.connect(self._on_frame)
            self.session.setVideoOutput(self.render.video_output())

    def close_render(self):
        self.live.capture_stopped()
        self.on_display = False
        if self.render is not None:
            r = self.render
            self.render = None
            r.closed.disconnect(self._on_render_closed)
            r.close()
            r.deleteLater()
        self.session.setVideoOutput(None)
        self.setup_form.set_running(False)
        self.setup_form.show_card("")

    def _on_render_closed(self):
        self.live.capture_stopped()
        self.render = None
        self.setup_form.set_running(False)
        self.stop_capture()
        self.session.setVideoOutput(None)

    def capture_metrics(self, now):
        """FPS, frame time, 1% low and longest frame from the real frame arrival times."""
        target = self.cmb_fps.currentData() or 0
        ts = [t for t in self.frame_times if now - t <= 2.0]
        fps = 0.0
        if len(ts) >= 2 and now - ts[-1] < 0.5:
            fps = (len(ts) - 1) / (ts[-1] - ts[0])
        win = [t for t in self.frame_times if now - t <= 10.0]
        gaps = sorted(1000 * (b - a) for a, b in zip(win, win[1:]))
        recent = [1000 * (b - a) for a, b in zip(ts, ts[1:])]
        m = {"fps": fps, "target": target, "frames": self.frames_total, "hitches": self.hitches,
             "dropped": self.dropped, "frame_ms": sum(recent) / len(recent) if recent else 0.0,
             "longest_ms": max(recent) if recent else 0.0, "low1": None}
        if len(gaps) >= 20:
            p99 = gaps[min(len(gaps) - 1, int(len(gaps) * 0.99))]
            m["low1"] = 1000.0 / p99 if p99 > 0 else None
        f = self.last_frame
        m["resolution"] = f"{f.width()}x{f.height()}" if (f is not None and f.isValid()) else "—"
        m["format"] = self.cmb_pix.currentText().split(" ")[0] or "—"
        if self.audio_in is None:
            m["audio"] = "OFF"
        else:
            m["audio"] = "MUTED" if self.audio_out.isMuted() else f"ON {int(self.audio_out.volume() * 100)}%"
        return m

    def _on_active(self, active):
        if active:
            self.lbl_live.setText("● CAPTURING")
            self.lbl_live.setStyleSheet(f"color: {ACCENT}; font-weight: 800;")
        else:
            self.lbl_live.setText("● OFFLINE")
            self.lbl_live.setStyleSheet("color: rgba(255,255,255,0.55); font-weight: 800;")
            self.lbl_fps.setText("—")
            self.lbl_res_now.setText("—")
            self.lbl_info.setText("")
            self.last_frame = None
            self.root.set_frame_image(None)

    def _count_lost(self, stamp, now, target):
        """Count frames that never came, by the time the source put on each frame. Windows hands frames over
        unevenly (late, then two at once), so a late arrival does not mean that a frame was lost."""
        before, self._stamp = self._stamp, stamp if stamp > 0 else None
        if before is None or self._stamp is None or stamp <= before or not target or not self.frame_times:
            return
        if self.dropped is None:
            self.dropped = 0
        gap = (stamp - before) / 1e6
        # a jump of the source's clock that did not really take that long is not a loss
        if self.frames_total > 30 and gap <= now - self.frame_times[-1] + 1.0:
            self.dropped += max(0, round(gap * target) - 1)

    def _on_frame(self, frame):
        now = time.perf_counter()
        target = self.cmb_fps.currentData() or 0
        if self.frame_times and target and self.frames_total > 30:
            gap = now - self.frame_times[-1]
            expected = 1.0 / target
            if gap > 2.5 * expected:
                self.hitches += 1
        if not isinstance(self.camera, DisplayCapture):      # its times are worked out here, so they cannot tell
            self._count_lost(frame.startTime(), now, target)
        self.frame_times.append(now)
        self.frames_total += 1
        self.last_frame = frame
        self.live.push_frame(frame)                 # the same frame also goes to the live stream(s)

    def _update_live_stats(self):
        self._tick += 1
        if self.camera is None or not self.camera.isActive():
            return
        now = time.perf_counter()
        ts = [t for t in self.frame_times if now - t <= 2.0]
        fps = 0.0
        if len(ts) >= 2 and now - ts[-1] < 0.5:
            fps = (len(ts) - 1) / (ts[-1] - ts[0])
        target = self.cmb_fps.currentData() or 0
        self.lbl_fps.setText(f"{fps:.1f}")
        col = "#4ADE80" if target and fps >= target * 0.95 else ("#FACC15" if fps > 0 else "#8A8D99")
        self.lbl_fps.setStyleSheet(f"color: {col};")
        self.fps_spark.push(fps)
        detail = f"Target {target:g} fps · {self.frames_total} frames"
        if len(ts) > 3:
            gaps = [b - a for a, b in zip(ts, ts[1:])]
            detail += f"\nFrame time {1000 * sum(gaps) / len(gaps):.1f} ms (max {1000 * max(gaps):.1f} ms)"
        self.lbl_fps_detail.setText(detail)
        f = self.last_frame
        if f is not None and f.isValid():
            self.lbl_res_now.setText(f"{f.width()}×{f.height()}")
            pix = self.cmb_pix.currentText().split(" ")[0]
            self.lbl_info.setText(f"{f.width()}×{f.height()} @ {fps:.0f} fps · {pix}")
            # No live video backdrop in the main window: the feed is only drawn on the Render Screen.
        if self.frames_total == 0:
            self.lbl_info.setText("Waiting for signal…")
        if self.render is not None:
            m = self.capture_metrics(now)
            if not self.render.panel.hw and self.hw:
                self.render.panel.set_hw(self.hw)
            self.render.panel.push_capture(m)
            self.render.update_title(m["fps"], m["resolution"])
        if self.live.engine.recording:
            s = int(time.time() - self.rec_started)
            self.lbl_rec.setText(f"⏺ REC {s // 60:02d}:{s % 60:02d}")
            self.lbl_rec.setStyleSheet(f"color: {ACCENT}; font-weight: 700;")

    # ------------------------------------------------------------ actions
    def toggle_fullscreen(self):
        if self.render is not None:
            self.render.toggle_fullscreen()
        else:
            self._toast("Display capture has no Render Screen." if self.on_display else "Open the Render Screen first.")

    def _out_dir(self, kind="rec"):
        """Where recordings ("rec") or screenshots ("shot") go: the chosen folder, else Videos\\CaptureStream."""
        chosen = str(self.settings.value(f"{kind}_dir", "") or "")
        if chosen and os.path.isdir(chosen):
            return os.path.normpath(chosen)
        base = QStandardPaths.writableLocation(QStandardPaths.MoviesLocation) or os.path.expanduser("~")
        path = os.path.normpath(os.path.join(base, APP_NAME))
        os.makedirs(path, exist_ok=True)
        return path

    def screenshot(self):
        f = self.last_frame
        if f is None or not f.isValid():
            self._toast("No video frame to capture yet.")
            return ""
        path = os.path.join(self._out_dir("shot"), time.strftime("CaptureStream_%Y%m%d_%H%M%S.png"))
        saved = f.toImage().save(path)
        self._toast(f"Screenshot saved: {path}" if saved else "Could not save screenshot.")
        return path if saved else ""

    def toggle_record(self):
        """Record through the stream encoder (the Go live panel's settings). While live the file is
        a copy of the stream's own encode, so recording adds no second encode."""
        path = os.path.join(self._out_dir(), time.strftime("CaptureStream_%Y%m%d_%H%M%S.mp4"))
        self.live.toggle_record(path)

    def _on_rec_state(self, on):
        if on:
            self.rec_started = time.time()
            self.btn_rec.setText("⏹ Stop rec")
            self.btn_rec.setObjectName("recording")
            ow, oh, ofps = self.live._out_mode()
            self._toast(f"Recording {ow}x{oh} · {ofps:g} fps · {int(self.live.cmb_kbps.currentData()) / 1000:g} Mbps"
                        + (" · copy of the live stream" if self.live.streaming else ""))
        else:
            self.btn_rec.setText("⏺ Record")
            self.btn_rec.setObjectName("")
            self.lbl_rec.setText("")
        self.btn_rec.style().unpolish(self.btn_rec)
        self.btn_rec.style().polish(self.btn_rec)

    last_recording = ""                      # the newest finished file, for the command line

    def _on_recorded(self, text, ok):
        self.last_recording = os.path.normpath(text) if ok else f"Not saved: {text}"
        self._toast(f"Recording saved: {os.path.normpath(text)}" if ok else text)

    def _toast(self, msg):
        self.lbl_foot.setText(msg)
        QTimer.singleShot(6000, lambda: self.lbl_foot.setText(HINT))

    # ------------------------------------------------------------ system status
    def _on_stats(self, d):
        if self.render is not None:
            self.render.panel.push_system(d)
        # CPU
        cores = d.get("cpu_cores") or []
        self.cpu_head.value.setText(f"{d['cpu']:.0f}%")
        self.cpu_head.sub.setText(f"{d['cpu_mhz'] / 1000:.2f} GHz" if d.get("cpu_mhz") else "")
        self.cpu_head.spark.push(d["cpu"])
        self.cpu_cores.set_values(cores)
        self.cpu_detail.setText(f"{len(cores)} logical cores · {d['procs']} processes")
        # GPU
        if d["gpu"] is None:
            self.gpu_head.value.setText("N/A")
        else:
            self.gpu_head.value.setText(f"{d['gpu']:.0f}%")
        self.gpu_head.sub.setText(d["gpu_name"])
        if self.hw:                          # the hardware lines name the same card as the figures
            self.hw.update(gpu_name=d["gpu_name"], vram_total=d["vram_total"])
        self.gpu_head.spark.push(d["gpu"])
        eng = d.get("gpu_engines") or {}
        for k, row in self.gpu_rows.items():
            row.set(eng.get(k, 0.0))
        if d.get("vram_used") is not None and d.get("vram_total"):
            self.vram_row.set(100.0 * d["vram_used"] / d["vram_total"],
                              f"{fmt_bytes(d['vram_used'])} / {fmt_bytes(d['vram_total'])}")
        elif d.get("vram_used") is not None:
            self.vram_row.set(0, fmt_bytes(d["vram_used"]))
        # Memory
        self.mem_head.value.setText(f"{d['ram']:.0f}%")
        self.mem_head.sub.setText(f"{fmt_bytes(d['ram_used'])} / {fmt_bytes(d['ram_total'])}\n"
                                  f"{fmt_bytes(d['ram_avail'])} available")
        self.mem_head.spark.push(d["ram"])
        if d.get("swap_total"):
            self.swap_row.set(100.0 * d["swap_used"] / d["swap_total"],
                              f"{fmt_bytes(d['swap_used'])} / {fmt_bytes(d['swap_total'])}")
        # Network & disk
        self.net_head.value.setText(f"↓ {fmt_rate(d['net_down'], bits=True)}")
        self.net_head.value.setStyleSheet("font-size: 13pt; color: #4ADE80;")
        self.net_head.sub.setText(f"↑ {fmt_rate(d['net_up'], bits=True)}")
        self.net_head.sub.setStyleSheet("color: #A78BFA; font-weight: 700;")
        self.net_head.spark.push(d["net_down"], d["net_up"])
        if d.get("disk_active") is not None:
            self.disk_row.set(d["disk_active"])
        self.disk_detail.setText(f"Read {fmt_rate(d['disk_read'])} · Write {fmt_rate(d['disk_write'])}")
        self.lbl_uptime.setText(f"PC uptime {fmt_uptime(d['uptime'])}")

    def change_ui(self, style):
        """Swap this window for the other design, with the same settings."""
        if not self.live.idle or self.live.engine.saving or self.live._busy:
            self._toast("End the stream or recording first, then switch the design.")
            return
        self.settings.setValue("ui_style", style)
        self.settings.sync()
        QTimer.singleShot(0, lambda: swap_window(self, style))

    def closeEvent(self, e):
        self.live.shutdown()
        self.close_render()
        self.monitor.stop()
        if self.camera is not None:
            self.camera.stop()
        super().closeEvent(e)


def asset(name):
    """A picture from assets/ (inside the exe when built)."""
    return os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "assets", name)


def make_splash():
    """The banner shown while the window is being prepared, or None when the picture is missing."""
    pm = QPixmap(asset("banner.jpg"))
    if pm.isNull():
        return None
    scr = QGuiApplication.primaryScreen()
    dpr = scr.devicePixelRatio()
    pm = pm.scaledToWidth(int(min(760, scr.availableGeometry().width() * 0.6) * dpr), Qt.SmoothTransformation)
    pm.setDevicePixelRatio(dpr)
    return QSplashScreen(pm)


def make_window(style):
    """The main window in the chosen design, with the app's style sheet to match."""
    sys.modules.setdefault("amd_ccs", sys.modules[__name__])   # started as a script: ui_new uses this copy
    app = QApplication.instance()
    if style == "old":
        app.setStyleSheet(STYLE)
        return MainWindow()
    import theme
    import ui_new
    app.setStyleSheet(theme.qss(asset))
    return ui_new.NewWindow()


def swap_window(old, style):
    app = QApplication.instance()
    app.setQuitOnLastWindowClosed(False)
    geo, full = old.geometry(), old.isMaximized()
    old.close()
    app.window = w = make_window(style)
    w.setGeometry(geo)
    w.showMaximized() if full else w.show()
    old.deleteLater()
    app.setQuitOnLastWindowClosed(True)


def self_test(report):
    """'CaptureStream.exe --self-test FILE': does this build have everything it needs? Makes both designs, unseen
    and with empty settings of its own, and writes the result to FILE. Opens no device, sends nothing."""
    import tempfile
    import traceback
    from command_link import CommandLink
    from version import VERSION
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    folder = tempfile.mkdtemp()
    real = QSettings
    globals()["QSettings"] = lambda *_a: real(os.path.join(folder, "test.ini"), real.IniFormat)
    lines, code = [f"CaptureStream {VERSION}"], 0
    try:
        app = QApplication.instance() or QApplication(sys.argv[:1])
        app.setStyle("Fusion")
        for name in ("CaptureStream.png", "banner.jpg", "ui_chevron.png", "ui_tick.png"):
            if QPixmap(asset(name)).isNull():
                raise RuntimeError(f"missing picture: {name}")
        for style in ("new", "old"):
            w = make_window(style)
            w.show()
            for page in getattr(w, "pages", []):
                page.grab()
            w.grab()
            link = CommandLink(lambda w=w: w, f"CaptureStream.self-test.{os.getpid()}")
            if not link.server.isListening() or link.run({"do": "status"})["state"] != "offline" or not link.run({"do": "settings"}):
                raise RuntimeError("the command line cannot reach the app")
            link.server.close()
            w.close()
            lines.append(f"design '{style}': ok")
        lines.append("PASSED")
    except Exception:       # noqa: BLE001 - written to the report
        lines += [traceback.format_exc(), "FAILED"]
        code = 1
    finally:
        globals()["QSettings"] = real
    with open(report, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return code


def main():
    if "--self-test" in sys.argv[1:-1]:
        code = self_test(sys.argv[sys.argv.index("--self-test") + 1])
        os._exit(code)                       # at once: the system monitor's threads need no goodbye
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CaptureStream.App")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(asset("CaptureStream.png")))
    splash, shown = make_splash(), time.monotonic()
    if splash is not None:
        splash.show()
        app.processEvents()
    app.window = w = make_window(str(QSettings(SETTINGS_NAME, SETTINGS_NAME).value("ui_style", "new")))

    from command_link import CommandLink
    app.commands = CommandLink(lambda: app.window)

    def ready():
        w.show()
        if splash is not None:
            splash.finish(w)
    # long enough to be seen, never longer than that
    QTimer.singleShot(max(0, int(1200 - (time.monotonic() - shown) * 1000)) if splash is not None else 0, ready)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
