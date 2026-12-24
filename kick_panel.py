# SPDX-License-Identifier: GPL-3.0-only
"""The Kick box: where Go Live sends the stream (YouTube, Kick or both) and everything about the Kick side of it."""
import json
import webbrowser

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QVBoxLayout, QWidget)

import secret_store
from kick_api import DASHBOARD_URL, MAX_FPS, MAX_KBPS, MAX_SIZE, REDIRECT, SETUP_URL, Kick, ingest, tag_list
from stream_core import output_mode
from youtube_api import YouTubeError

PLACES = (("youtube", "YouTube"), ("kick", "Kick"), ("both", "YouTube and Kick"))
KBPS = (3000, 4500, 6000, 7500, MAX_KBPS)
BEST = 7500                                    # leaves the sound a little room under Kick's limit


class KickBox(QObject):
    def __init__(self, ctl):
        super().__init__(ctl)
        self.ctl, self.s = ctl, ctl.s
        try:
            saved = json.loads(secret_store.load(self.s, "kick_client") or "{}")
        except ValueError:
            saved = {}
        self.api = Kick(saved.get("id", ""), saved.get("secret", ""), secret_store.load(self.s, "kick_refresh"),
                        lambda t: ctl._back.emit(lambda v: secret_store.save(self.s, "kick_refresh", v), t))
        self.name, self.signing, self.line = "", False, ""
        self.watching = ""                   # its viewers
        self._asked = ""                     # the category text last searched for

        self.cmb_dest = QComboBox()
        for key, text in PLACES:
            self.cmb_dest.addItem(text, key)
        self.cmb_dest.setCurrentIndex(max(0, self.cmb_dest.findData(str(self.s.value("live_dest", "youtube")))))
        self.cmb_dest.setToolTip("Where Go Live sends the stream. Both at once needs the upload and the GPU for one more stream.")

        self.lbl_account = QLabel("", objectName="muted")
        self.lbl_account.setWordWrap(True)
        self.btn_sign = QPushButton("Sign in with Kick")
        self.btn_sign.clicked.connect(self._sign_clicked)
        self.btn_setup = QPushButton("Kick app…", objectName="pill")
        self.btn_setup.setToolTip("The ID and secret of your own Kick app, which the sign-in needs.")
        self.btn_setup.clicked.connect(self.setup)
        self.edt_server = QLineEdit(str(self.s.value("kick_server", "") or ""))
        self.edt_server.setPlaceholderText("rtmps://… from Kick's dashboard: Channel → Stream URL and Key")
        self.edt_server.editingFinished.connect(lambda: self.s.setValue("kick_server", self.edt_server.text().strip()))
        self.edt_key = QLineEdit(secret_store.load(self.s, "kick_key"))
        self.edt_key.setEchoMode(QLineEdit.Password)
        self.edt_key.setPlaceholderText("Stream key from Kick's dashboard")
        self.edt_key.editingFinished.connect(lambda: secret_store.save(self.s, "kick_key", self.edt_key.text().strip()))
        self.cmb_kbps = QComboBox()
        for k in KBPS:
            self.cmb_kbps.addItem(f"{k / 1000:g} Mbps" + (" · recommended" if k == BEST else " · Kick's limit" if k == MAX_KBPS else ""), k)
        self.cmb_kbps.setCurrentIndex(max(0, self.cmb_kbps.findData(int(self.s.value("kick_kbps", BEST)))))
        self.edt_title = QLineEdit(str(self.s.value("kick_title", "") or ""))
        self.edt_title.setPlaceholderText("Empty: the YouTube title")
        self.edt_title.textChanged.connect(lambda t: self.s.setValue("kick_title", t.strip()))
        self.cmb_cat = QComboBox()
        self.cmb_cat.setEditable(True)
        self.cmb_cat.setInsertPolicy(QComboBox.NoInsert)
        self.cmb_cat.lineEdit().setPlaceholderText("Type a game to search. Empty: as it is on Kick")
        self.cmb_cat.completer().setCompletionMode(self.cmb_cat.completer().CompletionMode.PopupCompletion)
        self.cmb_cat.completer().setFilterMode(Qt.MatchContains)
        cid, cname = int(self.s.value("kick_cat", 0) or 0), str(self.s.value("kick_cat_name", "") or "")
        if cid:
            self.cmb_cat.addItem(cname, cid)
        else:
            self.cmb_cat.setCurrentIndex(-1)
        self._find = QTimer(self, singleShot=True, interval=500, timeout=self._search)
        self.cmb_cat.editTextChanged.connect(self._cat_typed)
        self.edt_tags = QLineEdit(str(self.s.value("kick_tags", "") or ""))
        self.edt_tags.setPlaceholderText("Up to 10, separated by commas")
        self.edt_tags.textChanged.connect(lambda t: self.s.setValue("kick_tags", t.strip()))
        self.btn_send = QPushButton("Update on Kick now", objectName="pill")
        self.btn_send.setToolTip("Go Live sends these by itself. This changes them on Kick right away, also while live.")
        self.btn_send.clicked.connect(self._send_details)
        self.btn_dash = QPushButton("Kick dashboard", objectName="pill")
        self.btn_dash.clicked.connect(lambda: webbrowser.open(DASHBOARD_URL))
        self.lbl_info = QLabel("", objectName="small")
        self.lbl_info.setWordWrap(True)
        self.lbl_line = QLabel("", objectName="small")
        self.lbl_line.setWordWrap(True)

        self.form = QWidget()
        g = QGridLayout(self.form)
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        g.setColumnMinimumWidth(0, 120)
        g.setColumnStretch(1, 1)

        def line(*widgets):
            h = QHBoxLayout()
            h.setSpacing(6)
            for i, w in enumerate(widgets):
                h.addWidget(w, 0 if i else 1)
            return h
        g.addLayout(line(self.lbl_account, self.btn_setup, self.btn_sign), 0, 0, 1, 2)
        self.rows = {}
        for r, (text, w) in enumerate((("Server URL", self.edt_server), ("Stream key", self.edt_key), ("Title", self.edt_title),
                                       ("Category", self.cmb_cat), ("Tags", self.edt_tags), ("Video bitrate", self.cmb_kbps)), start=1):
            self.rows[w] = QLabel(text, objectName="muted")
            g.addWidget(self.rows[w], r, 0)
            g.addWidget(w, r, 1)
        g.addWidget(self.lbl_info, 7, 0, 1, 2)
        g.addWidget(self.lbl_line, 8, 0, 1, 2)
        g.addLayout(line(QWidget(), self.btn_send, self.btn_dash), 9, 0, 1, 2)
        self.boxes = (self.cmb_dest, self.cmb_kbps, self.cmb_cat)      # the wheel must not change these by accident

        self.cmb_dest.currentIndexChanged.connect(self._dest_changed)
        self.cmb_kbps.currentIndexChanged.connect(lambda _i: (self.s.setValue("kick_kbps", self.cmb_kbps.currentData()), ctl._refresh()))

    def start(self):
        """Once the window is there: whose channel is it?"""
        if self.api.signed_in:
            self.ctl._bg(self.api.channel, self._got_channel)

    # ------------------------------------------------ where to
    @property
    def on(self):
        return self.cmb_dest.currentData() != "youtube"

    @property
    def only(self):
        return self.cmb_dest.currentData() == "kick"

    @property
    def beside(self):
        """Kick is a second stream beside YouTube's."""
        return self.cmb_dest.currentData() == "both"

    def _dest_changed(self):
        self.s.setValue("live_dest", self.cmb_dest.currentData())
        self.ctl._fit_title()
        self.ctl._refresh()

    def mode(self):
        """(width, height, fps) sent to Kick: the stream's own choices, within Kick's limits. Always landscape."""
        L = self.ctl
        w, h, fps = L._capture_mode()
        out, rate = L.cmb_out.currentData() or 0, L.cmb_ofps.currentData() or 0
        if (rate or fps) > MAX_FPS + 0.5:
            rate = MAX_FPS
        m = output_mode(w, h, fps, out, rate)
        if m[0] > MAX_SIZE[0] or m[1] > MAX_SIZE[1]:
            m = output_mode(w, h, fps, min(MAX_SIZE[1], int(MAX_SIZE[0] * h / w) // 2 * 2), rate)
        return m

    def args(self, base, encoder):
        """The stream engine's settings for Kick, from those of the main stream."""
        w, h, fps = self.mode()
        cap = self.ctl._capture_mode()
        return dict(base, encoder=encoder, kbps=int(self.cmb_kbps.currentData()), rc="cbr", shape="wide",
                    out_height=0 if h == cap[1] else h, out_fps=0 if fps == cap[2] else fps)

    @staticmethod
    def encoder(main):
        """H.264 on the card that encodes the main stream: Kick takes nothing else."""
        return main if main == "libx264" else "h264_" + main.split("_")[1]

    # ------------------------------------------------ go live
    def missing(self):
        """What has to be filled in before Kick can be used, or ''."""
        if self.api.signed_in:
            return ""
        try:
            ingest(self.edt_server.text(), self.edt_key.text())
        except YouTubeError as e:
            return str(e) if self.edt_server.text().strip() and self.edt_key.text().strip() else \
                "Paste Kick's server URL and stream key, or sign in with Kick."
        return ""

    def wanted(self):
        """What Go Live has to know, read on the GUI thread."""
        return dict(server=self.edt_server.text(), key=self.edt_key.text(), title=self.edt_title.text().strip() or
                    (self.ctl.planned["title"] if self.ctl.planned and self.beside else self.ctl.edt_title.text().strip()), category=int(self.s.value("kick_cat", 0) or 0), tags=tag_list(self.edt_tags.text()))

    def prepare(self, want):
        """(address to send to, warnings). Runs on a worker thread."""
        if not self.api.signed_in:
            return ingest(want["server"], want["key"]), []
        warn = []
        try:
            self.api.set_details(want["title"], want["category"], want["tags"])
        except YouTubeError as e:
            warn.append(f"Kick: title, category and tags were not changed. {e}")
        try:
            c = self.api.channel()
            if c["url"] and c["key"]:
                return ingest(c["url"], c["key"]), warn
            why = "Kick did not give the stream key."
        except YouTubeError as e:
            why = str(e)
        if want["server"].strip() and want["key"].strip():             # pasted earlier: good enough
            return ingest(want["server"], want["key"]), warn
        raise YouTubeError(f"{why} Paste the server URL and stream key from Kick's dashboard instead.")

    def _send_details(self):
        w = self.wanted()
        self.lbl_line.setText("Sending to Kick…")
        self.ctl._bg(lambda: self.api.set_details(w["title"], w["category"], w["tags"]),
                     lambda r: self.lbl_line.setText("Kick has the new title, category and tags." if r[0] else f"Not changed: {r[1]}"))

    def poll(self):
        """How many are watching (needs the sign-in)."""
        if self.api.signed_in and self.on:
            self.ctl._bg(self.api.channel, lambda r: setattr(self, "watching", f" · {r[1]['viewers']} watching"
                                                             if r[0] and r[1]["live"] and r[1]["viewers"] is not None else ""))

    # ------------------------------------------------ category
    def _cat_typed(self, text):
        i = self.cmb_cat.findText(text.strip(), Qt.MatchFixedString)
        cid = self.cmb_cat.itemData(i) if i >= 0 else 0
        self.s.setValue("kick_cat", cid or 0)
        self.s.setValue("kick_cat_name", self.cmb_cat.itemText(i) if cid else "")
        if not cid and len(text.strip()) >= 3 and self.api.signed_in:
            self._find.start()
        else:
            self._find.stop()

    def _search(self):
        self._asked = text = self.cmb_cat.currentText().strip()

        def done(res):
            if text != self._asked or self.cmb_cat.currentText().strip() != text:
                return                       # typed on meanwhile
            if not res[0] or not res[1]:
                self.lbl_line.setText(res[1] if not res[0] else f"Kick has no category like “{text}”.")
                return
            self.lbl_line.setText("")
            edit = self.cmb_cat.lineEdit()
            typing = edit.hasFocus()
            self.cmb_cat.blockSignals(True)
            self.cmb_cat.clear()
            for cid, name in res[1]:
                self.cmb_cat.addItem(name, cid)
            self.cmb_cat.setCurrentIndex(-1)
            self.cmb_cat.setEditText(text)
            self.cmb_cat.blockSignals(False)
            self._cat_exact(text)
            if typing:
                self.cmb_cat.completer().setCompletionPrefix(text)
                self.cmb_cat.completer().complete()
        self.ctl._bg(lambda: self.api.categories(text), done)

    def _cat_exact(self, text):
        i = self.cmb_cat.findText(text, Qt.MatchFixedString)
        if i >= 0:
            self.s.setValue("kick_cat", self.cmb_cat.itemData(i))
            self.s.setValue("kick_cat_name", self.cmb_cat.itemText(i))

    # ------------------------------------------------ account
    def setup(self):
        """Ask for the user's own Kick app. True when it was saved."""
        d = QDialog(self.ctl.win)
        d.setWindowTitle("Your Kick app")
        d.setMinimumWidth(520)
        v = QVBoxLayout(d)
        text = QLabel("Kick lets a program sign in only through a Kick app, and has no kind of app that can be built into a "
                      "program. So you make your own, once and only for you:<ol>"
                      "<li>On Kick, open Settings → Developer (Kick asks for two-factor sign-in first).</li>"
                      "<li>Create an app and give it the redirect URL below.</li>"
                      "<li>Allow it to read the channel, change the channel and read the stream key.</li>"
                      "<li>Copy its Client ID and Client Secret to here.</li></ol>"
                      "They are stored encrypted on this PC and sent only to Kick. Without an app, use the server URL and stream key.")
        text.setWordWrap(True)
        v.addWidget(text)
        g = QGridLayout()
        url = QLineEdit(REDIRECT)
        url.setReadOnly(True)
        copy = QPushButton("Copy", objectName="pill")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(REDIRECT))
        cid, sec = QLineEdit(self.api.client_id), QLineEdit(self.api.client_secret)
        sec.setEchoMode(QLineEdit.Password)
        for r, (name, w) in enumerate((("Redirect URL", url), ("Client ID", cid), ("Client Secret", sec))):
            g.addWidget(QLabel(name, objectName="muted"), r, 0)
            g.addWidget(w, r, 1)
        g.addWidget(copy, 0, 2)
        v.addLayout(g)
        h = QHBoxLayout()
        guide, cancel, save = QPushButton("Kick's guide"), QPushButton("Cancel"), QPushButton("Save", objectName="primary")
        guide.clicked.connect(lambda: webbrowser.open(SETUP_URL))
        cancel.clicked.connect(d.reject)
        save.clicked.connect(d.accept)
        for b in (guide, cancel, save):
            b.setAutoDefault(False)
        h.addWidget(guide)
        h.addStretch(1)
        h.addWidget(cancel)
        h.addWidget(save)
        v.addLayout(h)
        if d.exec() != QDialog.Accepted:
            return False
        return self.set_client(cid.text().strip(), sec.text().strip())

    def set_client(self, cid, sec):
        if (cid, sec) != (self.api.client_id, self.api.client_secret):
            self.api._forget()               # a sign-in belongs to the app it was made with
            self.api.client_id, self.api.client_secret, self.name = cid, sec, ""
            secret_store.save(self.s, "kick_client", json.dumps({"id": cid, "secret": sec}) if cid or sec else "")
        self.ctl._refresh()
        return self.api.ready

    def _sign_clicked(self):
        if self.signing:
            self.api.cancel_sign_in()
            return
        if self.api.signed_in:
            self.name = self.watching = ""
            self.ctl._bg(self.api.sign_out, lambda _r: (self.lbl_line.setText("Signed out of Kick."), self.ctl._refresh()))
            return
        if not self.api.ready and not self.setup():
            return
        self.signing = True
        self.lbl_line.setText("")
        self.ctl._refresh()

        def done(res):
            self.signing = False
            if res[0]:
                self.name = res[1]
            else:
                self.lbl_line.setText(res[1])
            self.ctl._refresh()
        self.ctl._bg(lambda: self.api.sign_in(webbrowser.open), done)

    def _got_channel(self, res):
        if res[0]:
            self.name = res[1]["name"]
        else:
            self.lbl_line.setText(res[1])
        self.ctl._refresh()

    # ------------------------------------------------ look
    def refresh(self, live):
        signed = self.api.signed_in
        self.form.setVisible(self.on)
        self.cmb_dest.setEnabled(not live)
        self.lbl_account.setText(f"Kick: {self.name or 'signed in'}" if signed else "Waiting for the sign-in in your browser…"
                                 if self.signing else "Kick account: not connected")
        self.btn_sign.setText("Cancel" if self.signing else "Sign out" if signed else "Sign in with Kick")
        self.btn_sign.setEnabled(not live)
        self.btn_setup.setVisible(self.api.ready and not signed and not self.signing)
        for w in (self.edt_server, self.edt_key, self.cmb_kbps):
            w.setEnabled(not live)
        for w, lab in self.rows.items():
            show = w is self.cmb_kbps or signed == (w in (self.edt_title, self.cmb_cat, self.edt_tags))
            w.setVisible(show)
            lab.setVisible(show)
        self.btn_send.setVisible(signed)
        L, (w, h, fps) = self.ctl, self.mode()
        total = int(self.cmb_kbps.currentData()) + (int(L.cmb_kbps.currentData()) if self.beside else 0) \
            + (int(L.cmb_pkbps.currentData()) if L.dual else 0)
        self.lbl_info.setText(
            f"Kick gets {w}x{h} at {fps:g} fps in H.264: it takes no H.265, and at most 1080p60 and 8 Mbps.\nEverything together: "
            f"{total / 1000:g} Mbps, so your upload should be about {total * 1.5 / 1000:.0f} Mbps."
            + ("\nIn the Kick Partner Program? Once live, turn on Multistreaming in Kick's dashboard: Kick asks for it when you "
               "are on YouTube too, and pays less for that time." if self.beside else "")
            + ("" if signed else "\nTitle and category are set in Kick's dashboard, or here after signing in."))
