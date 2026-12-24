# SPDX-License-Identifier: GPL-3.0-only
"""Kick: where to send the stream, and the optional sign-in that fills that in and sets title, category and tags.

Kick's token requests need the app's client secret, also with PKCE, and Kick has no kind of app for programs people
install (docs.kick.com, December 2026). A secret inside this open program would not be one, so each user makes their
own Kick app once; its ID and secret are kept encrypted on their PC (secret_store). Without it, the server address and
stream key from Kick's dashboard do the same job.
"""
import base64
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlsplit

from version import VERSION
from youtube_api import YouTubeError, browser_answer, pkce

AUTH_URL = "https://id.kick.com/oauth/authorize"
TOKEN_URL = "https://id.kick.com/oauth/token"
REVOKE_URL = "https://id.kick.com/oauth/revoke"
API_URL = "https://api.kick.com/public"
SETUP_URL = "https://docs.kick.com/getting-started/kick-apps-setup"
DASHBOARD_URL = "https://dashboard.kick.com/stream"
SCOPES = "channel:read channel:write streamkey:read"
PORT = 47825                                   # Kick wants the exact address, so it cannot be any free port
REDIRECT = f"http://localhost:{PORT}/callback"
# what Kick accepts (help.kick.com): H.264, constant bitrate, up to 1920x1080 at 60 fps and 8,000 kbps
MAX_SIZE, MAX_FPS, MAX_KBPS, MAX_TAGS = (1920, 1080), 60, 8000, 10


def ingest(server, key):
    """The address to send to, from the server URL and stream key as Kick's dashboard shows them."""
    server, key = server.strip(), key.strip()
    if "://" not in server:
        server = "rtmps://" + server
    p = urlsplit(server)
    try:
        port = p.port
    except ValueError:
        port = -1
    if p.scheme not in ("rtmp", "rtmps") or not p.hostname or port == -1:
        raise YouTubeError("The Kick server URL is not right. Copy it from Kick's dashboard: Channel → Stream URL and Key. It "
                           "starts with rtmps://")
    if not key or any(c.isspace() for c in key):
        raise YouTubeError("The Kick stream key is not right. Copy it from Kick's dashboard: Channel → Stream URL and Key.")
    return f"{p.scheme}://{p.hostname}:{port or (443 if p.scheme == 'rtmps' else 1935)}{p.path.rstrip('/') or '/app'}/{key}"


def tag_list(text):
    """Up to 10 tags from "a, b, c"."""
    return list(dict.fromkeys(t.strip().lstrip("#") for t in text.split(",") if t.strip(" #")))[:MAX_TAGS]


