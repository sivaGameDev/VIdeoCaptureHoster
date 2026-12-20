# SPDX-License-Identifier: GPL-3.0-only
"""The scene editor: title, colours, background picture, music and countdown of each scene, with a preview.

Every change is kept at once. Viewers only see it when the scene is next switched on, or after
'Show changes to viewers' while the scene is on air.
"""
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QSizePolicy, QSlider, QVBoxLayout, QWidget)

from dashboard import EXTRA_STYLE
from scenes import (SCENES, TITLED, load_scene, logo_places, moving_file, own_logo, render_scene, save_scene)

FILES = {"picture": "Pictures and videos (*.png *.jpg *.jpeg *.bmp *.webp *.mp4 *.mkv *.mov *.webm *.avi *.m4v *.ts "
                    "*.wmv *.flv *.gif)",
         "music": "Sound (*.mp3 *.m4a *.aac *.wav *.flac *.ogg *.opus *.wma);;All files (*)",
         "logo": "Images (*.png *.jpg *.jpeg *.bmp *.webp)",
         "video": "Video (*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.ts);;All files (*)"}
MINUTES = (0, 1, 2, 3, 5, 10, 15, 20, 30, 45, 60)
LOGO_SIZES = (5, 8, 10, 12, 15, 20, 24, 30, 40, 50, 60)      # % of the picture height
LOGO_OPACITY = (100, 80, 60, 40, 20)
PREVIEW = (480, 270)
PREVIEW_SMALL = (320, 180)                   # for a low screen, so the whole editor fits


