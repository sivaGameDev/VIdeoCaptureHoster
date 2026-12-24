# SPDX-License-Identifier: GPL-3.0-only
"""Everything YouTube shows about the stream, in one place: title, visibility, description, tags, thumbnail, audience,
languages, ads (only for channels that can show them), streams scheduled for later, and links while live.

Everything here needs the YouTube sign-in. What is typed is kept in the app's settings at once and used by the next
Go Live; while a stream made by this app is live, "Apply to live stream" sends it to YouTube. With Dual output both
streams get the same details; the portrait one has "| Portrait" after the title.

The new design shows YouTubePanel as a page, the classic one in a window (Dashboard).
"""
import json
import os
import webbrowser
from datetime import date, timedelta, timezone

from PySide6.QtCore import QDateTime, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateTimeEdit, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from youtube_api import (CATEGORIES, DESC_MAX, PORTRAIT_END, TAGS_MAX, THUMB_MAX, clean, tags_from, title_room,
                         title_with)

LATENCIES = (("normal", "Normal delay · best picture"), ("low", "Low delay"), ("ultraLow", "Ultra-low delay · lowest quality"))
ADS_CHOICES = (("", "As set in YouTube Studio"), ("off", "Off"), ("manual", "On · only when I press Ad break now"),
               ("low", "On · YouTube places a few"), ("medium", "On · YouTube places a normal number"),
               ("high", "On · YouTube places many"), ("6", "On · every 6 minutes"), ("12", "On · every 12 minutes"),
               ("18", "On · every 18 minutes"), ("30", "On · every 30 minutes"), ("60", "On · every 60 minutes"))
LENGTHS = ((0, "No end time"), *((h, f"{h} hour{'s' if h > 1 else ''}") for h in (1, 2, 3, 4, 6, 8, 12)))
LANGUAGES = (("en", "English"), ("en-GB", "English (UK)"), ("en-US", "English (US)"), ("ar", "Arabic"), ("bn", "Bengali"),
             ("zh-CN", "Chinese (simplified)"), ("zh-TW", "Chinese (traditional)"), ("cs", "Czech"), ("da", "Danish"),
             ("nl", "Dutch"), ("fi", "Finnish"), ("fr", "French"), ("de", "German"), ("el", "Greek"), ("gu", "Gujarati"),
             ("he", "Hebrew"), ("hi", "Hindi"), ("hu", "Hungarian"), ("id", "Indonesian"), ("it", "Italian"),
             ("ja", "Japanese"), ("kn", "Kannada"), ("ko", "Korean"), ("ms", "Malay"), ("ml", "Malayalam"), ("mr", "Marathi"),
             ("no", "Norwegian"), ("fa", "Persian"), ("pl", "Polish"), ("pt", "Portuguese"), ("pt-BR", "Portuguese (Brazil)"),
             ("pa", "Punjabi"), ("ro", "Romanian"), ("ru", "Russian"), ("es", "Spanish"), ("es-419", "Spanish (Latin America)"),
             ("sv", "Swedish"), ("ta", "Tamil"), ("te", "Telugu"), ("th", "Thai"), ("tr", "Turkish"), ("uk", "Ukrainian"),
             ("ur", "Urdu"), ("vi", "Vietnamese"))
EXTRA_STYLE = """
QDialog { background: #14121C; }
QScrollArea, QScrollArea > QWidget > QWidget { border: none; background: transparent; }
QPlainTextEdit, QListWidget, QDateTimeEdit { background: rgba(0,0,0,0.35); border: 1px solid rgba(255,255,255,0.16);
    border-radius: 8px; padding: 5px 8px; color: #EDEDF2; selection-background-color: #ED1C24; }
QListWidget::item { padding: 5px 2px; }
QListWidget::item:selected { background: rgba(237,28,36,0.45); border-radius: 4px; }
"""