class Kick:
    def __init__(self, client_id="", client_secret="", refresh_token="", on_refresh_token=None):
        self.client_id, self.client_secret, self.refresh_token = client_id, client_secret, refresh_token
        self.on_refresh_token = on_refresh_token      # called with every new token ('' on sign-out) to store it
        self._access, self._expires = "", 0.0
        self._cancel = threading.Event()
        self._lock = threading.Lock()                 # a refresh token may work only once: one refresh at a time

    @property
    def ready(self):
        return bool(self.client_id and self.client_secret)

    @property
    def signed_in(self):
        return bool(self.ready and self.refresh_token)

    # ------------------------------------------------ HTTP
    def _send(self, req):
        req.add_header("User-Agent", f"CaptureStream/{VERSION}")      # Kick turns Python's default name away
        req.add_header("Accept", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                d = json.loads(raw)
                why = str(d.get("error") or d.get("message") or "")
            except (ValueError, AttributeError):
                why = ""
            text = {401: "Kick did not accept the sign-in", 403: "Kick refused this", 429: "Too many requests to Kick: wait a minute"
                    }.get(e.code, f"Kick answered with error {e.code}")
            raise YouTubeError(f"{text}{f' ({why[:120]})' if why else ''}.", e.code) from None
        except OSError as e:
            raise YouTubeError(f"No connection to Kick: {e}") from None
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise YouTubeError("Kick sent an answer this app does not understand.") from None

    def _get_token(self, fields):
        got = self._send(urllib.request.Request(TOKEN_URL, data=urllib.parse.urlencode(
            {"client_id": self.client_id, "client_secret": self.client_secret, **fields}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"}))
        if not got.get("access_token"):
            raise YouTubeError("Kick did not return a sign-in. Try again.")
        self._access = got["access_token"]
        try:
            self._expires = time.time() + float(got.get("expires_in"))
        except (TypeError, ValueError):
            self._expires = time.time() + 1800
        if got.get("refresh_token"):
            self._keep(got["refresh_token"])

    def _keep(self, token):
        self.refresh_token = token
        if self.on_refresh_token:
            self.on_refresh_token(token)

    def _token(self):
        with self._lock:
            if not self._access or time.time() > self._expires - 60:
                if not self.signed_in:
                    raise YouTubeError("Not signed in to Kick.")
                try:
                    self._get_token({"grant_type": "refresh_token", "refresh_token": self.refresh_token})
                except YouTubeError as e:
                    if "invalid_grant" not in str(e):
                        raise
                    self._forget()
                    raise YouTubeError("The Kick sign-in is no longer valid. Sign in again.") from None
            return self._access

    def _call(self, method, path, params=None, body=None):
        url = f"{API_URL}/{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
        return self._send(urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                                 headers={"Authorization": f"Bearer {self._token()}",
                                                          "Content-Type": "application/json"}))

    # ------------------------------------------------ sign in / out
    def sign_in(self, open_url):
        """Kick's sign-in page in the browser. Blocks: call from a thread. Returns the channel's name."""
        self._cancel.clear()
        verifier, challenge = pkce()
        code = browser_answer(open_url, lambda redirect, state: AUTH_URL + "?" + urllib.parse.urlencode({
            "client_id": self.client_id, "redirect_uri": REDIRECT, "response_type": "code", "scope": SCOPES, "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256"}), self._cancel, PORT)[0]
        with self._lock:
            self._get_token({"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "code_verifier": verifier})
        if not self.refresh_token:
            raise YouTubeError("Kick did not return a lasting sign-in. Try again.")
        return self.channel()["name"]

    def cancel_sign_in(self):
        self._cancel.set()

    def _forget(self):
        self._access = ""
        self._keep("")

    def sign_out(self):
        """Forget the sign-in and end this app's access at Kick."""
        token = self.refresh_token
        who = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        self._forget()
        if token:
            try:
                self._send(urllib.request.Request(REVOKE_URL, data=urllib.parse.urlencode(
                    {"token": token, "token_type_hint": "refresh_token"}).encode(), headers={
                        "Content-Type": "application/x-www-form-urlencoded", "Authorization": f"Basic {who}"}))
            except YouTubeError:
                pass                         # offline or already ended: it is forgotten here either way

    # ------------------------------------------------ channel
    def channel(self):
        """The signed-in user's channel: name, title, category (id, name), url, key, live, viewers."""
        items = self._call("GET", "v1/channels").get("data") or []
        if not items:
            raise YouTubeError("Kick shows no channel for this account.")
        c = items[0]
        s, cat = c.get("stream") or {}, c.get("category") or {}
        return dict(name=c.get("slug", ""), title=c.get("stream_title", ""), category=(cat.get("id") or 0, cat.get("name", "")),
                    url=s.get("url") or "", key=s.get("key") or "", live=bool(s.get("is_live")), viewers=s.get("viewer_count"))

    def set_details(self, title="", category=0, tags=()):
        """Title, category and tags of the channel. What is empty stays as it is on Kick."""
        body = {k: v for k, v in (("stream_title", title), ("category_id", int(category or 0)), ("custom_tags", list(tags))) if v}
        if body:
            self._call("PATCH", "v1/channels", body=body)

    def categories(self, text):
        """[(id, name)] of the categories that match."""
        got = []
        try:
            got = self._call("GET", "v2/categories", {"name": text, "limit": 25}).get("data") or []
        except YouTubeError as e:
            if e.code not in (400, 404):
                raise
        if not got:                          # the older search also finds parts of a name
            got = self._call("GET", "v1/categories", {"q": text}).get("data") or []
        return [(c["id"], c["name"]) for c in got[:25] if c.get("id") and c.get("name")]
