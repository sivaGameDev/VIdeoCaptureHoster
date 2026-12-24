# SPDX-License-Identifier: GPL-3.0-only
"""The app's side of the command line (cli.py): takes one command at a time over a named pipe and answers it.

The pipe is open only to the same Windows user on this PC; nothing listens on the network. A command does what the
buttons do, through the same controls, so every check and lock of the app holds. What would show a stream to everyone
needs "yes" in the command, as the app asks before it too. Stream keys can be set but are never given out.
"""
import json
import os
import time

from PySide6.QtCore import QDateTime, QObject, Qt, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QCheckBox, QComboBox, QPlainTextEdit

import secret_store
from cli import PIPE
from dashboard import LANGUAGES
from scenes import SCENES, scene_name
from version import VERSION
from youtube_api import DESC_MAX, tags_from, title_room

ON, OFF = ("on", "true", "yes", "1"), ("off", "false", "no", "0")
SCENE_WORDS = {"feed": "game", "soon": "starting", "start": "starting", "back": "brb", "end": "ending"}


# what the empty choice of a list is called in a command
EMPTY = {"playlist": "none", "title-language": "none", "spoken-language": "none", "ads": "studio"}


class Refused(Exception):
    """The command was not carried out; the text says why."""


def settings(L):
    """{name: (what it is, control)} of everything `set` can change."""
    k = L.kick
    s = {"stream-to": ("where Go Live sends the stream", k.cmb_dest), "title": ("title of the next stream", L.edt_title),
         "visibility": ("who sees it on YouTube (needs the sign-in)", L.cmb_vis), "shape": ("shape of the picture", L.cmb_shape),
         "resolution": ("height of the picture; 0 = as captured", L.cmb_out), "fps": ("frame rate; 0 = as captured", L.cmb_ofps),
         "format": ("video format", L.cmb_codec), "bitrate": ("video bitrate in kbps", L.cmb_kbps),
         "bitrate-mode": ("constant or variable", L.cmb_rc), "audio-bitrate": ("in kbps", L.cmb_akbps),
         "gpu": ("the card that encodes", L.cmb_gpu), "portrait": ("also send a portrait stream", L.chk_dual),
         "portrait-scale": ("height the game fills in portrait, in %; 0 = whole game", L.cmb_cover),
         "portrait-space": ("what is above and below it", L.cmb_back), "portrait-resolution": ("width of the portrait picture", L.cmb_pout),
         "portrait-fps": ("frame rate of the portrait stream", L.cmb_pfps), "portrait-bitrate": ("in kbps", L.cmb_pkbps),
         "direct": ("send the game untouched, without logo and scenes", L.chk_direct),
         "mute-scene": ("mute the game during a scene", L.chk_mute), "logo-place": ("corner of the logo, or off", L.cmb_logo),
         "logo-size": ("in % of the height", L.cmb_lsize), "logo-opacity": ("in %", L.cmb_lop),
         "kick-server": ("server URL from Kick's dashboard", k.edt_server), "kick-bitrate": ("in kbps, at most 8000", k.cmb_kbps),
         "kick-title": ("title on Kick; empty = the YouTube title", k.edt_title), "kick-tags": ("up to 10, separated by commas", k.edt_tags)}
    if k.api.signed_in:
        s["kick-category"] = ("category on Kick, by its name; none = as it is on Kick", k.cmb_cat)
    if L.yt.signed_in:
        p = page(L)
        s.update({"description": ("YouTube description", p.txt_desc), "tags": ("YouTube tags, separated by commas", p.edt_tags),
                  "category": ("YouTube category", p.cmb_cat), "latency": ("how far viewers are behind", p.cmb_lat),
                  "playlist": ("playlist the stream is added to", p.cmb_list), "title-language": ("language of the title", p.cmb_tlang),
                  "spoken-language": ("language spoken on the stream", p.cmb_alang), "licence": ("who may use the video again", p.cmb_lic),
                  "made-for-kids": ("a legal answer: only the channel's owner knows it", p.cmb_kids),
                  "paid-promotion": ("a legal answer: only the channel's owner knows it", p.chk_paid),
                  "paid-by": ("@channel of the company that paid", p.edt_brand),
                  "altered-content": ("realistic AI-made content; ask the channel's owner", p.chk_alt),
                  "embedding": ("other websites may show the video", p.chk_embed), "show-likes": ("show the number of likes", p.chk_likes),
                  "recording-date": ("add the day of the stream", p.chk_date), "rewind": ("viewers can rewind", p.chk_dvr),
                  "keep-video": ("keep the video after the stream", p.chk_rec)})
        if L.ads_ok:
            s["ads"] = ("ads during the stream; ask the channel's owner", p.cmb_ads)
    return s