def details_from(settings):
    """The saved stream details as youtube_api.create_broadcast expects them (+ 'description')."""
    def text(name, default=""):
        return str(settings.value(name, default) or default)

    def on(name, default):
        return str(settings.value(name, default)).lower() == "true"
    thumb = text("live_thumb")
    try:
        texts = {str(k): [str(v[0]), str(v[1])] for k, v in json.loads(text("live_texts", "{}")).items()}
    except (ValueError, AttributeError, IndexError, TypeError, KeyError):
        texts = {}
    return {"description": text("live_desc"), "category": text("live_category", "20"), "kids": on("live_kids", "false"),
            "latency": text("live_latency", "normal"), "dvr": on("live_dvr", "true"), "record": on("live_record", "true"),
            "thumbnail": thumb if os.path.isfile(thumb) else "", "tags": tags_from(text("live_tags"))[0],
            "playlist": text("live_playlist"), "title_lang": text("live_title_lang"), "audio_lang": text("live_audio_lang"),
            "license": text("live_license", "youtube"), "embed": on("live_embed", "true"), "likes": on("live_likes", "true"),
            "altered": on("live_altered", "false"), "paid": on("live_paid", "false"), "brand": text("live_brand"),
            "date": date.today().isoformat() if on("live_date", "false") else "", "ads": text("live_ads"), "texts": texts}


def for_portrait(title, details):
    """(title, details) of the portrait stream: the same, with the ending after the title in every language."""
    texts = {k: [title_with(v[0], PORTRAIT_END), v[1]] for k, v in details.get("texts", {}).items() if v[0].strip()}
    return title_with(title, PORTRAIT_END), {**details, "texts": texts}


def pairs(settings):
    """{scheduled broadcast: the portrait one scheduled with it}"""
    try:
        got = json.loads(str(settings.value("live_pairs", "{}") or "{}"))
        return got if isinstance(got, dict) else {}
    except ValueError:
        return {}


class LiveRow(QWidget):
    """One stream that is live now, with its links."""

    def __init__(self, panel, name, get):
        super().__init__()
        self.name, self.get = name, get
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 6)
        v.setSpacing(5)
        self.lab = QLabel("", objectName="muted")
        self.lab.setWordWrap(True)
        v.addWidget(self.lab)
        h = QHBoxLayout()
        h.setSpacing(6)
        for text, url in (("Watch page", "https://www.youtube.com/watch?v={id}"),
                          ("Chat", "https://www.youtube.com/live_chat?is_popout=1&v={id}"),
                          ("Control room", "https://studio.youtube.com/video/{id}/livestreaming")):
            b = QPushButton(text, objectName="pill")
            b.clicked.connect(lambda _c=False, u=url: self.get() and webbrowser.open(u.format(id=self.get()["id"])))
            h.addWidget(b)
        b = QPushButton("Copy link", objectName="pill")
        b.clicked.connect(lambda: self.get() and (QGuiApplication.clipboard().setText(self.get()["watch"]),
                                                  panel.note(f"{name} link copied.")))
        h.addWidget(b)
        v.addLayout(h)

    def sync(self, extra):
        b = self.get()
        self.setVisible(b is not None)
        if b:
            self.lab.setText(f"{self.name}: {b.get('title') or 'stream'} · {b['privacy'].upper()}{extra}")


