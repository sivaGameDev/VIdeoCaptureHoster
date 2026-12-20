# SPDX-License-Identifier: GPL-3.0-only
"""Scenes for the live stream: what viewers see instead of the game feed.

A scene is a still picture drawn once at the capture size, optionally with a countdown and music, or a
video file that plays with its own sound. Every scene's own look is kept in the app's settings
(one JSON value, 'live_scenes') and edited in scene_editor.py.
"""
import hashlib
import json
import os

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter

SCENES = (("game", "GAME FEED"), ("starting", "STARTING SOON"), ("brb", "BE RIGHT BACK"),
          ("ending", "STREAM ENDING"), ("image", "CUSTOM IMAGE"), ("video", "VIDEO"))
TITLED = ("starting", "brb", "ending")       # scenes drawn by this app: title, colours, countdown
TITLES = {"starting": "STARTING SOON", "brb": "BE RIGHT BACK", "ending": "THANKS FOR WATCHING"}
DEFAULTS = {"line": "", "bg": "#0A0C11", "accent": "#ED1C24", "color": "#F4F5F7", "picture": "", "music": "",
            "volume": 60, "minutes": 0, "video": "", "loop": True,
            # the scene's logo. logo_at: LOGO_AT; logo: its own image, "" = the stream's; size in % of the height
            "logo_on": True, "logo_at": "game", "logo": "", "logo_size": 24, "logo_op": 100}
LOGO_AT = (("title", "Above the title"), ("mid", "Centre"), ("tl", "Top left"), ("tr", "Top right"),
           ("bl", "Bottom left"), ("br", "Bottom right"), ("game", "Same as on the game"))


def logo_places(kind):
    """Where this kind of scene can have its logo: the title's place only exists with a title."""
    return [(k, t) for k, t in LOGO_AT if k != ("mid" if kind in TITLED else "title")]


VIDEO_TYPES = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".ts", ".wmv", ".flv", ".gif")


def scene_name(kind):
    return dict(SCENES).get(kind, kind)


def load_scene(settings, kind):
    """One scene's settings, complete with defaults."""
    cfg = dict(DEFAULTS, title=TITLES.get(kind, ""), line=str(settings.value("live_scene_text", "") or ""))
    if kind in TITLED:
        cfg["logo_at"] = "title"
    if kind == "video":
        cfg["volume"] = 100
    if kind == "image":                      # chosen in an earlier version of the app
        cfg["picture"] = str(settings.value("live_scene_image", "") or "")
    try:
        saved = json.loads(str(settings.value("live_scenes", "") or "{}")).get(kind, {})
        cfg.update({k: v for k, v in saved.items() if k in cfg and isinstance(v, type(cfg[k]))})
    except (ValueError, AttributeError):
        pass
    return cfg


def save_scene(settings, kind, cfg):
    try:
        every = json.loads(str(settings.value("live_scenes", "") or "{}"))
    except ValueError:
        every = {}
    if not isinstance(every, dict):
        every = {}
    every[kind] = cfg
    settings.setValue("live_scenes", json.dumps(every))


def missing_file(kind, cfg):
    """What the scene cannot do without: 'picture', 'video' or None."""
    need = {"image": "picture", "video": "video"}.get(kind)
    return need if need and not os.path.isfile(cfg[need]) else None


def is_video(path):
    return os.path.splitext(path)[1].lower() in VIDEO_TYPES


def moving_file(kind, cfg):
    """The video this scene plays (the VIDEO scene's file, or a video as background), or ''."""
    path = cfg["video"] if kind == "video" else cfg["picture"]
    return path if os.path.isfile(path) and (kind == "video" or is_video(path)) else ""


def _read(path):
    return QImage(path) if path and os.path.isfile(path) else QImage()


def shows_game_logo(cfg):
    """The corner logo of the game stays on during this scene (the encoder draws it, not render_scene)."""
    return cfg["logo_on"] and cfg["logo_at"] == "game"


def own_logo(cfg, logo_path):
    """The image this scene draws itself, or ''."""
    path = cfg["logo"] or logo_path
    return path if cfg["logo_on"] and cfg["logo_at"] != "game" and path and os.path.isfile(path) else ""


def logo_rect(at, size, image, w, h):
    """(x, y, width, height) of a logo in a corner or the centre; the corners as stream_core.logo_filter."""
    lh = max(16, int(h * size / 100 / 2) * 2)
    lw = max(2, int(image.width() * lh / image.height() / 2 + 0.5) * 2)
    m = max(2, int(h * 0.03))
    if lw > w - 2 * m:                       # a very wide logo: as wide as fits
        lw, lh = w - 2 * m, max(2, int(lh * (w - 2 * m) / lw))
    if at == "mid":
        return (w - lw) // 2, (h - lh) // 2, lw, lh
    return m if at in ("tl", "bl") else w - lw - m, m if at in ("tl", "tr") else h - lh - m, lw, lh