def page(L):
    """The YouTube page, up to date."""
    if not L.yt.signed_in:
        raise Refused("This needs the YouTube sign-in. The user signs in inside the app.")
    p = L.youtube_panel()
    p._refresh()
    return p


def word(data, empty="auto"):
    """An entry of a list, as a command writes it."""
    if isinstance(data, bool):
        return "on" if data else "off"
    return empty if data == "" else str(data)


def shown(w, empty="auto"):
    """A control's value as `set` takes it."""
    if isinstance(w, QCheckBox):
        return "on" if w.isChecked() else "off"
    if isinstance(w, QComboBox):
        return w.currentText() or "none" if w.isEditable() else word(w.currentData(), empty)
    return w.toPlainText() if isinstance(w, QPlainTextEdit) else w.text()


def choices(w, empty="auto"):
    if isinstance(w, QCheckBox):
        return [["on", ""], ["off", ""]]
    if isinstance(w, QComboBox) and not w.isEditable():
        return [[word(w.itemData(i), empty), w.itemText(i)] for i in range(w.count())]
    return []


def put(w, value, empty="auto"):
    """Set a control to a typed value. A list takes the short word of an entry, or its text."""
    low = value.strip().lower()
    if isinstance(w, QCheckBox):
        if low not in ON + OFF:
            raise Refused("Use on or off.")
        w.setChecked(low in ON)
    elif isinstance(w, QComboBox):
        have = choices(w, empty)
        hit = [i for i, (k, _t) in enumerate(have) if k.lower() == low] or [i for i, (_k, t) in enumerate(have) if t.lower() == low]
        if len(hit) != 1:
            raise Refused(f"“{value}” fits more than one entry; use its short word." if hit else
                          f"“{value}” is not one of the choices: {', '.join(k for k, _t in have)}")
        w.setCurrentIndex(hit[0])
    elif isinstance(w, QPlainTextEdit):
        w.setPlainText(value)
    else:
        w.setText(value)
        w.editingFinished.emit()             # some are saved only then


