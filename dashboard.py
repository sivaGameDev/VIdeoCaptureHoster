# SPDX-License-Identifier: GPL-3.0-only
"""Stream dashboard: what YouTube shows about the stream (description, category, audience, thumbnail,
delay), streams scheduled for later, and shortcuts while live (chat, watch page, YouTube Studio).

Everything here needs the YouTube sign-in. Details are kept in the app's settings and used by the next
Go Live; while a stream made by this app is live, "Apply to live stream" sends them to YouTube.
"""
import os
import webbrowser
from datetime import timezone

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateTimeEdit, QDialog, QFileDialog, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QPushButton, QVBoxLayout)

from youtube_api import CATEGORIES, THUMB_MAX

LATENCIES = (("normal", "Normal delay · best picture"), ("low", "Low delay"), ("ultraLow", "Ultra-low delay · lowest quality"))
EXTRA_STYLE = """
QDialog { background: #14121C; }
QPlainTextEdit, QListWidget, QDateTimeEdit { background: rgba(0,0,0,0.35); border: 1px solid rgba(255,255,255,0.16);
    border-radius: 8px; padding: 5px 8px; color: #EDEDF2; selection-background-color: #ED1C24; }
QListWidget::item { padding: 5px 2px; }
QListWidget::item:selected { background: rgba(237,28,36,0.45); border-radius: 4px; }
"""


def details_from(settings):
    """The saved stream details as youtube_api.create_broadcast expects them (+ 'description')."""
    thumb = str(settings.value("live_thumb", "") or "")
    return {"description": str(settings.value("live_desc", "") or ""),
            "category": str(settings.value("live_category", "20") or "20"),
            "kids": str(settings.value("live_kids", "false")).lower() == "true",
            "latency": str(settings.value("live_latency", "normal") or "normal"),
            "dvr": str(settings.value("live_dvr", "true")).lower() != "false",
            "thumbnail": thumb if os.path.isfile(thumb) else ""}