def _draw_logo(p, w, h, cfg, logo_path, game_logo):
    """A logo in a corner or the centre. game_logo: for a preview, the game's logo settings (live, the encoder
    draws that one)."""
    if shows_game_logo(cfg):
        path, at, size, op = (game_logo[k] for k in ("path", "pos", "size", "opacity")) if game_logo else ("",) * 4
    else:
        path, at, size, op = own_logo(cfg, logo_path), cfg["logo_at"], cfg["logo_size"], cfg["logo_op"]
    img = _read(path) if at != "title" else QImage()
    if not img.isNull():
        p.setOpacity(max(0.05, min(1.0, op / 100)))
        p.drawImage(QRectF(*logo_rect(at, size, img, w, h)), img)
        p.setOpacity(1.0)


def countdown_place(w, h):
    """(four digit columns, (top, bottom) rows, digit height) of the countdown, in even pixels."""
    size = int(h * 0.13)
    cw = int(size * 0.66) // 2 * 2
    gap = int(size * 0.40) // 2 * 2
    x = (w - 4 * cw - gap) // 4 * 2
    top = int(h * 0.765) // 2 * 2
    cells = [(x, x + cw), (x + cw, x + 2 * cw), (x + 2 * cw + gap, x + 3 * cw + gap),
             (x + 3 * cw + gap, x + 4 * cw + gap)]
    return cells, (top, top + int(size * 1.2) // 2 * 2), size


def plate_columns(w, h):
    """(left, right) of the timer's plate, in even pixels."""
    cells, _rows, size = countdown_place(w, h)
    pad = int(size * 0.22) // 2 * 2
    return cells[0][0] - pad, cells[3][1] + pad


def _draw_timer(p, w, h, cfg, digits, plate):
    cells, (top, bottom), size = countdown_place(w, h)
    if plate:                                # over a video or picture: solid, so it is always readable
        x0, x1 = plate_columns(w, h)
        p.fillRect(x0, top, x1 - x0, bottom - top, QColor(cfg["bg"]))
        line = max(2, int(h * 0.005))
        p.fillRect(x0, bottom - line, x1 - x0, line, QColor(cfg["accent"]))
    f = QFont("Segoe UI")
    f.setWeight(QFont.Bold)
    f.setPixelSize(size)
    p.setFont(f)
    p.setPen(QColor(cfg["color"]))
    for d, (x0, x1) in zip(digits, cells):
        p.drawText(QRectF(x0, top, x1 - x0, bottom - top), Qt.AlignCenter, str(d))
    p.setPen(QColor(cfg["accent"]))
    p.drawText(QRectF(cells[1][1], top, cells[2][0] - cells[1][1], bottom - top), Qt.AlignCenter, ":")


def render_scene(kind, w, h, cfg, logo_path="", digits=None, only_text=False, video_frame=None,
                 game_logo=None):
    """The scene as a w x h picture, or None when its image cannot be read.
    digits: four numbers for the countdown, or None to leave it out. The timer is drawn last, on top.
    only_text: just logo, title and text on a see-through picture, to lay over a background video.
    video_frame: a picture from the scene's video, for the editor's preview.
    game_logo: the game's corner logo (path, pos, size, opacity), to show it in a preview where it stays on."""
    img = QImage(w, h, QImage.Format_RGBA8888)
    moving = bool(moving_file(kind, cfg))
    if kind == "video" or (kind == "image" and moving):
        img.fill(Qt.transparent if only_text else Qt.black)   # shown for the moment the video needs to start
        p = QPainter(img)
        p.setRenderHints(QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform)
        if video_frame is not None and not video_frame.isNull():
            fit = video_frame.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            p.drawImage((w - fit.width()) // 2, (h - fit.height()) // 2, fit)
        _draw_logo(p, w, h, cfg, logo_path, game_logo)
        if digits is not None:
            _draw_timer(p, w, h, cfg, digits, True)
        p.end()
        return img
    p = QPainter(img)
    p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform)
    try:
        picture = (video_frame or QImage()) if moving else _read(cfg["picture"])
        if kind == "image":
            if picture.isNull():
                return None
            p.fillRect(0, 0, w, h, Qt.black)
            fit = picture.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            p.drawImage((w - fit.width()) // 2, (h - fit.height()) // 2, fit)
            _draw_logo(p, w, h, cfg, logo_path, game_logo)
            if digits is not None:
                _draw_timer(p, w, h, cfg, digits, True)
            return img
        bg, accent, color = QColor(cfg["bg"]), QColor(cfg["accent"]), QColor(cfg["color"])
        if only_text:
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.fillRect(0, 0, w, h, Qt.transparent)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        elif picture.isNull():
            g = QLinearGradient(0, 0, w, h)
            g.setColorAt(0.0, bg)
            k = 0.08                         # a hint of the accent colour in the far corner
            g.setColorAt(1.0, QColor.fromRgbF(*(a * (1 - k) + b * k for a, b in zip(bg.getRgbF()[:3], accent.getRgbF()[:3]))))
            p.fillRect(0, 0, w, h, g)
        else:
            fit = picture.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            p.drawImage((w - fit.width()) // 2, (h - fit.height()) // 2, fit)
            if not moving:
                p.fillRect(0, 0, w, h, QColor(0, 0, 0, 120))  # keeps the text readable on any picture
        up = h * 0.10 if digits is not None or cfg.get("_room") else 0            # room for the countdown below
        y = h * 0.40 - up
        _draw_logo(p, w, h, cfg, logo_path, game_logo)
        logo = _read(own_logo(cfg, logo_path)) if cfg["logo_at"] == "title" else QImage()
        if not logo.isNull():
            room = min(h * cfg["logo_size"] / 100, h * 0.40 - up)         # a big one grows upwards, off the title
            fit = logo.scaled(int(w * 0.5), int(room), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            p.setOpacity(max(0.05, min(1.0, cfg["logo_op"] / 100)))
            p.drawImage((w - fit.width()) // 2, int(min(h * 0.30 - up, h * 0.42 - up - fit.height() / 2) - fit.height() / 2), fit)
            p.setOpacity(1.0)
            y = h * 0.50 - up
        f = QFont("Segoe UI")
        f.setWeight(QFont.Black)
        f.setLetterSpacing(QFont.PercentageSpacing, 104)
        px = max(12, int(h * 0.105))
        f.setPixelSize(px)
        p.setFont(f)
        wide = p.fontMetrics().horizontalAdvance(cfg["title"])
        if wide > w * 0.92:                  # a long title gets smaller letters, not cut off
            f.setPixelSize(max(10, int(px * w * 0.92 / wide)))
            p.setFont(f)

        def write(rect, flags, text, ink):
            if moving:                       # a dark edge keeps it readable whatever the video shows
                p.setPen(QColor(0, 0, 0, 90))
                r = max(1, round(h * 0.0025))
                for dx, dy in ((-r, 0), (r, 0), (0, -r), (0, r), (-r, r), (r, r), (r, -r), (-r, -r), (0, 2 * r)):
                    p.drawText(rect.translated(dx, dy), flags, text)
            p.setPen(ink)
            p.drawText(rect, flags, text)
        write(QRectF(0, y, w, h * 0.15), Qt.AlignCenter, cfg["title"], color)
        p.fillRect(QRectF(w * 0.44, y + h * 0.165, w * 0.12, max(2, h * 0.006)), accent)
        if cfg["line"]:
            f2 = QFont("Segoe UI")
            f2.setPixelSize(max(10, int(h * 0.042)))
            p.setFont(f2)
            soft = QColor(color)
            soft.setAlphaF(1.0 if moving else 0.72)
            write(QRectF(w * 0.08, y + h * 0.20, w * 0.84, h * 0.13),
                  Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, cfg["line"], soft)
        if digits is not None:
            _draw_timer(p, w, h, cfg, digits, moving)
        return img
    finally:
        p.end()


def text_layer(kind, w, h, cfg, logo_path, room, folder):
    """Logo, title and text for laying over a video: (PNG file, x, y), cut to what is drawn.
    room: leave space for the countdown."""
    img = render_scene(kind, w, h, cfg, logo_path, None, True) if not room else \
        render_scene(kind, w, h, dict(cfg, _room=True), logo_path, None, True)
    x, y, cw, ch = 0, int(h * 0.04) // 2 * 2, w, int(h * 0.80) // 2 * 2
    path = own_logo(cfg, logo_path) if cfg["logo_at"] != "title" else ""
    if path and kind in TITLED:              # in a corner: that can be outside the title's part
        y, ch = 0, h
    elif path:                               # only the logo
        lx, ly, lw, lh = logo_rect(cfg["logo_at"], cfg["logo_size"], _read(path), w, h)
        x, y = lx // 2 * 2, ly // 2 * 2
        cw, ch = min(w - x, (lx + lw - x + 1) // 2 * 2), min(h - y, (ly + lh - y + 1) // 2 * 2)
    img = img.copy(x, y, cw, ch)
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, hashlib.sha1(data.data()).hexdigest()[:16] + ".png")
    if not os.path.isfile(path):
        with open(path, "wb") as f:
            f.write(data.data())
    return path, x, y
