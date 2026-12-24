# SPDX-License-Identifier: GPL-3.0-only
"""YouTube account connection: sign in with Google, create a live broadcast with a chosen visibility
(private / unlisted / public), get its stream address, change visibility and end it.

Uses only YouTube's official Live Streaming API over HTTPS. Sign-in happens in the user's own browser
(OAuth 2.0 for desktop apps with PKCE): this app never sees the Google password, only a token that can
be revoked at https://myaccount.google.com/permissions.

The OAuth client (client id / secret) is CaptureStream's own, bundled into the release build from
oauth_client.json (never committed: see docs/google-verification.md). Only a build without that file (such as
running from source) asks for a client from the user's own Google Cloud project.
"""
import base64
import functools
import hashlib
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API_URL = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3"
SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
STREAM_TITLE = "CaptureStream"          # the reusable stream (ingest point) this app keeps on the channel
STREAM_TITLE_2 = "CaptureStream Portrait"   # a second one, for the portrait stream sent at the same time
TITLE_MAX, DESC_MAX, TAGS_MAX = 100, 5000, 500     # YouTube's limits, in characters
PORTRAIT_END = "| Portrait"             # what the portrait stream has after the shared title
PRIVACY = ("private", "unlisted", "public")
LATENCY = ("normal", "low", "ultraLow")
CATEGORIES = (("20", "Gaming"), ("24", "Entertainment"), ("22", "People & Blogs"), ("17", "Sports"),
              ("10", "Music"), ("28", "Science & Technology"), ("27", "Education"), ("26", "Howto & Style"),
              ("23", "Comedy"), ("25", "News & Politics"),
              ("1", "Film & Animation"), ("2", "Autos & Vehicles"), ("15", "Pets & Animals"), ("19", "Travel & Events"),
              ("29", "Nonprofits & Activism"))
ADS = ("", "off", "manual", "low", "medium", "high")    # "" = whatever YouTube Studio is set to
THUMB_MAX = 2 * 1024 * 1024            # YouTube's limit for a thumbnail file

DONE_PAGE = (b"<html><body style='font-family:Segoe UI,sans-serif;background:#111;color:#eee;text-align:center;"
             b"padding-top:80px'><h2>Signed in</h2><p>You can close this tab and go back to the app.</p></body></html>")
FAIL_PAGE = DONE_PAGE.replace(b"Signed in", b"Sign-in was not completed").replace(
    b"You can close this tab and go back to the app.", b"Go back to the app and try again.")


class YouTubeError(Exception):
    """In plain words. code: the HTTP answer (0: none came); quota: it is only today's allowance that is used up."""

    def __init__(self, text, code=0, quota=False):
        super().__init__(text)
        self.code, self.quota = code, quota


def title_with(title, ending):
    """The title with `ending` after it, within YouTube's 100 characters (the title is shortened, not the ending)."""
    title, ending = title.strip(), ending.strip()[:40]
    if not ending or title.lower().endswith(ending.lower()):
        return title[:TITLE_MAX]
    return f"{title[:TITLE_MAX - len(ending) - 1].rstrip()} {ending}"


def title_room(dual):
    """How long the title may be, so that the portrait stream's ending still fits."""
    return TITLE_MAX - len(PORTRAIT_END) - 1 if dual else TITLE_MAX


def clean(text):
    """YouTube refuses < and > in titles, descriptions and tags."""
    return text.replace("<", "").replace(">", "")


def tags_from(text):
    """'gta 6, #gaming' -> (['gta 6', 'gaming'], characters used by YouTube's counting). Without doubles, and only as
    many as fit in YouTube's 500 characters."""
    tags, used = [], 0
    for t in clean(text).replace("\n", ",").split(","):
        t = " ".join(t.replace('"', "").split()).lstrip("#").strip()[:100]
        if len(t) < 2 or t.lower() in (x.lower() for x in tags):
            continue
        n = len(t) + (2 if " " in t else 0) + (1 if tags else 0)      # a tag with a space is counted with its quotes
        if used + n > TAGS_MAX:
            break
        tags.append(t)
        used += n
    return tags, used


