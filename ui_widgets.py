# SPDX-License-Identifier: GPL-3.0-only
"""Reusable parts of the new design. Colours come from theme.py, never from here."""
from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSizePolicy, QSlider, QVBoxLayout, QWidget)

import theme as T
from amd_ccs import GlassPanel
from render_screen import StatsPanel, auto_scale, place_panel


def put_text(label, text):
    """Change a label only when its text really changed: no needless redraw."""
    if label.text() != text:
        label.setText(text)


def restyle(w, name=None, **props):
    """Change a widget's style name or properties and redraw it."""
    changed = name is not None and w.objectName() != name
    if changed:
        w.setObjectName(name)
    for k, v in props.items():
        if w.property(k) != v:
            w.setProperty(k, v)
            changed = True
    if changed:
        w.style().unpolish(w)
        w.style().polish(w)


def button(text, fn=None, kind="", icon="", look="", tip=""):
    b = QPushButton(text)
    if kind:
        b.setObjectName(kind)
    if look:
        b.setProperty("look", look)
    if icon:
        b.setIcon(T.icon(icon, T.BG if kind == "primary" else T.TEXT, gap=7))
        b.setIconSize(QSize(25, 18))
    if tip:
        b.setToolTip(tip)
    if fn:
        b.clicked.connect(lambda _checked=False: fn())
    return b


class WheelGuard(QObject):
    """Scrolling a page must not change a list or slider that happens to be under the mouse."""

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Wheel and not obj.hasFocus():
            e.ignore()
            return True
        return False


class Slot(QWidget):
    """A place for one widget that can be swapped for a new one (the settings form is rebuilt on a rescan)."""

    def __init__(self):
        super().__init__()
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self.widget = None

    def put(self, w):
        old, self.widget = self.widget, w
        if old is not None:
            self._lay.removeWidget(old)
            old.hide()
            old.deleteLater()
        self._lay.addWidget(w, 1)
        w.show()


def row(label, *widgets, width=120):
    """label on the left, its control(s) on the right."""
    box = QWidget()
    h = QHBoxLayout(box)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(8)
    lab = QLabel(label, objectName="muted")
    lab.setFixedWidth(width)
    h.addWidget(lab)
    for i, w in enumerate(widgets):
        if isinstance(w, QComboBox):
            w.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            w.setMinimumContentsLength(8)
            w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        h.addWidget(w, 1 if i == 0 else 0)
    return box


class Page(QScrollArea):
    """One workspace: a title, a line of help and a scrolling body."""

    def __init__(self, title, text=""):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        self.setWidget(host)
        self.body = QVBoxLayout(host)
        self.body.setContentsMargins(20, 16, 20, 16)
        self.body.setSpacing(12)
        self.head = QHBoxLayout()
        v = QVBoxLayout()
        v.setSpacing(0)
        v.addWidget(QLabel(title, objectName="pageTitle"))
        if text:
            v.addWidget(QLabel(text, objectName="muted"))
        self.head.addLayout(v)
        self.head.addStretch(1)
        self.body.addLayout(self.head)