class Dashboard(QDialog):
    def __init__(self, ctl):
        super().__init__(ctl.win)
        self.ctl = ctl
        self.s = ctl.s
        self.setWindowTitle("Stream dashboard · YouTube")
        self.setStyleSheet(EXTRA_STYLE)
        self.resize(560, 760)
        root = QVBoxLayout(self)
        root.setSpacing(8)

        def head(text):
            lab = QLabel(text, objectName="panelTitle")
            root.addWidget(lab)

        # ---- details
        head("STREAM DETAILS")
        g = QGridLayout()
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        d = details_from(self.s)
        self.edt_title = QLineEdit(ctl.edt_title.text())
        self.edt_title.setMaxLength(100)
        self.txt_desc = QPlainTextEdit(d["description"])
        self.txt_desc.setPlaceholderText("Description shown under the stream")
        self.txt_desc.setFixedHeight(84)
        self.cmb_cat = QComboBox()
        for key, text in CATEGORIES:
            self.cmb_cat.addItem(text, key)
        self.cmb_cat.setCurrentIndex(max(0, self.cmb_cat.findData(d["category"])))
        self.cmb_kids = QComboBox()
        self.cmb_kids.addItem("No, not made for kids", False)
        self.cmb_kids.addItem("Yes, made for kids", True)
        self.cmb_kids.setCurrentIndex(1 if d["kids"] else 0)
        self.cmb_kids.setToolTip("YouTube requires this answer. 'Made for kids' turns off chat and comments.")
        self.cmb_lat = QComboBox()
        for key, text in LATENCIES:
            self.cmb_lat.addItem(text, key)
        self.cmb_lat.setCurrentIndex(max(0, self.cmb_lat.findData(d["latency"])))
        self.cmb_lat.setToolTip("How far behind viewers are. Normal gives YouTube the most time to process the picture.")
        self.chk_dvr = QCheckBox("Viewers can rewind during the stream (DVR)")
        self.chk_dvr.setChecked(d["dvr"])
        self.lbl_thumb = QLabel()
        self.lbl_thumb.setFixedSize(128, 72)
        self.lbl_thumb.setAlignment(Qt.AlignCenter)
        self.lbl_thumb.setStyleSheet("background: rgba(0,0,0,0.35); border: 1px solid rgba(255,255,255,0.16); border-radius: 6px;")
        self._thumb = d["thumbnail"]
        b_thumb = QPushButton("Choose…", objectName="pill")
        b_thumb.clicked.connect(self._choose_thumb)
        b_clear = QPushButton("Remove", objectName="pill")
        b_clear.clicked.connect(lambda: self._set_thumb(""))
        th = QHBoxLayout()
        th.addWidget(self.lbl_thumb)
        tv = QVBoxLayout()
        tv.addWidget(b_thumb)
        tv.addWidget(b_clear)
        tv.addStretch(1)
        th.addLayout(tv)
        th.addStretch(1)
        for r, (name, w) in enumerate((("Title", self.edt_title), ("Description", self.txt_desc),
                                       ("Category", self.cmb_cat), ("Audience", self.cmb_kids),
                                       ("Delay", self.cmb_lat))):
            g.addWidget(QLabel(name, objectName="muted"), r, 0, Qt.AlignTop)
            g.addWidget(w, r, 1)
        g.addWidget(self.chk_dvr, 5, 1)
        g.addWidget(QLabel("Thumbnail", objectName="muted"), 6, 0, Qt.AlignTop)
        g.addLayout(th, 6, 1)
        g.setColumnStretch(1, 1)
        root.addLayout(g)
        row = QHBoxLayout()
        self.btn_save = QPushButton("Save for next Go Live", objectName="primary")
        self.btn_save.clicked.connect(self.save)
        self.btn_apply = QPushButton("Apply to live stream")
        self.btn_apply.setToolTip("Send title, description, category, audience and thumbnail to the stream that is "
                                  "live now. Delay and rewind cannot change once a stream exists.")
        self.btn_apply.clicked.connect(self._apply_live)
        row.addWidget(self.btn_save)
        row.addWidget(self.btn_apply)
        root.addLayout(row)

        # ---- scheduled
        head("SCHEDULED STREAMS")
        self.lst = QListWidget()
        self.lst.setFixedHeight(120)
        self.lst.itemSelectionChanged.connect(self._refresh)
        root.addWidget(self.lst)
        row = QHBoxLayout()
        self.dt = QDateTimeEdit(QDateTime.currentDateTime().addSecs(3600))
        self.dt.setDisplayFormat("ddd d MMM yyyy  HH:mm")
        self.dt.setCalendarPopup(True)
        self.btn_sched = QPushButton("Schedule with these details")
        self.btn_sched.setToolTip("Create an upcoming stream on your channel at this time, with the details above "
                                  "and the visibility chosen in the Go live panel.")
        self.btn_sched.clicked.connect(self._schedule)
        row.addWidget(self.dt, 1)
        row.addWidget(self.btn_sched)
        root.addLayout(row)
        row = QHBoxLayout()
        self.btn_reload = QPushButton("Refresh")
        self.btn_reload.clicked.connect(self.reload)
        self.btn_use = QPushButton("Use for next Go Live")
        self.btn_use.setToolTip("The next Go Live sends to the selected scheduled stream instead of creating a new one.")
        self.btn_use.clicked.connect(self._use)
        self.btn_del = QPushButton("Delete")
        self.btn_del.clicked.connect(self._delete)
        for b in (self.btn_reload, self.btn_use, self.btn_del):
            row.addWidget(b)
        root.addLayout(row)

        # ---- live
        head("LIVE NOW")
        self.lbl_live = QLabel("", objectName="muted")
        self.lbl_live.setWordWrap(True)
        root.addWidget(self.lbl_live)
        row = QHBoxLayout()
        self.btn_watch = QPushButton("Watch page")
        self.btn_chat = QPushButton("Chat window")
        self.btn_room = QPushButton("Studio control room")
        self.btn_copy = QPushButton("Copy link")
        self.btn_watch.clicked.connect(lambda: self._open("https://www.youtube.com/watch?v={id}"))
        self.btn_chat.clicked.connect(lambda: self._open("https://www.youtube.com/live_chat?is_popout=1&v={id}"))
        self.btn_room.clicked.connect(lambda: self._open("https://studio.youtube.com/video/{id}/livestreaming"))
        self.btn_copy.clicked.connect(self._copy)
        for b in (self.btn_watch, self.btn_chat, self.btn_room, self.btn_copy):
            row.addWidget(b)
        root.addLayout(row)
        self.lbl_note = QLabel("", objectName="small")
        self.lbl_note.setWordWrap(True)
        root.addWidget(self.lbl_note)
        root.addStretch(1)
        self._set_thumb(self._thumb, quiet=True)
        self._refresh()

    # ------------------------------------------------ helpers
    def note(self, text):
        self.lbl_note.setText(text)

    def showEvent(self, e):
        super().showEvent(e)
        self.edt_title.setText(self.ctl.edt_title.text())
        self._refresh()
        if self.ctl.yt.signed_in:
            self.reload()

    def _refresh(self):
        signed = self.ctl.yt.signed_in
        b = self.ctl.broadcast
        live = b is not None and self.ctl.engine.active
        picked = self.lst.currentItem() is not None
        self.btn_apply.setEnabled(live)
        self.cmb_lat.setEnabled(not live)
        self.chk_dvr.setEnabled(not live)
        for w in (self.btn_sched, self.btn_reload, self.dt):
            w.setEnabled(signed)
        self.btn_use.setEnabled(signed and picked and not self.ctl.engine.active)
        self.btn_del.setEnabled(signed and picked)
        for w in (self.btn_watch, self.btn_chat, self.btn_room, self.btn_copy):
            w.setEnabled(live)
        planned = self.ctl.planned
        if live:
            self.lbl_live.setText(f"On air: {b.get('title') or 'stream'} · {b['privacy'].upper()}"
                                  + (f"\n{self.ctl.yt_line}" if self.ctl.yt_line else ""))
        elif not signed:
            self.lbl_live.setText("Sign in to YouTube in the Go live panel to use the dashboard.")
        elif planned:
            self.lbl_live.setText(f"Not live. Next Go Live uses the scheduled stream: {planned['title']}")
        else:
            self.lbl_live.setText("Not live. Go Live creates a new stream with the details above.")

    def _details(self):
        return {"description": self.txt_desc.toPlainText().strip(), "category": self.cmb_cat.currentData(),
                "kids": bool(self.cmb_kids.currentData()), "latency": self.cmb_lat.currentData(),
                "dvr": self.chk_dvr.isChecked(), "thumbnail": self._thumb}

    def save(self):
        d = self._details()
        title = self.edt_title.text().strip() or "Live stream"
        self.ctl.edt_title.setText(title)
        for name, val in (("live_title", title), ("live_desc", d["description"]), ("live_category", d["category"]),
                          ("live_kids", "true" if d["kids"] else "false"), ("live_latency", d["latency"]),
                          ("live_dvr", "true" if d["dvr"] else "false"), ("live_thumb", d["thumbnail"])):
            self.s.setValue(name, val)
        self.note("Saved. The next Go Live uses these details.")
        return title, d

    # ------------------------------------------------ thumbnail
    def _choose_thumb(self):
        path, _ = QFileDialog.getOpenFileName(self, "Thumbnail (JPG or PNG, up to 2 MB, 1280x720 is ideal)",
                                              os.path.dirname(self._thumb), "Images (*.jpg *.jpeg *.png)")
        if path:
            self._set_thumb(path)

    def _set_thumb(self, path, quiet=False):
        if path and os.path.isfile(path) and os.path.getsize(path) > THUMB_MAX:
            self.note("That file is larger than 2 MB, which YouTube refuses. Choose a smaller one.")
            return
        pm = QPixmap(path) if path and os.path.isfile(path) else QPixmap()
        if path and pm.isNull():
            if not quiet:
                self.note("That picture could not be read.")
            path = ""
        self._thumb = path
        if pm.isNull():
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText("none")
        else:
            self.lbl_thumb.setPixmap(pm.scaled(126, 70, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.lbl_thumb.setToolTip(path)

    # ------------------------------------------------ live stream
    def _apply_live(self):
        b = self.ctl.broadcast
        if b is None:
            return
        title, d = self.save()
        yt, bid, privacy = self.ctl.yt, b["id"], b["privacy"]

        def work():
            yt.update_details(bid, title, d["description"], d["category"])
            yt.set_privacy(bid, privacy, d["kids"])
            if d["thumbnail"]:
                yt.set_thumbnail(bid, d["thumbnail"])
            return title

        def done(res):
            ok, val = res
            if ok and self.ctl.broadcast is not None:
                self.ctl.broadcast["title"] = val
            self.note("The live stream was updated." if ok else f"Not updated: {val}")
            self._refresh()
        self.note("Sending to YouTube…")
        self.ctl._bg(work, done)

    def _open(self, url):
        b = self.ctl.broadcast
        if b:
            webbrowser.open(url.format(id=b["id"]))

    def _copy(self):
        b = self.ctl.broadcast
        if b:
            QGuiApplication.clipboard().setText(b["watch"])
            self.note("Link copied.")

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
            self.lst.clear()
            for b in val:
                when = b["start"].astimezone().strftime("%a %d %b %Y  %H:%M") if b["start"] else "no time"
                mark = "  ← next Go Live" if self.ctl.planned and self.ctl.planned["id"] == b["id"] else ""
                it = QListWidgetItem(f"{when}   ·   {b['privacy'].upper()}   ·   {b['title']}{mark}")
                it.setData(Qt.UserRole, b)
                self.lst.addItem(it)
                if b["id"] == keep:
                    self.lst.setCurrentItem(it)
            if self.ctl.planned and all(b["id"] != self.ctl.planned["id"] for b in val):
                self.ctl.set_planned(None)
            self._refresh()
        self.ctl._bg(self.ctl.yt.upcoming, done)

    def _schedule(self):
        title, d = self.save()
        when = self.dt.dateTime()
        if when <= QDateTime.currentDateTime().addSecs(60):
            self.note("Choose a time in the future.")
            return
        privacy = self.ctl.cmb_vis.currentData()
        if privacy == "public" and QMessageBox.question(
                self, "Schedule a public stream?",
                "Visibility is PUBLIC: the upcoming stream will show on your channel to everyone. Continue?") != QMessageBox.Yes:
            return
        start = when.toUTC().toPython().replace(tzinfo=timezone.utc)
        yt = self.ctl.yt

        def done(res):
            ok, val = res
            if ok:
                warn = " ".join(val["warnings"])
                self.note(f"Scheduled as {val['privacy'].upper()}." + (f" {warn}" if warn else ""))
                self.reload()
            else:
                self.note(f"Not scheduled: {val}")
        self.note("Creating the scheduled stream…")
        self.ctl._bg(lambda: yt.create_broadcast(title, privacy, d["description"], d, start=start, bind=False), done)

    def _use(self):
        it = self.lst.currentItem()
        if it is None:
            return
        b = it.data(Qt.UserRole)
        same = self.ctl.planned and self.ctl.planned["id"] == b["id"]
        self.ctl.set_planned(None if same else b)
        self.note("Go Live will create a new stream again." if same else
                  f"The next Go Live sends to: {b['title']} ({b['privacy'].upper()}).")
        self.reload()

    def _delete(self):
        it = self.lst.currentItem()
        if it is None:
            return
        b = it.data(Qt.UserRole)
        if QMessageBox.question(self, "Delete the scheduled stream?",
                                f"Delete '{b['title']}' from your channel? This cannot be undone.") != QMessageBox.Yes:
            return
        yt = self.ctl.yt

        def done(res):
            ok, val = res
            self.note("Deleted." if ok else f"Not deleted: {val}")
            if ok and self.ctl.planned and self.ctl.planned["id"] == b["id"]:
                self.ctl.set_planned(None)
            self.reload()
        self.ctl._bg(lambda: yt.delete_broadcast(b["id"]), done)