BUILT_IN_FILE = "oauth_client.json"     # CaptureStream's own Desktop-app client, added by the release build


@functools.lru_cache(maxsize=1)
def builtin_client():
    """(client_id, client_secret) of CaptureStream's own client, or ('', '') when this build has none.

    Google treats the secret of a desktop client as public (it cannot be kept secret inside an app);
    PKCE protects the sign-in. The file stays out of git only so forks do not use this project's quota.
    """
    for folder in (getattr(sys, "_MEIPASS", ""), os.path.dirname(os.path.abspath(__file__))):
        path = os.path.join(folder, BUILT_IN_FILE) if folder else ""
        if path and os.path.isfile(path):
            try:
                return read_client_file(path)
            except (OSError, ValueError, YouTubeError):
                return "", ""
    return "", ""


def read_client_file(path):
    """(client_id, client_secret) from the JSON file Google Cloud Console gives for a 'Desktop app' client."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    block = data.get("installed") or data.get("web") or data
    cid, sec = block.get("client_id", ""), block.get("client_secret", "")
    if not cid:
        raise YouTubeError("That file has no client_id. Download the OAuth client JSON for a 'Desktop app'.")
    return cid, sec


def _friendly(code, body):
    try:
        err = json.loads(body).get("error", {})
        if isinstance(err, str):
            return f"{err}: {json.loads(body).get('error_description', '')}".strip(": ")
        reason = (err.get("errors") or [{}])[0].get("reason", "")
        msg = err.get("message", "")
    except Exception:
        return f"YouTube answered with error {code}."
    hints = {"liveStreamingNotEnabled": "Live streaming is not enabled on this channel yet. Enable it at "
                                        "youtube.com/features (the first activation takes about 24 hours).",
             "quotaExceeded": "Today's YouTube API allowance is used up; it resets at midnight Pacific time. "
                              "You can still go live with a stream key.",
             "insufficientLivePermissions": "This channel is not allowed to live stream.",
             "accessNotConfigured": "The YouTube Data API v3 is not enabled in the Google Cloud project.",
             "forbidden": msg or "YouTube refused this (the channel may need phone verification for it).",
             "invalidScheduledStartTime": "The start time must be in the future.",
             "liveBroadcastNotFound": "That stream no longer exists on YouTube."}
    return hints.get(reason) or msg or f"YouTube answered with error {code}."


def pkce():
    """(verifier, challenge) that tie a sign-in answer to this program."""
    verifier = secrets.token_urlsafe(64)
    return verifier, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


class _Answers(HTTPServer):
    allow_reuse_address = False              # on Windows that would let another program listen on the same port


def browser_answer(open_url, page, cancel, port=0, timeout=240):
    """Open a sign-in page in the browser and wait for its answer, which comes to this PC only. Blocks.
    page(redirect address, state) gives the page's address. Returns (code, redirect address)."""
    state, answer = secrets.token_urlsafe(24), {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            ok = q.get("state", [""])[0] == state and "code" in q
            if ok or "error" in q:
                answer.update(code=q.get("code", [""])[0] if ok else "", error=q.get("error", [""])[0])
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(DONE_PAGE if ok else FAIL_PAGE)

        def log_message(self, *a):
            pass

    try:
        server = _Answers(("127.0.0.1", port), Handler)
    except OSError:
        raise YouTubeError(f"Another program uses port {port}, which the sign-in needs. Close it and try again.") from None
    server.timeout = 0.5
    redirect = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        open_url(page(redirect, state))
        end = time.time() + timeout
        while not answer and time.time() < end and not cancel.is_set():
            server.handle_request()
    finally:
        server.server_close()
    if cancel.is_set():
        raise YouTubeError("Sign-in cancelled.")
    if not answer:
        raise YouTubeError("Sign-in timed out. Try again and finish it in the browser.")
    if not answer.get("code"):
        raise YouTubeError("Sign-in was refused in the browser." if answer.get("error") == "access_denied"
                           else f"Sign-in failed: {answer.get('error') or 'no code returned'}")
    return answer["code"], redirect


class YouTube:
    def __init__(self, client_id="", client_secret="", refresh_token="", on_refresh_token=None):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.on_refresh_token = on_refresh_token      # called with the new token ('' on sign-out) to store it
        self._access = ""
        self._expires = 0.0
        self._cancel = threading.Event()

    @property
    def ready(self):
        return bool(self.client_id)

    @property
    def signed_in(self):
        return bool(self.client_id and self.refresh_token)

    # ------------------------------------------------ HTTP
    def _post_form(self, url, fields):
        req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(),
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise YouTubeError(_friendly(e.code, e.read())) from None
        except OSError as e:
            raise YouTubeError(f"No connection to Google: {e}") from None

    def _token(self):
        if self._access and time.time() < self._expires - 60:
            return self._access
        if not self.signed_in:
            raise YouTubeError("Not signed in to YouTube.")
        try:
            got = self._post_form(TOKEN_URL, {"client_id": self.client_id, "client_secret": self.client_secret,
                                              "refresh_token": self.refresh_token, "grant_type": "refresh_token"})
        except YouTubeError as e:
            if "invalid_grant" in str(e):       # access was revoked or expired: sign in again
                self._forget()
                raise YouTubeError("The YouTube sign-in is no longer valid. Sign in again.") from None
            raise
        self._access = got.get("access_token", "")
        self._expires = time.time() + float(got.get("expires_in", 3600))
        return self._access

    def _call(self, method, path, params=None, body=None):
        url = f"{API_URL}/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read()
            raise YouTubeError(_friendly(e.code, raw), e.code, b"quotaExceeded" in raw or b"rateLimit" in raw) from None
        except OSError as e:
            raise YouTubeError(f"No connection to YouTube: {e}") from None

    # ------------------------------------------------ sign in / out
    def sign_in(self, open_url, timeout=240):
        """Open Google's sign-in page in the browser and wait for the answer. Blocks: call from a thread."""
        if not self.ready:
            raise YouTubeError("This build has no Google sign-in: use your own Google project (see README).")
        self._cancel.clear()
        verifier, challenge = pkce()
        code, redirect = browser_answer(open_url, lambda redirect, state: AUTH_URL + "?" + urllib.parse.urlencode({
            "client_id": self.client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            "access_type": "offline", "prompt": "consent"}), self._cancel, timeout=timeout)
        got = self._post_form(TOKEN_URL, {"client_id": self.client_id, "client_secret": self.client_secret,
                                          "code": code, "code_verifier": verifier,
                                          "grant_type": "authorization_code", "redirect_uri": redirect})
        if not got.get("refresh_token"):
            raise YouTubeError("Google did not return a lasting sign-in. Try again.")
        self.refresh_token = got["refresh_token"]
        self._access = got.get("access_token", "")
        self._expires = time.time() + float(got.get("expires_in", 3600))
        if self.on_refresh_token:
            self.on_refresh_token(self.refresh_token)
        return self.channel_name()

    def cancel_sign_in(self):
        self._cancel.set()

    def _forget(self):
        self.refresh_token = ""
        self._access = ""
        if self.on_refresh_token:
            self.on_refresh_token("")

    def sign_out(self):
        """Revoke this app's access at Google and forget the token."""
        token = self.refresh_token
        self._forget()
        if token:
            try:
                self._post_form(REVOKE_URL, {"token": token})
            except YouTubeError:
                pass            # already invalid or offline: it is forgotten locally either way

    # ------------------------------------------------ channel / broadcast
    def channel_name(self):
        items = self._call("GET", "channels", {"part": "snippet", "mine": "true"}).get("items", [])
        if not items:
            raise YouTubeError("This Google account has no YouTube channel.")
        return items[0]["snippet"]["title"]

    def _stream(self, name=STREAM_TITLE):
        """The reusable ingest point of that name this app keeps on the channel (created the first time)."""
        got = self._call("GET", "liveStreams", {"part": "id,snippet,cdn", "mine": "true", "maxResults": 50})
        for s in got.get("items", []):
            if s.get("snippet", {}).get("title") == name and s.get("cdn", {}).get("ingestionInfo"):
                return s
        return self._call("POST", "liveStreams", {"part": "snippet,cdn,contentDetails"}, {
            "snippet": {"title": name},
            "cdn": {"ingestionType": "rtmp", "resolution": "variable", "frameRate": "variable"},
            "contentDetails": {"isReusable": True}})

    def create_broadcast(self, title, privacy="private", description="", details=None, start=None, bind=True,
                         stream=STREAM_TITLE):
        """New live broadcast with the given visibility, ready to receive the stream.

        It goes live by itself when the stream arrives and ends by itself when the stream stops.
        details: {'kids' bool, 'latency' normal/low/ultraLow, 'dvr' bool, 'record' bool, 'thumbnail' path, 'playlist' id,
        'ads' one of ADS, 'end' a datetime} and everything update_video takes. All of them are optional.
        start: a datetime to schedule it for later (None = now). bind=False only plans it.
        stream: the ingest point to use; two broadcasts at the same time need one each.
        Returns {'id', 'stream_id', 'url' (address + key to send to), 'watch', 'privacy', 'title',
        'warnings' (extras YouTube refused; the broadcast itself exists)}.
        """
        if privacy not in PRIVACY:
            raise YouTubeError("Visibility must be private, unlisted or public.")
        d = details or {}
        latency = d.get("latency", "normal")
        if latency not in LATENCY:
            latency = "normal"
        when = (start or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        title = clean(title or "Live stream")[:TITLE_MAX]
        snippet = {"title": title, "description": clean(description)[:DESC_MAX], "scheduledStartTime": when}
        if d.get("end"):
            snippet["scheduledEndTime"] = d["end"].astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        b = self._call("POST", "liveBroadcasts", {"part": "snippet,status,contentDetails"}, {
            "snippet": snippet,
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(d.get("kids", False))},
            "contentDetails": {"enableAutoStart": True, "enableAutoStop": True,
                               "enableDvr": bool(d.get("dvr", True)),
                               "recordFromStart": bool(d.get("record", True)),
                               "latencyPreference": latency, "monitorStream": {"enableMonitorStream": False}}})
        warnings = []
        if d.get("category"):
            warnings += self.update_video(b["id"], title, description, d, privacy)
        for name, key, fn in (("Thumbnail", "thumbnail", self.set_thumbnail), ("Playlist", "playlist", self.add_to_playlist),
                              ("Ads", "ads", self.set_ads)):
            if d.get(key):
                try:
                    fn(b["id"], d[key])
                except YouTubeError as e:
                    warnings.append(f"{name} not set: {e}")
        out = {"id": b["id"], "stream_id": "", "url": "", "watch": f"https://www.youtube.com/watch?v={b['id']}",
               "privacy": b.get("status", {}).get("privacyStatus", privacy), "title": title, "warnings": warnings,
               "playlist": d.get("playlist", "")}
        if bind:
            out.update(self._bind(b["id"], stream))
        return out

    def _bind(self, broadcast_id, stream=STREAM_TITLE):
        """Connect this app's ingest point to a broadcast; returns where to send the stream."""
        s = self._stream(stream)
        self._call("POST", "liveBroadcasts/bind", {"id": broadcast_id, "streamId": s["id"],
                                                   "part": "id,contentDetails"})
        info = s["cdn"]["ingestionInfo"]
        base = info.get("rtmpsIngestionAddress") or info["ingestionAddress"]
        return {"stream_id": s["id"], "url": f"{base.rstrip('/')}/{info['streamName']}"}

    def use_broadcast(self, broadcast_id, stream=STREAM_TITLE):
        """Get a scheduled broadcast ready to receive the stream now. Same result as create_broadcast."""
        items = self._call("GET", "liveBroadcasts", {"part": "snippet,status", "id": broadcast_id}).get("items", [])
        if not items:
            raise YouTubeError("That scheduled stream no longer exists on YouTube.")
        b = items[0]
        if b["status"].get("lifeCycleStatus") in ("complete", "revoked"):
            raise YouTubeError("That scheduled stream has already ended.")
        out = {"id": b["id"], "watch": f"https://www.youtube.com/watch?v={b['id']}",
               "privacy": b["status"].get("privacyStatus", "private"), "title": b["snippet"].get("title", ""),
               "warnings": []}
        out.update(self._bind(b["id"], stream))
        return out

    def upcoming(self):
        """Scheduled broadcasts that have not started: [{'id', 'title', 'start' (datetime or None), 'privacy'}]."""
        got = self._call("GET", "liveBroadcasts", {"part": "snippet,status", "broadcastStatus": "upcoming",
                                                   "broadcastType": "all", "maxResults": 25})
        out = []
        for b in got.get("items", []):
            when = None
            try:
                when = datetime.fromisoformat(b["snippet"].get("scheduledStartTime", "").replace("Z", "+00:00"))
            except ValueError:
                pass
            out.append({"id": b["id"], "title": b["snippet"].get("title", ""), "start": when,
                        "privacy": b.get("status", {}).get("privacyStatus", "")})
        out.sort(key=lambda x: x["start"] or datetime.max.replace(tzinfo=timezone.utc))
        return out

    def delete_broadcast(self, broadcast_id):
        self._call("DELETE", "liveBroadcasts", {"id": broadcast_id})

    def update_video(self, broadcast_id, title, description, details, privacy):
        """Send everything YouTube keeps about the video itself (also while live); returns what it refused, in words.

        details: 'category', 'kids', 'tags' list, 'title_lang', 'audio_lang', 'license' youtube/creativeCommon, 'embed',
        'likes' (show their number), 'altered' (realistic AI-made or altered content), 'paid' (paid promotion),
        'brand' (@handle of the paying channel), 'date' YYYY-MM-DD, 'texts' {language: [title, description]}.
        YouTube resets what is left out of a part, so each part is always sent whole.
        """
        d = details
        snippet = {"title": clean(title or "Live stream")[:TITLE_MAX], "description": clean(description)[:DESC_MAX],
                   "categoryId": str(d.get("category") or "20"), "tags": list(d.get("tags") or [])}
        if d.get("title_lang"):
            snippet["defaultLanguage"] = d["title_lang"]
        if d.get("audio_lang"):
            snippet["defaultAudioLanguage"] = d["audio_lang"]
        parts = [("Details", {"snippet": snippet, "status": {
            "privacyStatus": privacy, "selfDeclaredMadeForKids": bool(d.get("kids")), "license": d.get("license") or "youtube",
            "embeddable": bool(d.get("embed", True)), "publicStatsViewable": bool(d.get("likes", True)),
            "containsSyntheticMedia": bool(d.get("altered"))}})]
        parts.append(("Paid promotion", {"paidProductPlacementDetails": {"hasPaidProductPlacement": bool(d.get("paid"))}}))
        if d.get("paid") and d.get("brand"):
            parts.append(("Brand", {"brandPartner": {"channelHandle": d["brand"]}}))
        if d.get("date"):
            parts.append(("Recording date", {"recordingDetails": {"recordingDate": f"{d['date']}T00:00:00Z"}}))
        texts = {k: v for k, v in (d.get("texts") or {}).items() if k != d.get("title_lang") and v[0].strip()}
        if texts and d.get("title_lang"):
            parts.append(("Translations", {"localizations": {k: {"title": clean(v[0])[:TITLE_MAX], "description":
                                                                 clean(v[1])[:DESC_MAX]} for k, v in texts.items()}}))

        def put(body):
            self._call("PUT", "videos", {"part": ",".join(body)}, {"id": broadcast_id, **body})
        try:
            put({k: v for _n, body in parts for k, v in body.items()})      # all in one request, as a rule
            return []
        except YouTubeError as e:
            if e.quota or e.code not in (400, 403):
                return [f"Details not set: {e}"]
        warnings = []
        for name, body in parts:             # one part is refused: the others must still get there
            try:
                put(body)
            except YouTubeError as e:
                warnings.append(f"{name} not set: {e}")
        return warnings

    def playlists(self):
        """The channel's playlists: [(id, title)]."""
        got = self._call("GET", "playlists", {"part": "snippet", "mine": "true", "maxResults": 50})
        return [(p["id"], p["snippet"].get("title", "")) for p in got.get("items", [])]

    def add_to_playlist(self, broadcast_id, playlist):
        self._call("POST", "playlistItems", {"part": "snippet"}, {"snippet": {
            "playlistId": playlist, "resourceId": {"kind": "youtube#video", "videoId": broadcast_id}}})

    def set_dvr(self, broadcast_id, on):
        """Whether viewers can rewind; the only viewing option that can change while live."""
        self._call("PUT", "liveBroadcasts", {"part": "contentDetails"}, {"id": broadcast_id, "contentDetails": {
            "enableDvr": bool(on), "monitorStream": {"enableMonitorStream": False}}})

    # ------------------------------------------------ ads (channels in the YouTube Partner Program only)
    def can_show_ads(self):
        """True or False as YouTube says it for the channel's streams; None while the channel has no stream to ask about."""
        try:
            got = self._call("GET", "liveBroadcasts", {"part": "id,monetizationDetails", "mine": "true",
                                                       "broadcastType": "all", "maxResults": 10}).get("items", [])
        except YouTubeError as e:
            if e.code in (400, 403) and not e.quota:
                return False
            raise
        if not got:
            return None
        return any(b.get("monetizationDetails", {}).get("eligibleForAdsMonetization") is True for b in got)

    def set_ads(self, broadcast_id, mode):
        """mode: off, manual (only when asked for), low / medium / high (YouTube places them), or minutes between breaks."""
        if mode == "off":
            m = {"adsMonetizationStatus": "off"}
        elif mode == "manual":
            m = {"adsMonetizationStatus": "on", "cuepointSchedule": {"enabled": False}}
        elif mode in ("low", "medium", "high"):
            m = {"adsMonetizationStatus": "on", "cuepointSchedule": {"enabled": True, "ytOptimizedCuepointConfig": mode}}
        elif str(mode).isdigit() and 6 <= int(mode) <= 60:
            m = {"adsMonetizationStatus": "on", "cuepointSchedule": {"enabled": True, "creatorCuepointConfig": {
                "scheduleStrategy": "concurrent", "repeatIntervalSecs": int(mode) // 6 * 360}}}
        else:
            return
        self._call("PUT", "liveBroadcasts", {"part": "monetizationDetails"}, {"id": broadcast_id, "monetizationDetails": m})

    def ad_break(self, broadcast_id):
        """An ad break for the viewers now; YouTube chooses its length."""
        self._call("POST", "liveBroadcasts/cuepoint", {"id": broadcast_id}, {"cueType": "cueTypeAd"})

    def pause_ads(self, broadcast_id):
        """No automatic ads for the next 10 minutes, the longest YouTube allows."""
        until = (datetime.now(timezone.utc) + timedelta(seconds=595)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._call("PUT", "liveBroadcasts", {"part": "monetizationDetails"},
                   {"id": broadcast_id, "monetizationDetails": {"cuepointSchedule": {"pauseAdsUntil": until}}})

    def set_thumbnail(self, broadcast_id, path):
        """Upload a JPG or PNG (2 MB at most) as the thumbnail."""
        kind = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(os.path.splitext(path)[1].lower())
        if kind is None:
            raise YouTubeError("The thumbnail must be a JPG or PNG file.")
        try:
            with open(path, "rb") as f:
                data = f.read(THUMB_MAX + 1)
        except OSError as e:
            raise YouTubeError(f"Could not read the thumbnail file: {e}") from None
        if len(data) > THUMB_MAX:
            raise YouTubeError("The thumbnail file is larger than 2 MB.")
        req = urllib.request.Request(
            f"{UPLOAD_URL}/thumbnails/set?" + urllib.parse.urlencode({"videoId": broadcast_id, "uploadType": "media"}),
            data=data, method="POST", headers={"Authorization": f"Bearer {self._token()}", "Content-Type": kind})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                r.read()
        except urllib.error.HTTPError as e:
            raise YouTubeError(_friendly(e.code, e.read())) from None
        except OSError as e:
            raise YouTubeError(f"No connection to YouTube: {e}") from None

    def set_privacy(self, broadcast_id, privacy):
        """Change who can see a broadcast (also while it is live) and nothing else."""
        if privacy not in PRIVACY:
            raise YouTubeError("Visibility must be private, unlisted or public.")
        got = self._call("GET", "videos", {"part": "status", "id": broadcast_id}).get("items", [])
        if not got:
            raise YouTubeError("That stream no longer exists on YouTube.")
        now = got[0].get("status", {})       # YouTube resets what is left out, so what is there goes back with it
        body = {k: now[k] for k in ("license", "embeddable", "publicStatsViewable", "selfDeclaredMadeForKids",
                                    "containsSyntheticMedia") if k in now}
        got = self._call("PUT", "videos", {"part": "status"}, {"id": broadcast_id, "status": {**body, "privacyStatus": privacy}})
        return got.get("status", {}).get("privacyStatus", privacy)

    def info(self, broadcast_id, stream_id=""):
        """{'life', 'privacy', 'health', 'viewers'} as YouTube sees the broadcast right now."""
        out = {"life": "", "privacy": "", "health": "", "viewers": None}
        b = self._call("GET", "liveBroadcasts", {"part": "status", "id": broadcast_id}).get("items", [])
        if b:
            out["life"] = b[0]["status"].get("lifeCycleStatus", "")
            out["privacy"] = b[0]["status"].get("privacyStatus", "")
        if stream_id:
            s = self._call("GET", "liveStreams", {"part": "status", "id": stream_id}).get("items", [])
            if s:
                st = s[0].get("status", {})
                out["health"] = st.get("healthStatus", {}).get("status", "") if st.get("streamStatus") == "active" \
                    else st.get("streamStatus", "")
        v = self._call("GET", "videos", {"part": "liveStreamingDetails", "id": broadcast_id}).get("items", [])
        if v:
            n = v[0].get("liveStreamingDetails", {}).get("concurrentViewers")
            out["viewers"] = int(n) if n is not None else None
        return out

    def viewers(self, broadcast_id):
        """How many are watching a live broadcast now, or None."""
        v = self._call("GET", "videos", {"part": "liveStreamingDetails", "id": broadcast_id}).get("items", [])
        n = v[0].get("liveStreamingDetails", {}).get("concurrentViewers") if v else None
        return int(n) if n is not None else None

    def end_broadcast(self, broadcast_id):
        """Mark the broadcast finished (it also ends by itself shortly after the stream stops)."""
        try:
            self._call("POST", "liveBroadcasts/transition",
                       {"broadcastStatus": "complete", "id": broadcast_id, "part": "status"})
        except YouTubeError:
            pass                # it never went live, or already ended