class YouTubePanel(QWidget):
    def __init__(self, ctl):
        super().__init__()
        from amd_ccs import GlassPanel       # here, not above: that module loads this one
        from ui_widgets import CardGrid, row
        self.ctl, self.s = ctl, ctl.s
        self._built = False                  # until everything is there, no control may report a change
        d = details_from(self.s)
        self._playlists_for = None
        self._timer = QTimer(self, singleShot=True, interval=400, timeout=self.save)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        grid = CardGrid(2, 430)
        root.addWidget(grid)
        sides = QWidget(), QWidget()
        for w in sides:
            v = QVBoxLayout(w)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(12)
            grid.add(w)
        left, right = (w.layout() for w in sides)

        def card(side, title):
            c = GlassPanel(title)
            side.addWidget(c)
            return c

        def small(text=""):
            lab = QLabel(text, objectName="small")
            lab.setWordWrap(True)
            return lab

        def box(items, now, tip):
            c = QComboBox()
            for key, text in items:
                c.addItem(text, key)
            c.setCurrentIndex(max(0, c.findData(now)))
            c.setToolTip(tip)
            c.currentIndexChanged.connect(self._changed)
            self.boxes.append(c)
            return c

        def tick(text, now, tip):
            c = QCheckBox(text)
            c.setChecked(now)
            c.setToolTip(tip)
            c.toggled.connect(self._changed)
            return c
        self.boxes = [ctl.cmb_vis]

        # ---- what viewers read first
        c = card(left, "Title and description")
        self.edt_title = ctl.edt_title
        c.body.addWidget(row("Title", self.edt_title))
        self.lbl_title = small()
        c.body.addWidget(self.lbl_title)
        c.body.addWidget(row("Visibility", ctl.cmb_vis))
        self.txt_desc = QPlainTextEdit(d["description"])
        self.txt_desc.setPlaceholderText("Shown under the stream. The first lines matter most.")
        self.txt_desc.setFixedHeight(150)
        self.txt_desc.setTabChangesFocus(True)
        self.txt_desc.textChanged.connect(self._changed)
        c.body.addWidget(row("Description", self.txt_desc))
        self.lbl_desc = small()
        c.body.addWidget(self.lbl_desc)
        self.edt_tags = QLineEdit(str(self.s.value("live_tags", "") or ""))
        self.edt_tags.setPlaceholderText("gta 6, gameplay, live")
        self.edt_tags.setToolTip("Words people may search for, separated by commas. Viewers do not see them.")
        self.edt_tags.textChanged.connect(self._changed)
        c.body.addWidget(row("Tags", self.edt_tags))
        self.lbl_tags = small()
        c.body.addWidget(self.lbl_tags)
        self.lbl_thumb = QLabel()
        self.lbl_thumb.setFixedSize(160, 90)
        self.lbl_thumb.setAlignment(Qt.AlignCenter)
        self.lbl_thumb.setStyleSheet("background: rgba(0,0,0,0.35); border: 1px solid rgba(255,255,255,0.16); border-radius: 6px;")
        self._thumb = d["thumbnail"]
        b_thumb = QPushButton("Choose…", objectName="pill")
        b_thumb.clicked.connect(self._choose_thumb)
        b_clear = QPushButton("Remove", objectName="pill")
        b_clear.clicked.connect(lambda: self._set_thumb(""))
        th = QWidget()
        h = QHBoxLayout(th)
        h.setContentsMargins(0, 0, 0, 0)
        for w in (self.lbl_thumb, b_thumb, b_clear):
            h.addWidget(w)
        h.addStretch(1)
        c.body.addWidget(row("Thumbnail", th))

        c = card(left, "Details")
        self.cmb_kids = box(((False, "No, not made for kids"), (True, "Yes, made for kids")), d["kids"],
                            "YouTube requires this answer. 'Made for kids' turns off chat and comments.")
        c.body.addWidget(row("Audience", self.cmb_kids))
        self.cmb_cat = box(CATEGORIES, d["category"], "The kind of video, as YouTube sorts it.")
        c.body.addWidget(row("Category", self.cmb_cat))
        self.cmb_list = box((("", "None"),), "", "The stream is added to this playlist of your channel when it is created.")
        if d["playlist"]:                    # its name comes when the playlists are read
            self.cmb_list.addItem("(saved playlist)", d["playlist"])
            self.cmb_list.setCurrentIndex(1)
        c.body.addWidget(row("Playlist", self.cmb_list))
        langs = (("", "Not set"), *LANGUAGES)
        self.cmb_tlang = box(langs, d["title_lang"], "The language of the title and description.")
        c.body.addWidget(row("Title language", self.cmb_tlang))
        self.cmb_alang = box(langs, d["audio_lang"], "The language you speak on the stream.")
        c.body.addWidget(row("Spoken language", self.cmb_alang))
        self.cmb_lic = box((("youtube", "Standard YouTube licence"), ("creativeCommon", "Creative Commons · others may reuse it")),
                           d["license"], "Who may use the video again.")
        c.body.addWidget(row("Licence", self.cmb_lic))
        self.chk_paid = tick("Has paid promotion", d["paid"], "Tick it if a company paid you or gave you something for this "
                                                              "stream. YouTube then tells the viewers.")
        c.body.addWidget(self.chk_paid)
        self.edt_brand = QLineEdit(d["brand"])
        self.edt_brand.setPlaceholderText("@channel of the company (optional)")
        self.edt_brand.textChanged.connect(self._changed)
        self.row_brand = row("Paid by", self.edt_brand)
        c.body.addWidget(self.row_brand)
        self.chk_alt = tick("Has realistic altered or AI-made content", d["altered"], "YouTube asks for this when something that "
                            "looks real was made or changed with AI or editing. A game picture on its own does not need it.")
        c.body.addWidget(self.chk_alt)
        self.chk_embed = tick("Other websites may show the video", d["embed"], "Embedding: off means it plays only on YouTube.")
        c.body.addWidget(self.chk_embed)
        self.chk_likes = tick("Show how many viewers like the video", d["likes"], "Off hides the number of likes.")
        c.body.addWidget(self.chk_likes)
        self.chk_date = tick("Add the day of the stream as its recording date", bool(d["date"]), "Shown by YouTube with the video.")
        c.body.addWidget(self.chk_date)

        c = card(left, "Title and description in other languages")
        self._texts = d["texts"]
        self.lbl_texts = small()
        c.body.addWidget(self.lbl_texts)
        self.cmb_text = QComboBox()
        for key, text in LANGUAGES:
            self.cmb_text.addItem(text, key)
        self.cmb_text.setCurrentIndex(max(0, self.cmb_text.findData(next(iter(self._texts), "es"))))
        self.boxes.append(self.cmb_text)
        self.edt_ttitle = QLineEdit()
        self.edt_ttitle.setPlaceholderText("Title in this language (empty: no translation)")
        self.txt_tdesc = QPlainTextEdit()
        self.txt_tdesc.setPlaceholderText("Description in this language")
        self.txt_tdesc.setFixedHeight(80)
        self.txt_tdesc.setTabChangesFocus(True)
        self.text_rows = row("Language", self.cmb_text), row("Title", self.edt_ttitle), row("Description", self.txt_tdesc)
        for w in self.text_rows:
            c.body.addWidget(w)
        self.cmb_text.currentIndexChanged.connect(self._show_text)
        self.edt_ttitle.textEdited.connect(self._text_edited)
        self.txt_tdesc.textChanged.connect(self._text_edited)
        left.addStretch(1)

        # ---- live now
        c = card(right, "Live now")
        self.lbl_live = QLabel("", objectName="muted")
        self.lbl_live.setWordWrap(True)
        c.body.addWidget(self.lbl_live)
        self.rows = (LiveRow(self, "Normal", lambda: ctl.broadcast), LiveRow(self, "Portrait", lambda: ctl.broadcast2))
        for w in self.rows:
            c.body.addWidget(w)
        self.btn_apply = QPushButton("Apply to live stream", objectName="primary")
        self.btn_apply.setToolTip("Send the details on this page to what is live now. Delay and keeping the video cannot "
                                  "change once a stream exists.")
        self.btn_apply.clicked.connect(self._apply_live)
        c.body.addWidget(self.btn_apply)
        self.lbl_note = small()
        c.body.addWidget(self.lbl_note)

        c = card(right, "Watching")
        self.cmb_lat = box(LATENCIES, d["latency"], "How far behind viewers are. Normal gives YouTube the most time to "
                                                    "process the picture.")
        c.body.addWidget(row("Delay", self.cmb_lat))
        self.chk_dvr = tick("Viewers can rewind during the stream", d["dvr"], "YouTube calls this DVR.")
        c.body.addWidget(self.chk_dvr)
        self.chk_rec = tick("Keep the video on the channel after the stream", d["record"], "YouTube lets only some channels turn "
                            "this off; if yours cannot, YouTube says so at Go Live.")
        c.body.addWidget(self.chk_rec)

        self.card_ads = c = card(right, "Ads")
        self.cmb_ads = box(ADS_CHOICES, d["ads"], "Ads during the stream. Used by the next Go Live, or press Apply to live stream.")
        c.body.addWidget(row("Ads", self.cmb_ads))
        h = QHBoxLayout()
        self.btn_ad = QPushButton("Ad break now", objectName="pill")
        self.btn_ad.setToolTip("Viewers get ads now, on both streams with Dual output.")
        self.btn_ad.clicked.connect(lambda: self._ads(ctl.yt.ad_break, "Ad break sent."))
        self.btn_noad = QPushButton("No ads for 10 minutes", objectName="pill")
        self.btn_noad.setToolTip("Holds back the automatic ads for a while. For the exciting parts.")
        self.btn_noad.clicked.connect(lambda: self._ads(ctl.yt.pause_ads, "No automatic ads for the next 10 minutes."))
        h.addWidget(self.btn_ad)
        h.addWidget(self.btn_noad)
        c.body.addLayout(h)

        # ---- scheduled
        c = card(right, "Scheduled streams")
        self.lst = QListWidget()
        self.lst.setFixedHeight(130)
        self.lst.itemSelectionChanged.connect(self._refresh)
        c.body.addWidget(self.lst)
        h = QHBoxLayout()
        self.btn_reload = QPushButton("Refresh", objectName="pill")
        self.btn_reload.clicked.connect(self.reload)
        self.btn_use = QPushButton("Use for next Go Live", objectName="pill")
        self.btn_use.setToolTip("The next Go Live sends to the selected scheduled stream instead of creating a new one.")
        self.btn_use.clicked.connect(self._use)
        self.btn_del = QPushButton("Delete", objectName="pill")
        self.btn_del.clicked.connect(self._delete)
        for b in (self.btn_reload, self.btn_use, self.btn_del):
            h.addWidget(b)
        c.body.addLayout(h)
        self.dt = QDateTimeEdit(QDateTime.currentDateTime().addSecs(3600))
        self.dt.setDisplayFormat("ddd d MMM yyyy  HH:mm")
        self.dt.setCalendarPopup(True)
        c.body.addWidget(row("Starts", self.dt))
        self.cmb_len = box(LENGTHS, 0, "Only what YouTube shows as planned; the stream still ends when you end it.")
        c.body.addWidget(row("Planned length", self.cmb_len))
        self.btn_sched = QPushButton("Schedule with these details")
        self.btn_sched.setToolTip("Create an upcoming stream on your channel at this time, with everything on this page.")
        self.btn_sched.clicked.connect(self._schedule)
        c.body.addWidget(self.btn_sched)
        right.addStretch(1)

        self.edt_title.textChanged.connect(self._counts)
        self._built = True
        self._set_thumb(self._thumb, quiet=True)
        self._show_text()
        self._counts()
        self._refresh()

    # ------------------------------------------------ helpers
    def note(self, text):
        self.lbl_note.setText(text)

    def showEvent(self, e):
        super().showEvent(e)
        self._refresh()
        if self.ctl.yt.signed_in:
            self.reload()
            self._load_playlists()

    def hideEvent(self, e):
        self.save()
        super().hideEvent(e)

    def _changed(self, *_):
        if not self._built:
            return
        self._timer.start()
        self._counts()

    def _counts(self, *_):
        """How much of YouTube's limits is used, and what the portrait stream will be called."""
        room, title = title_room(self.ctl.dual), self.edt_title.text()
        text = f"{len(title)} of {room} characters"
        if self.ctl.dual:
            text += f" (room is kept for the portrait stream)\nPortrait title: {title_with(title or 'Live stream', PORTRAIT_END)}"
        self.lbl_title.setText(text)
        n = len(self.txt_desc.toPlainText())
        self.lbl_desc.setText(f"{n:,} of {DESC_MAX:,} characters" + (" · ⚠ too long, the end will be cut off" if n > DESC_MAX else ""))
        tags, used = tags_from(self.edt_tags.text())
        typed = len({t.strip().lstrip("#").strip().lower() for t in self.edt_tags.text().split(",") if len(t.strip().lstrip("#").strip()) > 1})
        self.lbl_tags.setText(f"{len(tags)} tag{'' if len(tags) == 1 else 's'} · {used} of {TAGS_MAX} characters"
                              + (" · ⚠ too many, the last ones are left out" if typed > len(tags) else ""))
        self.row_brand.setVisible(self.chk_paid.isChecked())
        lang = bool(self.cmb_tlang.currentData())
        for w in self.text_rows:
            w.setEnabled(lang)
        have = [self.cmb_text.itemText(self.cmb_text.findData(k)) for k, v in self._texts.items() if v[0].strip()]
        self.lbl_texts.setText("Viewers who use YouTube in another language see these instead. "
                               + (f"Filled in: {', '.join(have) or 'none yet'}." if lang else "Choose the Title language above first."))

    def _refresh(self):
        ctl = self.ctl
        signed, live = ctl.yt.signed_in, ctl.broadcast is not None and ctl.engine.active
        picked = self.lst.currentItem() is not None
        self.btn_apply.setVisible(live)
        for w in (self.cmb_lat, self.chk_rec):
            w.setEnabled(not live)
        for w in (self.btn_sched, self.btn_reload, self.dt):
            w.setEnabled(signed)
        self.btn_use.setEnabled(signed and picked and not ctl.engine.active)
        self.btn_del.setEnabled(signed and picked)
        self.card_ads.setVisible(ctl.ads_ok is True)
        self.btn_ad.setEnabled(live)
        self.btn_noad.setEnabled(live)
        yt = f"\n{ctl.yt_line}" if ctl.yt_line else ""
        for w, extra in zip(self.rows, (yt, ctl._watch2)):
            w.sync(extra)
            if not live:
                w.hide()
        self.lbl_live.setVisible(not live)
        p = ctl.planned
        self.lbl_live.setText("Sign in to YouTube on the Streaming page first." if not signed else
                              f"Not live. The next Go Live uses the scheduled stream \"{p['title']}\" ({p['privacy'].upper()}), "
                              "with the title and details it was scheduled with." if p else
                              "Not live. Go Live creates a new stream with the details on this page. They are saved as you type.")
        self._counts()

    # ------------------------------------------------ keeping it
    def save(self):
        """Everything on the page into the settings."""
        self._timer.stop()
        desc = clean(self.txt_desc.toPlainText())[:DESC_MAX].strip()

        def yes(c):
            return "true" if c.isChecked() else "false"
        for name, val in (("live_desc", desc), ("live_tags", self.edt_tags.text().strip()),
                          ("live_category", self.cmb_cat.currentData()), ("live_kids", "true" if self.cmb_kids.currentData() else "false"),
                          ("live_latency", self.cmb_lat.currentData()), ("live_dvr", yes(self.chk_dvr)),
                          ("live_record", yes(self.chk_rec)), ("live_thumb", self._thumb),
                          ("live_playlist", self.cmb_list.currentData()), ("live_title_lang", self.cmb_tlang.currentData()),
                          ("live_audio_lang", self.cmb_alang.currentData()), ("live_license", self.cmb_lic.currentData()),
                          ("live_embed", yes(self.chk_embed)), ("live_likes", yes(self.chk_likes)), ("live_altered", yes(self.chk_alt)),
                          ("live_paid", yes(self.chk_paid)), ("live_brand", self.edt_brand.text().strip()),
                          ("live_date", yes(self.chk_date)), ("live_ads", self.cmb_ads.currentData()),
                          ("live_texts", json.dumps({k: v for k, v in self._texts.items() if v[0].strip() or v[1].strip()}))):
            self.s.setValue(name, val)
        return self.edt_title.text().strip() or "Live stream", self.ctl.details()

    def _show_text(self, *_):
        t = self._texts.get(self.cmb_text.currentData(), ["", ""])
        self.edt_ttitle.setMaxLength(title_room(self.ctl.dual))
        self.txt_tdesc.blockSignals(True)
        self.edt_ttitle.setText(t[0])
        self.txt_tdesc.setPlainText(t[1])
        self.txt_tdesc.blockSignals(False)

    def _text_edited(self, *_):
        self._texts[self.cmb_text.currentData()] = [self.edt_ttitle.text(), self.txt_tdesc.toPlainText()]
        self._changed()

    # ------------------------------------------------ thumbnail
    def _choose_thumb(self):
        path, _ = QFileDialog.getOpenFileName(self, "Thumbnail (1280x720 works best)", os.path.dirname(self._thumb),
                                              "Images (*.png *.jpg *.jpeg)")
        if path:
            self._set_thumb(path)

    def _set_thumb(self, path, quiet=False):
        if path:
            pm = QPixmap(path)
            if pm.isNull():
                self.note("That image could not be opened.")
                return
            if os.path.getsize(path) > THUMB_MAX:
                self.note("That image is larger than 2 MB, YouTube's limit for thumbnails.")
                return
            self.lbl_thumb.setPixmap(pm.scaled(158, 88, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText("none")
        self._thumb = path
        if not quiet:
            self.save()

    # ------------------------------------------------ playlists
    def _load_playlists(self):
        token = self.ctl.yt.refresh_token
        if self._playlists_for == token:
            return
        self._playlists_for = token

        def done(res):
            ok, val = res
            if not ok:
                self._playlists_for = None   # try again the next time the page is opened
                return
            now = self.cmb_list.currentData()
            self.cmb_list.blockSignals(True)
            self.cmb_list.clear()
            for key, text in (("", "None"), *val):
                self.cmb_list.addItem(text, key)
            self.cmb_list.setCurrentIndex(max(0, self.cmb_list.findData(now)))
            self.cmb_list.blockSignals(False)
            self.save()
        self.ctl._bg(self.ctl.yt.playlists, done)

    # ------------------------------------------------ while live
    def _apply_live(self):
        b, b2 = self.ctl.broadcast, self.ctl.broadcast2
        if b is None:
            return
        title, d = self.save()
        yt, privacy = self.ctl.yt, b["privacy"]
        todo = [(b, title, d)] + ([(b2, *for_portrait(title, d))] if b2 else [])

        def work():
            bad = []
            for b, name, d in todo:
                bad += yt.update_video(b["id"], name, d["description"], d, privacy)
                b["title"] = name
                extras = [("Rewind", lambda: yt.set_dvr(b["id"], d["dvr"]))]
                if d["thumbnail"]:
                    extras.append(("Thumbnail", lambda: yt.set_thumbnail(b["id"], d["thumbnail"])))
                if d["ads"]:
                    extras.append(("Ads", lambda: yt.set_ads(b["id"], d["ads"])))
                if d["playlist"] and d["playlist"] != b.get("playlist"):
                    extras.append(("Playlist", lambda: (yt.add_to_playlist(b["id"], d["playlist"]),
                                                        b.update(playlist=d["playlist"]))))
                for what, fn in extras:
                    try:
                        fn()
                    except Exception as e:   # noqa: BLE001 - the others must still be tried; it is shown below
                        bad.append(f"{what} not set: {e}")
            return bad

        def done(res):
            ok, bad = res
            self.btn_apply.setEnabled(True)
            self.note(f"Not updated: {bad}" if not ok else " ".join(dict.fromkeys(bad)) if bad else
                      "Both live streams were updated." if b2 else "The live stream was updated.")
            self._refresh()
        self.btn_apply.setEnabled(False)
        self.note("Sending to YouTube…")
        self.ctl._bg(work, done)

    def _ads(self, fn, said):
        ids = [b["id"] for b in (self.ctl.broadcast, self.ctl.broadcast2) if b]
        self.ctl._bg(lambda: [fn(i) for i in ids], lambda r: self.note(said if r[0] else f"YouTube refused: {r[1]}"))

    # ------------------------------------------------ scheduled streams
    def reload(self):
        if not self.ctl.yt.signed_in:
            return

        def done(res):
            ok, val = res
            if not ok:
                self.note(f"Could not read the scheduled streams: {val}")
                return
            keep = self.lst.currentItem().data(Qt.UserRole)["id"] if self.lst.currentItem() else None
            ids = {b["id"] for b in val}
            two = {a: b for a, b in pairs(self.s).items() if a in ids and b in ids}
            self.lst.clear()
            for b in val:
                if b["id"] in two.values():  # shown together with its landscape stream
                    continue
                when = b["start"].astimezone().strftime("%a %d %b %Y  %H:%M") if b["start"] else "no time"
                mark = "  ← next Go Live" if self.ctl.planned and self.ctl.planned["id"] == b["id"] else ""
                also = "  + portrait" if b["id"] in two else ""
                it = QListWidgetItem(f"{when}   ·   {b['privacy'].upper()}   ·   {b['title']}{also}{mark}")
                it.setData(Qt.UserRole, dict(b, portrait=two.get(b["id"], "")))
                self.lst.addItem(it)
                if b["id"] == keep:
                    self.lst.setCurrentItem(it)
            if self.ctl.planned and self.ctl.planned["id"] not in ids:
                self.ctl.set_planned(None)
            self._refresh()
        self.ctl._bg(self.ctl.yt.upcoming, done)

    def _schedule(self):
        title, d = self.save()
        when = self.dt.dateTime()
        if when <= QDateTime.currentDateTime().addSecs(60):
            self.note("Choose a time in the future.")
            return
        privacy, dual = self.ctl.cmb_vis.currentData(), self.ctl.dual
        if privacy == "public" and not self.ctl._confirm(
                "Schedule a public stream?",
                f"Visibility is PUBLIC: the upcoming stream{'s' if dual else ''} will show on your channel to everyone."):
            return
        start = when.toUTC().toPython().replace(tzinfo=timezone.utc)
        if self.cmb_len.currentData():
            d["end"] = start + timedelta(hours=self.cmb_len.currentData())
        if d["date"]:
            d["date"] = start.astimezone().date().isoformat()
        yt = self.ctl.yt

        def work():
            b = yt.create_broadcast(title, privacy, d["description"], d, start=start, bind=False)
            b2 = None
            if dual:
                t2, d2 = for_portrait(title, d)
                try:
                    b2 = yt.create_broadcast(t2, privacy, d2["description"], d2, start=start, bind=False)
                except Exception as e:       # noqa: BLE001 - the landscape one exists; the reason is shown
                    b["warnings"].append(f"The portrait stream was not scheduled: {e}")
            return b, b2

        def done(res):
            ok, val = res
            self.btn_sched.setEnabled(True)
            if not ok:
                self.note(f"Not scheduled: {val}")
                return
            b, b2 = val
            if b2:
                self.s.setValue("live_pairs", json.dumps({**pairs(self.s), b["id"]: b2["id"]}))
            warn = " ".join(dict.fromkeys(b["warnings"] + (b2["warnings"] if b2 else [])))
            self.note(f"Scheduled as {b['privacy'].upper()}{', with its portrait stream' if b2 else ''}." + (f" {warn}" if warn else ""))
            self.reload()
        self.btn_sched.setEnabled(False)
        self.note("Creating the scheduled stream…")
        self.ctl._bg(work, done)

    def _use(self):
        it = self.lst.currentItem()
        if it is None:
            return
        b = it.data(Qt.UserRole)
        same = self.ctl.planned and self.ctl.planned["id"] == b["id"]
        if b["portrait"] and not same:
            self.ctl.chk_dual.setChecked(True)
        self.ctl.set_planned(None if same else b)
        self.note("Go Live will create a new stream again." if same else
                  f"The next Go Live sends to: {b['title']} ({b['privacy'].upper()}).")
        self.reload()

    def _delete(self):
        it = self.lst.currentItem()
        if it is None:
            return
        b = it.data(Qt.UserRole)
        if not self.ctl._confirm("Delete the scheduled stream?",
                                 f"This deletes '{b['title']}'{' and its portrait stream' if b['portrait'] else ''} from your "
                                 "channel and cannot be undone."):
            return
        yt = self.ctl.yt

        def done(res):
            ok, val = res
            self.note("Deleted." if ok else f"Not deleted: {val}")
            if ok:
                self.s.setValue("live_pairs", json.dumps({k: v for k, v in pairs(self.s).items() if k != b["id"]}))
                if self.ctl.planned and self.ctl.planned["id"] == b["id"]:
                    self.ctl.set_planned(None)
            self.reload()
        self.ctl._bg(lambda: [yt.delete_broadcast(i) for i in (b["portrait"], b["id"]) if i], done)


class Dashboard(QDialog):
    """The same page in a window of its own, for the classic design."""

    def __init__(self, ctl, panel):
        super().__init__(ctl.win)
        self.setWindowTitle("YouTube · stream details")
        self.setStyleSheet(EXTRA_STYLE)
        self.resize(1000, 800)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setWidget(panel)
        v = QVBoxLayout(self)
        v.addWidget(area)