class CardGrid(QWidget):
    """Cards side by side, or under each other when the window is narrow.
    add(card, span): span = how many of the `cols` columns the card takes."""

    def __init__(self, cols, min_col):
        super().__init__()
        self.cols, self.min_col, self.cards, self._now = cols, min_col, [], 0
        self.g = QGridLayout(self)
        self.g.setContentsMargins(0, 0, 0, 0)
        self.g.setSpacing(12)

    def add(self, card, span=1):
        card.setMinimumWidth(0)
        self.cards.append((card, span))
        self._now = 0
        self._place()
        return card

    def _place(self):
        n = max(1, min(self.cols, (self.width() + 12) // (self.min_col + 12)))
        if n == self._now:
            return
        for c in range(self.cols):
            self.g.setColumnStretch(c, 1 if c < n else 0)
        self._now = n
        r = c = 0
        for card, span in self.cards:
            s = min(n, span)
            if c + s > n:
                r, c = r + 1, 0
            self.g.addWidget(card, r, c, 1, s)
            c += s

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place()

    def minimumSizeHint(self):
        return QSize(self.min_col, super().minimumSizeHint().height())


class Chip(QLabel):
    """A rounded status label, e.g. '● CAPTURE ACTIVE'."""

    def __init__(self, text="", color=T.DIM):
        super().__init__(objectName="chip")
        self._color = None
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.show_state(text, color)

    def show_state(self, text, color):
        put_text(self, text)
        if color != self._color:
            self._color = color
            self.setStyleSheet(f"color: {color};")


class Gauge(QWidget):
    """Ring gauge: value in the middle, name below. None shows a dash and an empty ring."""

    def __init__(self, name, color):
        super().__init__()
        self.name, self.color, self.pct, self.text = name, QColor(color), None, "—"
        self.setMinimumSize(84, 108)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName(name)

    def set(self, pct, text):
        pct = None if pct is None else max(0.0, min(100.0, pct))
        if (pct, text) != (self.pct, self.text):
            self.pct, self.text = pct, text
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        d = min(self.width() - 8, self.height() - 26)
        box = QRectF((self.width() - d) / 2 + 4, 4, d - 8, d - 8)
        p.setPen(QPen(QColor(T.LINE), 7, Qt.SolidLine, Qt.FlatCap))
        p.drawArc(box, 225 * 16, -270 * 16)
        if self.pct:
            p.setPen(QPen(self.color, 7, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(box, 225 * 16, round(-270 * 16 * self.pct / 100))
        f = QFont("Segoe UI")
        f.setPixelSize(17 if len(self.text) < 6 else 13)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(T.TEXT))
        p.drawText(box, Qt.AlignCenter, self.text)
        f.setPixelSize(12)
        p.setFont(f)
        p.setPen(QColor(T.DIM))
        p.drawText(QRectF(0, self.height() - 20, self.width(), 18), Qt.AlignCenter, self.name)


class Tile(QFrame):
    """A small box with a name and one value."""

    def __init__(self, name):
        super().__init__(objectName="tile")
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 7, 10, 7)
        v.setSpacing(0)
        v.addWidget(QLabel(name, objectName="small"))
        self.value = QLabel("—", objectName="statValue")
        v.addWidget(self.value)

    def set(self, text):
        put_text(self.value, text)


class Toast(QLabel):
    """A message over the bottom of the window for 6 seconds."""

    def __init__(self, parent):
        super().__init__(parent, objectName="toast")
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignCenter)
        self.timer = QTimer(self, singleShot=True, interval=6000, timeout=self.hide)
        self.hide()

    def say(self, text):
        self.setText(text)
        self.place()
        self.show()
        self.raise_()
        self.timer.start()

    def place(self):
        p = self.parentWidget()
        w = min(p.width() - 80, self.fontMetrics().horizontalAdvance(self.text()) + 60)
        self.setFixedWidth(max(200, w))
        self.setFixedHeight(self.heightForWidth(self.width()))
        self.move((p.width() - self.width()) // 2, p.height() - self.height() - 46)


class SceneCard(QFrame):
    """One scene: its picture, name, whether viewers see it, and its buttons."""

    def __init__(self, kind, name, show, edit, logo):
        super().__init__(objectName="sceneCard")
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)
        self.thumb = QLabel(objectName="thumb", alignment=Qt.AlignCenter)
        self.thumb.setMinimumWidth(100)
        self._pm = None
        v.addWidget(self.thumb)
        h = QHBoxLayout()
        h.addWidget(QLabel(name, objectName="statValue"))
        h.addStretch(1)
        self.state = QLabel("", objectName="small")
        h.addWidget(self.state)
        v.addLayout(h)
        h = QHBoxLayout()
        self.btn_show = button("Show this scene", lambda: show(kind), "pill")
        h.addWidget(self.btn_show, 1)
        self.btn_edit = button("Edit", lambda: edit(kind), "pill", "edit")
        self.btn_edit.setVisible(kind != "game")
        self.chk_logo = QCheckBox("Logo")
        self.chk_logo.setToolTip("Show a logo on this scene. Choose its image, place and size with Edit.\n"
                                 "While the scene is on air, viewers see the change at once, with any other change you made to it.")
        self.chk_logo.setVisible(kind != "game")
        self.chk_logo.toggled.connect(lambda on: logo(kind, on))
        h.addWidget(self.chk_logo)
        h.addWidget(self.btn_edit)
        v.addLayout(h)

    def picture(self, pm):
        """A 16:9 picture that fills the top of the card."""
        self._pm = pm
        self._fit()

    def _fit(self):
        w = self.width() - 22
        self.thumb.setFixedHeight(max(90, round(w * 9 / 16)))
        if self._pm is not None:
            dpr = self.devicePixelRatioF()
            pm = self._pm.scaled(QSize(round(w * dpr), round(w * 9 / 16 * dpr)), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            pm.setDevicePixelRatio(dpr)
            self.thumb.setPixmap(pm)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if e.size().width() != e.oldSize().width():
            self._fit()

    def set_active(self, active, on_air):
        restyle(self, active="true" if active else "false")
        put_text(self.state, "● ON AIR" if on_air else ("SELECTED" if active else ""))
        self.state.setStyleSheet(f"color: {T.PINK if on_air else T.CYAN}; font-weight: 700;")


class OverlayEditor(QWidget):
    """The Render Screen in small, with the real stats panel on it (real values, no game picture).
    Drag the panel to move it; drag its round handle, or Ctrl + wheel, to resize it."""

    moved = Signal(str)         # "CUSTOM:x,y"
    resized = Signal(str)       # "110%"

    def __init__(self):
        super().__init__()
        self.panel = StatsPanel(self)
        self.panel.hide()
        self.panel.changed.connect(self.update)
        self.target = QSize(1920, 1080)      # the Render Screen's size
        self.corner, self.custom, self.mode, self.shown = "TOP LEFT", (0.0, 0.0), "AUTO", True
        self._drag = None                    # ("move", offset) / ("size", fixed point, sides)
        self.setMouseTracking(True)
        self.setMinimumHeight(240)
        pol = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        pol.setHeightForWidth(True)
        self.setSizePolicy(pol)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return round(w * self.target.height() / self.target.width())

    def sizeHint(self):
        return QSize(640, self.heightForWidth(640))

    # ---- what to show
    def set_target(self, size):
        if size != self.target and not size.isEmpty():
            self.target = size
            self.updateGeometry()
        self.panel.set_fit(size.width() - 24, size.height() - 24)
        self._scale()

    def set_place(self, corner):
        if self._drag:
            return
        if corner.startswith("CUSTOM"):
            x, y = corner.split(":", 1)[1].split(",")
            self.corner, self.custom = "CUSTOM", (float(x), float(y))
        else:
            self.corner = corner
        self.update()

    def set_size_mode(self, mode):
        self.mode = mode
        self._scale()

    def _scale(self):
        self.panel.set_scale(auto_scale(self.target.height()) if self.mode == "AUTO" else float(self.mode.rstrip("%")) / 100)
        self.update()

    # ---- geometry: "big" = Render Screen pixels, divided by k on this widget
    def _screen(self):
        k = min(self.width() / self.target.width(), self.height() / self.target.height())
        w, h = self.target.width() * k, self.target.height() * k
        return k, QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def _rect(self):
        pw, ph = self.panel.width(), self.panel.height()
        x, y = place_panel(self.corner, self.custom, self.target.width(), self.target.height(), pw, ph)
        return QRectF(x, y, pw, ph)

    def _handle(self):
        """(handle, opposite corner) of the panel in big pixels: the handle is on the side that is free to grow."""
        r = self._rect()
        right, bottom = "RIGHT" not in self.corner, "BOTTOM" not in self.corner
        a = QPointF(r.right() if right else r.left(), r.bottom() if bottom else r.top())
        b = QPointF(r.left() if right else r.right(), r.top() if bottom else r.bottom())
        return a, b

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        k, scr = self._screen()
        p.setPen(QPen(QColor(T.LINE), 1))
        p.setBrush(QColor("#06050A"))
        p.drawRoundedRect(scr.adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
        p.setPen(QPen(QColor(255, 255, 255, 14), 1))
        for i in (1, 2):
            p.drawLine(QPointF(scr.left() + scr.width() * i / 3, scr.top()), QPointF(scr.left() + scr.width() * i / 3, scr.bottom()))
            p.drawLine(QPointF(scr.left(), scr.top() + scr.height() * i / 3), QPointF(scr.right(), scr.top() + scr.height() * i / 3))
        p.setPen(QColor(T.OFF))
        p.drawText(scr, Qt.AlignCenter, f"Your game fills this area\n{self.target.width()} × {self.target.height()}"
                   + ("" if self.shown else "\n\nThe stats panel is off"))
        if not self.shown:
            return
        r = self._rect()
        box = QRectF(scr.left() + r.x() * k, scr.top() + r.y() * k, r.width() * k, r.height() * k)
        dpr = self.devicePixelRatioF()
        img = self.panel.render_image(max(0.25, k * dpr))
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(box, img, QRectF(0, 0, img.width(), img.height()))
        p.setPen(QPen(QColor(T.PINK), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawRect(box)
        a, _b = self._handle()
        p.setBrush(QColor(T.CYAN))
        p.setPen(QPen(QColor(T.BG), 2))
        p.drawEllipse(QPointF(scr.left() + a.x() * k, scr.top() + a.y() * k), 7, 7)

    # ---- mouse
    def _big(self, pos):
        k, scr = self._screen()
        return QPointF((pos.x() - scr.left()) / k, (pos.y() - scr.top()) / k), k

    def _hit(self, pos):
        if not self.shown:
            return None
        q, k = self._big(pos)
        a, b = self._handle()
        if (q - a).manhattanLength() * k < 16:
            return "size", a, b
        return ("move", q - self._rect().topLeft()) if self._rect().contains(q) else None

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = self._hit(e.position())
            if self._drag and self._drag[0] == "size":
                self._drag += (self.panel.width() / self.panel.eff_scale,)

    def mouseMoveEvent(self, e):
        if not self._drag:
            hit = self._hit(e.position())
            self.setCursor(Qt.ArrowCursor if hit is None else Qt.SizeAllCursor if hit[0] == "move" else Qt.SizeFDiagCursor)
            return
        q, _k = self._big(e.position())
        if self._drag[0] == "move":
            tl = q - self._drag[1]
            self._put(tl.x(), tl.y())
        else:
            fixed, base_w = self._drag[2], self._drag[3]
            wide = abs(q.x() - fixed.x())
            if "CENTER" in self.corner:
                wide = 2 * abs(q.x() - self.target.width() / 2)
            pct = max(50, min(250, 5 * round(100 * wide / base_w / 5)))
            if f"{pct}%" != self.mode:
                self.set_size_mode(f"{pct}%")
                if self.corner == "CUSTOM":      # keep the opposite corner where it is while resizing
                    self._put(fixed.x(), fixed.y())
        self.update()

    def _put(self, x, y):
        free_w = max(1, self.target.width() - self.panel.width())
        free_h = max(1, self.target.height() - self.panel.height())
        self.corner = "CUSTOM"
        self.custom = (min(1.0, max(0.0, x / free_w)), min(1.0, max(0.0, y / free_h)))

    def _place_value(self):
        return f"CUSTOM:{self.custom[0]:.4f},{self.custom[1]:.4f}"

    def mouseReleaseEvent(self, _e):
        drag, self._drag = self._drag, None
        if not drag:
            return
        if drag[0] == "size":
            self.resized.emit(self.mode)
        if self.corner == "CUSTOM":
            self.moved.emit(self._place_value())

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier and self.shown:
            pct = round(self.panel.scale * 100) + (10 if e.angleDelta().y() > 0 else -10)
            self.set_size_mode(f"{max(50, min(250, pct))}%")
            self.resized.emit(self.mode)
            e.accept()
        else:
            e.ignore()
