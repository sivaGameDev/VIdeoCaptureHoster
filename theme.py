# SPDX-License-Identifier: GPL-3.0-only
"""Look of the new design: every colour, the style sheet and the icons, in one place."""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPixmap

BG = "#0B0A12"
PANEL = "#151321"
PANEL2 = "#1B1928"
FIELD = "#211E30"
LINE = "#2B2740"
PINK = "#FF0A8A"
CYAN = "#4FE3FF"
PURPLE = "#A78BFA"
TEXT = "#F2F2F5"
DIM = "#9692A5"
OFF = "#5E5A70"
GREEN = "#4ADE80"
YELLOW = "#FACC15"
RED = "#FF4545"
BLUE = "#3DA9FC"
ORANGE = "#FF8A00"
GRADIENT = f"qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {PINK}, stop:1 {CYAN})"


def qss(asset):
    chevron, tick = (asset(n).replace("\\", "/") for n in ("ui_chevron.png", "ui_tick.png"))
    return f"""
* {{ font-family: 'Segoe UI'; font-size: 10pt; color: {TEXT}; }}
QMainWindow, QDialog, #root {{ background: {BG}; }}
QLabel, QCheckBox, QRadioButton {{ background: transparent; }}
QToolTip {{ background: {PANEL2}; color: {TEXT}; border: 1px solid {LINE}; padding: 5px 7px; }}

/* header, sidebar, status bar */
#header {{ background: {PANEL}; border: none; border-bottom: 1px solid {LINE}; }}
#sidebar {{ background: {PANEL}; border: none; border-right: 1px solid {LINE}; }}
#statusbar {{ background: {PANEL}; border: none; border-top: 1px solid {LINE}; }}
#statusbar QLabel {{ font-size: 8.5pt; color: {DIM}; }}
#brand {{ font-size: 15pt; font-weight: 800; color: white; }}
#vline {{ background: {LINE}; min-width: 1px; max-width: 1px; border: none; }}
#chip {{ background: {PANEL2}; border: 1px solid {LINE}; border-radius: 11px; padding: 4px 12px;
         font-size: 8.5pt; font-weight: 700; }}
QPushButton#nav {{ text-align: left; padding: 10px 14px; border: none; border-left: 3px solid transparent;
                   border-radius: 9px; background: transparent; color: {DIM}; font-weight: 600; font-size: 10.5pt; }}
QPushButton#nav:hover {{ background: {PANEL2}; color: {TEXT}; }}
QPushButton#nav:checked {{ color: white; border-left: 3px solid {PINK};
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 rgba(255,10,138,0.30), stop:1 rgba(79,227,255,0.10)); }}

/* text */
#pageTitle {{ font-size: 17pt; font-weight: 800; color: white; }}
#muted {{ color: {DIM}; font-size: 9.5pt; }}
#small, #step {{ color: {DIM}; font-size: 8.5pt; }}
#big {{ font-size: 18pt; font-weight: 800; color: white; }}
#statValue {{ font-size: 13pt; font-weight: 700; color: white; }}
#panelTitle {{ color: {DIM}; font-size: 8.5pt; font-weight: 700; letter-spacing: 1px; }}
#key {{ background: {PANEL2}; border: 1px solid {LINE}; border-radius: 6px; padding: 3px 10px; font-size: 8.5pt;
        font-weight: 700; }}
#notice {{ background: rgba(250,204,21,0.10); border: 1px solid rgba(250,204,21,0.35); border-radius: 8px;
           padding: 8px 10px; color: {TEXT}; font-size: 9pt; }}
#activity {{ background: transparent; border: none; padding: 0; }}
#toast {{ background: {PANEL2}; border: 1px solid {PURPLE}; border-radius: 10px; padding: 10px 18px; font-weight: 600; }}

/* panels */
#glass {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: 12px; }}
#tile {{ background: {PANEL2}; border: 1px solid {LINE}; border-radius: 9px; }}
#sceneCard {{ background: {PANEL2}; border: 1px solid {LINE}; border-radius: 12px; }}
#sceneCard[active="true"] {{ border: 2px solid {PINK}; }}
#thumb {{ background: #06050A; border-radius: 6px; color: {DIM}; }}

/* fields */
QComboBox, QLineEdit, QPlainTextEdit, QDateTimeEdit, QListWidget {{ background: {FIELD}; border: 1px solid {LINE};
    border-radius: 8px; padding: 6px 10px; selection-background-color: {PINK}; }}
QComboBox, QLineEdit, QDateTimeEdit {{ min-height: 20px; }}
QComboBox:hover, QLineEdit:hover, QDateTimeEdit:hover {{ border-color: {PURPLE}; }}
QComboBox:focus, QLineEdit:focus, QPlainTextEdit:focus, QListWidget:focus {{ border-color: {CYAN}; }}
QComboBox:disabled, QLineEdit:disabled, QDateTimeEdit:disabled, QListWidget:disabled {{ color: {OFF};
    background: {PANEL}; border-color: #221F33; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {PANEL2}; border: 1px solid {LINE}; selection-background-color: {PINK};
                               outline: none; padding: 3px; }}
QListWidget {{ padding: 4px; outline: none; }}
QListWidget::item {{ padding: 5px 6px; border-radius: 5px; }}
QListWidget::item:hover {{ background: {PANEL2}; }}
QListWidget::item:selected {{ background: rgba(167,139,250,0.28); color: white; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator, QListWidget::indicator {{ width: 16px; height: 16px; border-radius: 5px;
    border: 1px solid #4A4563; background: {FIELD}; }}
QCheckBox::indicator:hover {{ border-color: {CYAN}; }}
QCheckBox::indicator:checked, QListWidget::indicator:checked {{ background: {PINK}; border-color: {PINK};
    image: url("{tick}"); }}
QCheckBox:disabled, QLabel:disabled {{ color: {OFF}; }}
QCheckBox::indicator:disabled, QListWidget::indicator:disabled {{ background: {PANEL}; border-color: {LINE}; }}
QCheckBox::indicator:checked:disabled, QListWidget::indicator:checked:disabled {{ background: {OFF}; border-color: {OFF}; }}

/* buttons */
QPushButton {{ background: {PANEL2}; border: 1px solid {LINE}; border-radius: 8px; padding: 8px 14px; font-weight: 600; }}
QPushButton:hover {{ border-color: {PURPLE}; background: {FIELD}; }}
QPushButton:pressed {{ background: {PANEL}; }}
QPushButton:focus {{ border-color: {CYAN}; }}
QPushButton:disabled {{ color: {OFF}; background: {PANEL}; border-color: #221F33; }}
QPushButton:checked {{ border: 1px solid {PINK}; background: rgba(255,10,138,0.20); color: white; }}
QPushButton#pill {{ padding: 6px 12px; }}
QPushButton#primary, QPushButton#go {{ background: {GRADIENT}; border: 1px solid transparent; color: {BG}; font-weight: 800; }}
QPushButton#primary:hover, QPushButton#go:hover {{ border: 1px solid white; }}
QPushButton#primary:disabled, QPushButton#go:disabled {{ background: {FIELD}; color: {OFF}; }}
QPushButton#danger, QPushButton#recording {{ background: rgba(255,69,69,0.18); border: 1px solid {RED}; color: white; font-weight: 800; }}
QPushButton#danger:hover, QPushButton#recording:hover {{ background: rgba(255,69,69,0.32); }}
QPushButton[look="large"] {{ font-size: 13pt; padding: 13px 16px; border-radius: 10px; }}
QPushButton[look="quick"] {{ font-size: 10pt; font-weight: 700; padding: 14px 12px; border-radius: 10px; }}

/* sliders, bars, scrolling */
QSlider::groove:horizontal {{ height: 4px; background: {LINE}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {GRADIENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: white; width: 14px; margin: -5px 0; border-radius: 7px; }}
QSlider::sub-page:horizontal:disabled {{ background: {OFF}; }}
QSlider::handle:horizontal:disabled {{ background: {OFF}; }}
QProgressBar {{ background: {LINE}; border: none; border-radius: 2px; }}
QProgressBar::chunk {{ border-radius: 2px; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 9px; }}
QScrollBar:horizontal {{ background: transparent; height: 9px; }}
QScrollBar::handle {{ background: #3A3552; border-radius: 4px; min-height: 30px; min-width: 30px; }}
QScrollBar::handle:hover {{ background: #4A4563; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
"""