class SceneEditor(QDialog):
    def __init__(self, ctl):
        super().__init__(ctl.win)
        self.ctl = ctl
        self.s = ctl.s
        self.kind = "starting"
        self.cfg = {}
        self._loading = False
        self._frames = {}                    # video file -> a picture from it, for the preview
        self.setWindowTitle("Scene editor")
        self.setStyleSheet(EXTRA_STYLE)
        root = QVBoxLayout(self)
        root.setSpacing(8)
        self.cmb = QComboBox()
        for key, text in SCENES:
            if key != "game":
                self.cmb.addItem(text, key)
        self.cmb.currentIndexChanged.connect(lambda _i: self.open_scene(self.cmb.currentData()))
        root.addWidget(self.cmb)
        self.view = QLabel(alignment=Qt.AlignCenter)
        self.preview = PREVIEW if ctl.win.screen().availableGeometry().height() >= 860 else PREVIEW_SMALL
        self.view.setFixedSize(*self.preview)
        self.view.setWordWrap(True)
        self.view.setStyleSheet("background: #000; border: 1px solid rgba(255,255,255,0.16);")
        root.addWidget(self.view, 0, Qt.AlignHCenter)

        g = QGridLayout()
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        g.setColumnStretch(1, 1)
        self._rows = {}

        def row(name, label, inner):
            lab = QLabel(label, objectName="muted")
            box = QWidget()
            box.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)     # never squeezed: that cuts the fields
            h = QHBoxLayout(box)
            h.setContentsMargins(0, 0, 0, 0)
            for w in inner:
                h.addWidget(w, 1 if isinstance(w, (QLineEdit, QComboBox, QSlider)) or w.property("grow") else 0)
            n = len(self._rows)
            g.addWidget(lab, n, 0)
            g.addWidget(box, n, 1)
            self._rows[name] = (lab, box)

        self.edt_title = QLineEdit()
        self.edt_title.setMaxLength(60)
        self.edt_title.textEdited.connect(lambda t: self._set("title", t))
        row("title", "Title", [self.edt_title])
        self.edt_line = QLineEdit()
        self.edt_line.setMaxLength(120)
        self.edt_line.setPlaceholderText("Optional line under the title")
        self.edt_line.textEdited.connect(lambda t: self._set("line", t))
        row("line", "Text", [self.edt_line])
        self.colors = {}
        for name, label in (("color", "Text"), ("accent", "Accent"), ("bg", "Back")):
            b = QPushButton(label, objectName="pill")
            b.setProperty("grow", True)
            b.clicked.connect(lambda _c=False, n=name: self._pick_color(n))
            self.colors[name] = b
        row("colors", "Colours", list(self.colors.values()))
        self.files = {}
        self.loops = {}                      # file row -> its "Loop" box, only there with a video
        for name, label in (("picture", "Background"), ("video", "Video file"), ("music", "Music")):
            lab = QLabel("")
            lab.setProperty("grow", True)
            pick = QPushButton("Choose…", objectName="pill")
            pick.clicked.connect(lambda _c=False, n=name: self._pick_file(n))
            clear = QPushButton("Remove", objectName="pill")
            clear.clicked.connect(lambda _c=False, n=name: self._set(n, "", reload=True))
            self.files[name] = (lab, clear)
            inner = [lab, pick, clear]
            if name != "music":
                box = self.loops[name] = QCheckBox("Loop")
                box.setToolTip("On: the video starts again when it ends.\nOff: it plays once, and its last picture stays "
                               "until you switch to another scene.")
                box.toggled.connect(lambda on: self._set("loop", on))
                inner.insert(1, box)
            row(name, label, inner)
        self.chk_logo = QCheckBox("Show")
        self.chk_logo.setToolTip("Show a logo on this scene. Off: no logo, also not the one in the corner of the game.")
        self.chk_logo.toggled.connect(lambda on: self._set("logo_on", on))
        self.cmb_at = QComboBox()
        self.cmb_at.currentIndexChanged.connect(lambda _i: self._set("logo_at", self.cmb_at.currentData()))
        row("logo_on", "Logo", [self.chk_logo, self.cmb_at])
        lab = QLabel("")
        lab.setProperty("grow", True)
        pick = QPushButton("Choose…", objectName="pill")
        pick.clicked.connect(lambda: self._pick_file("logo"))
        clear = QPushButton("Remove", objectName="pill")
        clear.setToolTip("Use the stream's logo again.")
        clear.clicked.connect(lambda: self._set("logo", ""))
        self.files["logo"] = (lab, clear)
        row("logo", "Logo image", [lab, pick, clear])
        self.cmb_lsize, self.cmb_lop = QComboBox(), QComboBox()
        for v in LOGO_SIZES:
            self.cmb_lsize.addItem(f"{v}% tall", v)
        for v in LOGO_OPACITY:
            self.cmb_lop.addItem(f"{v}% solid", v)
        self.cmb_lsize.currentIndexChanged.connect(lambda _i: self._set("logo_size", self.cmb_lsize.currentData()))
        self.cmb_lop.currentIndexChanged.connect(lambda _i: self._set("logo_op", self.cmb_lop.currentData()))
        row("logo_size", "Logo size", [self.cmb_lsize, self.cmb_lop])
        self.sld = QSlider(Qt.Horizontal)
        self.sld.setRange(0, 100)
        self.lbl_volume = QLabel("")
        self.lbl_volume.setFixedWidth(44)
        self.sld.valueChanged.connect(self._volume)
        row("volume", "Volume", [self.sld, self.lbl_volume])
        self.cmb_count = QComboBox()
        for m in MINUTES:
            self.cmb_count.addItem(f"{m} minute{'s' if m > 1 else ''}" if m else "Off", m)
        self.cmb_count.setToolTip("Starts when the scene goes on air, and stays at 00:00 when it is over. "
                                  "You switch to the game yourself.")
        self.cmb_count.currentIndexChanged.connect(lambda _i: self._set("minutes", self.cmb_count.currentData()))
        row("minutes", "Countdown", [self.cmb_count])
        root.addLayout(g)

        self.lbl_note = QLabel("", objectName="small")
        self.lbl_note.setWordWrap(True)
        root.addWidget(self.lbl_note)
        b = QHBoxLayout()
        reset = QPushButton("Reset this scene", objectName="pill")
        reset.clicked.connect(self._reset)
        self.btn_show = QPushButton("Show changes to viewers", objectName="primary")
        self.btn_show.clicked.connect(self._show)
        close = QPushButton("Close", objectName="pill")
        close.clicked.connect(self.close)
        b.addWidget(reset)
        b.addStretch(1)
        b.addWidget(self.btn_show)
        b.addWidget(close)
        root.addLayout(b)
        for btn in self.findChildren(QPushButton):
            btn.setAutoDefault(False)

    # ------------------------------------------------
    def open_scene(self, kind):
        self.kind = kind
        self.cfg = c = load_scene(self.s, kind)
        self._loading = True
        self.cmb.setCurrentIndex(self.cmb.findData(kind))
        self.edt_title.setText(c["title"])
        self.edt_line.setText(c["line"])
        self.sld.setValue(c["volume"])
        self.lbl_volume.setText(f"{c['volume']}%")
        self.cmb_count.setCurrentIndex(max(0, self.cmb_count.findData(c["minutes"])))
        for box in self.loops.values():
            box.setChecked(c["loop"])
        self.chk_logo.setChecked(c["logo_on"])
        self.cmb_at.clear()
        for key, text in logo_places(kind):
            self.cmb_at.addItem(text, key)
        self.cmb_at.setCurrentIndex(max(0, self.cmb_at.findData(c["logo_at"])))
        self.cmb_lsize.setCurrentIndex(max(0, self.cmb_lsize.findData(c["logo_size"])))
        self.cmb_lop.setCurrentIndex(max(0, self.cmb_lop.findData(c["logo_op"])))
        self._loading = False
        titled = kind in TITLED
        shown = {"title": titled, "line": titled, "colors": True, "minutes": True, "picture": kind != "video",
                 "video": kind == "video", "music": kind != "video", "volume": True}
        for name, parts in self._rows.items():
            for w in parts:
                w.setVisible(shown.get(name, True))
        self._refresh()

    def _refresh(self):
        c = self.cfg
        for name, b in self.colors.items():
            ink = "#000" if QColor(c[name]).lightnessF() > 0.55 else "#FFF"
            b.setStyleSheet(f"background: {c[name]}; color: {ink};")
        for name, (lab, clear) in self.files.items():
            path = c[name]
            gone = path and not os.path.isfile(path)
            none = "None" if name != "logo" else "The stream's logo" if os.path.isfile(self.ctl.scene_logo()) else "None chosen yet"
            text = os.path.basename(path) + (" (file not found)" if gone else "") if path else none
            loop = self.loops.get(name)
            if loop is not None:
                loop.setVisible(bool(moving_file(self.kind, c)))
            lab.setText(lab.fontMetrics().elidedText(text, Qt.ElideMiddle, 140 if loop is not None and loop.isVisibleTo(self) else 210))
            lab.setToolTip(path)
            clear.setEnabled(bool(path))
        self.cmb_at.setEnabled(c["logo_on"])
        for name in ("logo", "logo_size"):   # the game's logo has its own settings, on the Streaming page
            for part in self._rows[name]:
                part.setEnabled(c["logo_on"] and c["logo_at"] != "game")
        w, h = self.preview
        dpr = self.devicePixelRatioF()
        m = c["minutes"]
        img = None
        video = moving_file(self.kind, c)
        if video and video not in self._frames:
            self._frames[video] = QImage()
            self.ctl.video_frame(video, lambda pic: (self._frames.__setitem__(video, pic), self._refresh()))
        if self.kind != "video" or video:
            img = render_scene(self.kind, int(w * dpr), int(h * dpr), c, self.ctl.scene_logo(),
                               (m // 10, m % 10, 0, 0) if m else None, video_frame=self._frames.get(video), game_logo=self.ctl.game_logo())
        if img is not None:
            pm = QPixmap.fromImage(img)
            pm.setDevicePixelRatio(dpr)
            self.view.setPixmap(pm)
        elif self.kind == "video":
            self.view.setText("Choose a video file.")
        else:
            self.view.setText("Choose a picture or a video.")
        self.on_air()

    def on_air(self):
        """The panel calls this when the stream or its scene changes."""
        live = self.ctl.scene_on_air() == self.kind
        self.btn_show.setEnabled(live)
        c = self.cfg
        no_logo = c["logo_on"] and not (self.ctl.game_logo() if c["logo_at"] == "game" else own_logo(c, self.ctl.scene_logo()))
        self.lbl_note.setText(("This scene is on air. " if live else "") +
                              (("The game's logo is off, so none is shown here. " if c["logo_at"] == "game" else
                                "No logo image is chosen, so none is shown. ") if no_logo else "") +
                              "Changes are kept as you make them. A video plays with its own sound, or with the "
                              "music if you choose some; either replaces the game's sound. Only play music you have the rights to: YouTube can mute or block a stream "
                              "for it.")
        self._fit()

    def _fit(self):
        """As high as the rows need: with the wrapped note Qt asks for less and cuts the fields."""
        self.ensurePolished()
        self.layout().activate()
        self.setMinimumHeight(self.layout().totalHeightForWidth(self.width()))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if e.size().width() != e.oldSize().width():
            self._fit()


    def _set(self, name, value, reload=False):
        if self._loading or self.cfg.get(name) == value:
            return
        self.cfg[name] = value
        save_scene(self.s, self.kind, self.cfg)
        self._refresh()
        self.ctl.scene_edited(self.kind)

    def _volume(self, v):
        self.lbl_volume.setText(f"{v}%")
        self._set("volume", v)

    def _pick_color(self, name):
        c = QColorDialog.getColor(QColor(self.cfg[name]), self, "Choose a colour")
        if c.isValid():
            self._set(name, c.name())

    def _pick_file(self, name):
        path, _ = QFileDialog.getOpenFileName(self, "Choose a file", os.path.dirname(self.cfg[name]), FILES[name])
        if path:
            self._set(name, path)

    def _reset(self):
        save_scene(self.s, self.kind, {})
        self.open_scene(self.kind)
        self.ctl.scene_edited(self.kind)

    def _show(self):
        self.ctl.show_scene_changes()