class CommandLink(QObject):
    def __init__(self, window, pipe=PIPE):
        """window(): the app's main window of the moment (changing the design makes a new one)."""
        super().__init__()
        self.window = window
        self.job = {"running": False, "good": True, "message": ""}     # work that YouTube or Kick has to answer
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.newConnection.connect(self._connected)
        other = QLocalSocket()               # Windows would let two apps share the name
        other.connectToServer(pipe)
        if other.waitForConnected(200):
            other.disconnectFromServer()     # an app that is already open keeps the commands
        else:
            self.server.listen(pipe)

    def _connected(self):
        while s := self.server.nextPendingConnection():
            s.readyRead.connect(lambda s=s: self._read(s))
            s.disconnected.connect(s.deleteLater)
            if s.bytesAvailable():
                self._read(s)

    def _read(self, s):
        if not s.canReadLine():
            if s.bytesAvailable() > 100000:
                s.abort()
            return
        try:
            req = json.loads(bytes(s.readLine()).decode("utf-8"))
            answer = dict(self.run(req), ok=True)
        except Refused as e:
            answer = {"ok": False, "message": str(e)}
        except Exception as e:               # noqa: BLE001 - a wrong command must never end the app
            answer = {"ok": False, "message": f"{type(e).__name__}: {e}"}
        s.write(json.dumps(answer).encode() + b"\n")
        s.flush()

    def run(self, req):
        do = getattr(self, "do_" + str(req.get("do", "")).replace("-", "_"), None)
        if do is None:
            raise Refused("This version of CaptureStream does not know that command.")
        w = self.window()
        return do(w, w.live, req) or {}

    def _start(self, L, begin, say, good=lambda res: res[0], yes=False, data=None):
        """Carry out begin(), which starts a background job of the app; `job` tells how it went, in the words of say()."""
        if self.job["running"]:
            raise Refused("Another command is still waiting for an answer. Try again in a moment.")
        self.job = job = {"running": True, "good": True, "message": ""}

        def told(res):
            job.update(running=False, good=bool(good(res)), message=say(), data=data() if data and res[0] else None)
        try:
            with L.answering(yes) as asked, L.following(told) as started:
                begin()
                begun = started()
        except Exception:
            job["running"] = False
            raise
        if not begun:
            job["running"] = False
            raise Refused(f"{asked[0]} Add --yes to do it." if asked and not yes else say() or "Nothing was started.")
        return {"job": True}

    def do_job(self, _w, _L, _req):
        return dict(self.job)

    # ------------------------------------------------ commands: (window, its live controller, request) -> answer
    def do_status(self, w, L, _req):
        e, s = L.engine, L.engine.stats if L.engine.active else {}
        state = "preparing" if L._busy else "finishing" if L.finishing else \
            {"starting": "connecting"}.get(e.state, "live") if L.streaming else \
            "ending" if not L.idle and (e.streaming or e.state == "off") else "offline"      # a recording alone is offline
        m = L._capture_mode()
        return {"version": VERSION, "state": state, "stream_to": L.kick.cmb_dest.currentData(), "portrait": L.dual,
                "seconds": int(time.time() - e.started_at) if state == "live" and e.started_at else 0,
                "title": L.edt_title.text(), "visibility": L.broadcast["privacy"] if L.broadcast else None,
                "links": [b["watch"] for b in (L.broadcast, L.broadcast2) if b and b.get("watch")],
                "fps": round(s.get("fps", 0), 1), "kbps": round(s.get("kbps", 0)), "sent_mb": round(s.get("bytes", 0) / 1048576, 1),
                "repeated": s.get("repeated", 0), "skipped": s.get("skipped", 0),
                "portrait_line": L._pline if L.streaming else "", "kick_line": L._kline if L.streaming else "", "youtube_line": L.yt_line,
                "scene": L.cmb_scene.currentData(), "scene_name": scene_name(L.cmb_scene.currentData()),
                "capturing": w.capturing, "source": w.cmb_video.currentText(), "capture": f"{m[0]}x{m[1]} at {m[2]:g} fps",
                "recording": e.recording, "saving": e.saving and e.state == "off", "last_recording": w.last_recording,
                "scheduled": L.planned["title"] if L.planned else "",
                "signed_in": {"youtube": L.yt.signed_in, "kick": L.kick.api.signed_in},
                "message": L.lbl_stats.text(), "encoder_test": L.lbl_test.text() if not L.lbl_test.isHidden() else ""}

    def do_live(self, _w, L, req):
        if L.streaming:
            raise Refused("Already live.")
        if L._busy or not L.idle or L.finishing:
            raise Refused("The app is busy: a stream is ending, or a recording runs. Try again when it is done.")
        with L.answering(bool(req.get("yes"))) as asked:
            L.go_live()
        if asked and not req.get("yes"):
            raise Refused(f"{asked[0]} Add --yes to go live like this.")
        if not L._busy and not L.streaming:
            raise Refused(L.lbl_stats.text() or "Not started: is the capture device connected?")

    def do_end(self, _w, L, req):
        if L.finishing and req.get("now"):
            L._close_broadcast()
        elif not L.streaming and not L.finishing:
            raise Refused("Nothing is live.")
        else:
            L.end()

    def do_capture(self, w, L, req):
        if req.get("on"):
            if not w.capturing:
                w.open_render()
                if not w.capturing:
                    raise Refused(w.lbl_foot.text())
        elif w.capturing:
            if not L.idle:
                raise Refused("A stream or recording is running. End it first.")
            w.close_render()
            w.stop_capture()

    def do_scene(self, _w, L, req):
        kinds = [k for k, _n in SCENES]
        kind = str(req.get("name", "")).lower()
        kind = SCENE_WORDS.get(kind, kind)
        if kind not in kinds:
            raise Refused(f"No such scene. Choose one of: {', '.join(kinds)}")
        if kind != "game" and L.chk_direct.isChecked():
            raise Refused("Direct stream is on, so scenes are off. Before going live: set direct off")
        L.cmb_scene.setCurrentIndex(L.cmb_scene.findData(kind))
        return {"message": f"Scene: {scene_name(kind)}"}

    def do_record(self, w, L, req):
        on = bool(req.get("on"))
        if on == L.engine.recording:
            raise Refused("Already recording." if on else "Not recording.")
        if on and (L._busy or L.engine.state == "ending"):
            raise Refused("The app is busy. Try again in a moment.")
        if on and not w.capturing:
            raise Refused("Start the capture first: capture start")
        w.toggle_record()

    def do_screenshot(self, w, _L, _req):
        path = w.screenshot()
        if not path:
            raise Refused(w.lbl_foot.text())
        return {"message": os.path.normpath(path)}

    def do_settings(self, _w, L, _req):
        files = [dict(name="logo", about="picture shown on the stream: a file", choices=[],
                      value=str(L.s.value("live_logo_path", "") or "") or "none")]
        if L.yt.signed_in:
            files.append(dict(name="thumbnail", about="JPG or PNG file, 2 MB at most; none = no thumbnail", choices=[],
                              value=page(L)._thumb or "none"))
        return {"settings": files + [dict(name=n, about=a, value=shown(c, EMPTY.get(n, "auto")), choices=choices(c, EMPTY.get(n, "auto")))
                             for n, (a, c) in settings(L).items()]}

    def do_set(self, _w, L, req):
        name, value = str(req.get("name", "")), str(req.get("value", ""))
        if name == "logo":                   # the picture itself
            path = os.path.abspath(value)
            if not L.cmb_logo.isEnabled():
                raise Refused("Locked while live or recording.")
            if not os.path.isfile(path):
                raise Refused(f"No such file: {path}")
            L.s.setValue("live_logo_path", path)
            L._refresh()
            return {"value": path}
        if name == "thumbnail":
            p, path = page(L), "" if value.lower() == "none" else os.path.abspath(value)
            if path and (not os.path.isfile(path) or not path.lower().endswith((".jpg", ".jpeg", ".png"))):
                raise Refused(f"Not a JPG or PNG file: {path}")
            p.note("")
            p._set_thumb(path)
            if p._thumb != path:
                raise Refused(p.lbl_note.text())
            return {"value": path or "none"}
        have, empty = settings(L), EMPTY.get(name, "auto")
        if name == "ads" and name not in have and L.yt.signed_in:
            raise Refused("YouTube has not said that this channel can show ads on its streams.")
        if name not in have:
            raise Refused(f"No setting called “{name}”. `settings` lists them.")
        w = have[name][1]
        if not w.isEnabled():
            raise Refused("This cannot be changed now: it is locked while live or recording, needs the sign-in, or does not go with "
                          "the other settings.")
        if name == "kick-category":
            return self._kick_category(L, value.strip())
        if name == "description" and len(value) > DESC_MAX:
            raise Refused(f"Too long: {len(value)} characters, YouTube takes {DESC_MAX}.")
        if name == "logo-place" and value.lower() != "off" and not os.path.isfile(str(L.s.value("live_logo_path", "") or "")):
            raise Refused("Choose the picture first: set logo FILE")
        with L.answering(bool(req.get("yes"))) as asked:
            put(w, value, empty)
        if L.panel is not None:
            L.panel.save()                   # now, not when the typing pause is over
        if asked and not req.get("yes"):
            raise Refused(f"{asked[0]} Add --yes to do it.")
        now = shown(w, empty)
        note = ""
        if name == "tags":
            kept, asked_for = len(tags_from(value)[0]), len({t.strip().lstrip("#").strip().lower() for t in value.split(",")} - {""})
            note = f"Only the first {kept} tags are used: YouTube takes no more." if kept < asked_for else ""
        elif not isinstance(w, (QCheckBox, QComboBox)) and now.strip() != value.strip():
            note = "Shortened, or characters left out, to fit."
        return {"value": now, "note": note}

    def _kick_category(self, L, name):
        k = L.kick
        if name.lower() in ("", "none"):
            k.cmb_cat.setEditText("")
            return {"value": "none"}
        said = []

        def done(res):
            got = res[1] if res[0] else []
            hit = [(cid, n) for cid, n in got if n.lower() == name.lower()]
            if hit:
                cid, n = hit[0]
                if k.cmb_cat.findData(cid) < 0:
                    k.cmb_cat.addItem(n, cid)
                k.cmb_cat.setCurrentIndex(k.cmb_cat.findData(cid))
                k.cmb_cat.setEditText(n)
                said.append(f"kick-category = {n}")
            else:
                said.append(str(res[1]) if not res[0] else f"Kick has no category “{name}”." +
                            (f" It has: {', '.join(n for _c, n in got[:10])}" if got else ""))
        return self._start(L, lambda: L._bg(lambda: k.api.categories(name), done), lambda: said[0],
                           lambda res: said[0].startswith("kick-category = "))

    def do_playlists(self, _w, L, _req):
        """Read the channel's playlists, so that they can be chosen."""
        p = page(L)
        if p._playlists_for == L.yt.refresh_token:
            return {}
        return self._start(L, p._load_playlists, lambda: "" if p._playlists_for else "The playlists could not be read.")

    def do_translate(self, _w, L, req):
        p, lang = page(L), str(req.get("lang", ""))
        names = {k.lower(): (k, t) for k, t in LANGUAGES}
        if not lang:
            return {"texts": [{"language": k, "title": v[0], "description": v[1]} for k, v in p._texts.items() if v[0].strip()]}
        if lang.lower() not in names:
            raise Refused(f"No such language. Use one of: {', '.join(k for k, _t in LANGUAGES)}")
        key, name = names[lang.lower()]
        if req.get("remove"):
            p._texts.pop(key, None)
        else:
            if not p.cmb_tlang.currentData():
                raise Refused("Choose the language of the normal title first: set title-language en")
            if key == p.cmb_tlang.currentData():
                raise Refused("That is the language of the normal title. Use set title and set description.")
            title, desc = p._texts.get(key, ["", ""])
            title = title if req.get("title") is None else str(req["title"]).strip()
            desc = desc if req.get("description") is None else str(req["description"])
            room = title_room(L.dual)
            if not title:
                raise Refused("A translation needs a title: --title")
            if len(title) > room or len(desc) > DESC_MAX:
                raise Refused(f"Too long: the title may have {room} characters, the description {DESC_MAX}.")
            p._texts[key] = [title, desc]
        p._show_text()
        p._counts()
        p.save()
        return {"message": f"{name}: {'removed' if req.get('remove') else p._texts[key][0]}"}

    def do_apply(self, _w, L, req):
        if not L.streaming:
            raise Refused("Nothing is live.")
        if req.get("name") == "kick":
            if not (L.kick.on and L.kick.api.signed_in):
                raise Refused("Not live on Kick, or not signed in to Kick.")
            return self._start(L, L.kick._send_details, L.kick.lbl_line.text)
        p = page(L)
        if L.broadcast is None:
            raise Refused("This stream was not created by the app, so its details can only be changed on YouTube's website.")
        if not p.btn_apply.isEnabled():
            raise Refused("The details are being sent already.")
        return self._start(L, p._apply_live, p.lbl_note.text, lambda res: res[0] and not res[1])

    def do_ads(self, _w, L, req):
        p = page(L)
        if not L.ads_ok:
            raise Refused("This channel cannot show ads on its streams.")
        if not L.streaming or L.broadcast is None:
            raise Refused("Nothing is live.")
        fn, said = (L.yt.ad_break, "Ad break sent.") if req.get("what") == "break" else \
            (L.yt.pause_ads, "No automatic ads for the next 10 minutes.")
        return self._start(L, lambda: p._ads(fn, said), p.lbl_note.text)

    # ------------------------------------------------ scheduled streams
    def do_schedule_list(self, _w, L, _req):
        p = page(L)

        def rows():
            got = [p.lst.item(i).data(Qt.UserRole) for i in range(p.lst.count())]
            return [{"id": b["id"], "title": b["title"], "start": b["start"].astimezone().strftime("%Y-%m-%d %H:%M") if b["start"] else "",
                     "visibility": b["privacy"], "portrait": bool(b["portrait"]),
                     "next": bool(L.planned and L.planned["id"] == b["id"])} for b in got]
        return self._start(L, p.reload, p.lbl_note.text, data=rows)

    def do_schedule_add(self, _w, L, req):
        p = page(L)
        when = QDateTime.fromString(str(req.get("when", "")).replace("T", " "), "yyyy-MM-dd HH:mm")
        if not when.isValid():
            raise Refused("Write the time like this, in this PC's time: \"2027-01-31 20:00\"")
        i = p.cmb_len.findData(int(req.get("hours") or 0))
        if i < 0:
            raise Refused(f"The planned length can be {', '.join(str(p.cmb_len.itemData(n)) for n in range(1, p.cmb_len.count()))} hours.")
        p.dt.setDateTime(when)
        p.cmb_len.setCurrentIndex(i)
        return self._start(L, p._schedule, p.lbl_note.text, yes=bool(req.get("yes")))

    def _pick(self, p, req):
        """Select the scheduled stream that a command names (the list was read just before)."""
        for i in range(p.lst.count()):
            if p.lst.item(i).data(Qt.UserRole)["id"] == req.get("id"):
                p.lst.setCurrentRow(i)
                return
        raise Refused("No scheduled stream has that id. `schedule list` shows them.")

    def do_schedule_use(self, _w, L, req):
        p = page(L)
        if L.engine.active or L._busy:
            raise Refused("Not while live or recording.")
        if req.get("id") == "none":
            L.set_planned(None)
            return {"message": "Go Live will create a new stream."}
        self._pick(p, req)
        if not L.planned or L.planned["id"] != req["id"]:              # the button would take it back
            p._use()
        return {"message": f"The next Go Live sends to: {L.planned['title']} ({L.planned['privacy'].upper()})."}

    def do_schedule_delete(self, _w, L, req):
        p = page(L)
        if L.engine.active or L._busy:
            raise Refused("Not while live or recording.")
        self._pick(p, req)
        return self._start(L, p._delete, p.lbl_note.text, yes=bool(req.get("yes")))

    def do_key(self, _w, L, req):
        box, name = {"youtube": (L.edt_key, "live_key"), "portrait": (L.edt_pkey, "live_pkey"),
                     "kick": (L.kick.edt_key, "kick_key")}[req["name"]]
        if not L.idle or L._busy:
            raise Refused("Locked while live or recording.")
        box.setText(str(req.get("value", "")).strip())
        secret_store.save(L.s, name, box.text())
        return {"message": "Saved, encrypted." if box.text() else "Removed."}

    def do_test_encoder(self, _w, L, _req):
        if L._busy or not L.idle:
            raise Refused("The app is busy: end the stream or recording first.")
        L._test_encoder(force=True)

    def do_close(self, w, L, req):
        if (not L.idle or L.finishing) and not req.get("yes"):
            raise Refused("A stream or recording is running. Add --yes to end it and close the app.")
        QTimer.singleShot(200, w.close)

    def do_show(self, w, _L, _req):
        w.setWindowState(w.windowState() & ~Qt.WindowMinimized)
        w.show()
        w.raise_()
        w.activateWindow()