# Windows' own icon font (Windows 11, else the Windows 10 one): one consistent set, nothing to ship.
GLYPHS = {"dashboard": 0xF246, "capture": 0xE714, "audio": 0xE767, "streaming": 0xEC05, "overlay": 0xE81E,
          "scenes": 0xE8B9, "performance": 0xE9D9, "settings": 0xE713, "screen": 0xE7F4, "record": 0xE7C8,
          "stop": 0xE71A, "camera": 0xE722, "folder": 0xE8B7, "edit": 0xE70F, "youtube": 0xE774, "refresh": 0xE72C,
          "game": 0xE7FC, "live": 0xEC05}


def _font(px):
    have = QFontDatabase.families()
    f = QFont("Segoe Fluent Icons" if "Segoe Fluent Icons" in have else "Segoe MDL2 Assets")
    f.setPixelSize(px)
    return f


def pixmap(name, px=18, color=TEXT, dpr=2.0, gap=0):
    """`gap`: empty space on the right, to keep a button's text away from its icon."""
    pm = QPixmap(round((px + gap) * dpr), round(px * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.TextAntialiasing)
    p.setFont(_font(px))
    p.setPen(QColor(color))
    p.drawText(QRectF(0, 0, px, px), Qt.AlignCenter, chr(GLYPHS[name]))
    p.end()
    return pm


def icon(name, color=DIM, on=None, px=18, gap=0):
    """`on`: colour while the button is checked."""
    ic = QIcon()
    ic.addPixmap(pixmap(name, px, color, gap=gap), QIcon.Normal, QIcon.Off)
    ic.addPixmap(pixmap(name, px, on or color, gap=gap), QIcon.Normal, QIcon.On)
    ic.addPixmap(pixmap(name, px, OFF, gap=gap), QIcon.Disabled)
    return ic
