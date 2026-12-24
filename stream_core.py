# SPDX-License-Identifier: GPL-3.0-only
"""The live stream's engine room. Runs in its own process, away from the app's window.

Why a process of its own: Python runs one thread at a time per process. While the window draws or copies a
frame, nothing else in that process can run, and a thread feeding the encoder there falls behind and has to
repeat and skip frames. Here nothing competes with it.

    app:  capture frame --copy--> shared memory          capture sound --> message
    here: shared memory --> paced writer --> FFmpeg (one encode) --+--> server (through an upload queue)
                                                                   +--> recorder

No Qt in this file: it must start fast and stay small.
"""
import os
import re
import select
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from multiprocessing import shared_memory
from multiprocessing.connection import Client
from urllib.parse import urlsplit

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
ABOVE_NORMAL = 0x00008000 if os.name == "nt" else 0
DELAY = 0.2             # s of timing buffer: frames that arrive late still get their own place
UPLOAD_PACKETS = 2400   # about 20 s of encoded stream may wait for the network before frames are dropped

# (encoder, preset) in order of preference: best picture first. H.265 first because it needs about a
# third less bitrate than H.264 for the same picture, and older GPUs encode it faster than H.264.
CANDIDATES = [("hevc_amf", "quality"), ("hevc_nvenc", "quality"), ("hevc_qsv", "quality"),
              ("hevc_amf", "balanced"), ("hevc_nvenc", "balanced"), ("hevc_qsv", "balanced"),
              ("hevc_amf", "speed"), ("hevc_nvenc", "speed"), ("hevc_qsv", "speed"),
              ("h264_amf", "quality"), ("h264_nvenc", "quality"), ("h264_qsv", "quality"),
              ("h264_amf", "balanced"), ("h264_nvenc", "balanced"), ("h264_qsv", "balanced"),
              ("h264_amf", "speed"), ("h264_nvenc", "speed"), ("h264_qsv", "speed"),
              ("libx264", "speed")]
ENCODER_LABEL = {"hevc_amf": "H.265 · AMD GPU", "hevc_nvenc": "H.265 · NVIDIA GPU", "hevc_qsv": "H.265 · Intel GPU",
                 "h264_amf": "H.264 · AMD GPU", "h264_nvenc": "H.264 · NVIDIA GPU", "h264_qsv": "H.264 · Intel GPU",
                 "libx264": "H.264 · CPU"}


def find_ffmpeg():
    """ffmpeg.exe beside the app, in an 'ffmpeg' folder beside it, or on PATH. None if missing."""
    here = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
    for p in (os.path.join(here, "ffmpeg.exe"), os.path.join(here, "ffmpeg", "ffmpeg.exe"),
              os.path.join(here, "ffmpeg", "bin", "ffmpeg.exe")):
        if os.path.isfile(p):
            return p
    return shutil.which("ffmpeg")


def mask(text, secret):
    """Never show the stream key (logs, errors, tooltips)."""
    return text.replace(secret, "****") if secret else text


def fps_text(fps):
    """29.97 / 59.94 as exact fractions, whole rates as they are."""
    for whole in (24, 30, 60, 120):
        if abs(fps - whole * 1000 / 1001) < 0.02:
            return f"{whole * 1000}/1001"
    return f"{fps:g}"


def encoder_args(encoder, preset, kbps, fps, rc="cbr"):
    """FFmpeg output options for a live stream with a key frame every 2 seconds. Limits as in OBS Studio.

    rc "cbr": the same amount of data every second (a 1 s buffer; AMD fills quiet pictures up with padding).
    rc "vbr": quiet pictures use less, busy ones up to 1.5x kbps (a buffer of 1.5 x kbps)."""
    vbr = rc == "vbr"
    gop = str(max(2, int(round(fps * 2))))
    peak = kbps * 3 // 2 if vbr else kbps
    rate = ["-b:v", f"{kbps}k", "-maxrate", f"{peak}k", "-bufsize", f"{peak}k", "-g", gop]
    if encoder.endswith("_amf"):
        a = ["-c:v", encoder, "-usage", "transcoding", "-quality", preset, "-rc", "vbr_peak" if vbr else "cbr",
             "-enforce_hrd", "1", "-filler_data", "0" if vbr else "1", "-vbaq", "1"]
        if encoder == "h264_amf":
            a += ["-profile:v", "high"]
        return a + rate + ["-pix_fmt", "nv12"]
    if encoder.endswith("_nvenc"):
        p = {"quality": "p6", "balanced": "p5", "speed": "p3"}[preset]
        return ["-c:v", encoder, "-preset", p, "-tune", "hq", "-rc", "vbr" if vbr else "cbr"] + rate + ["-pix_fmt", "nv12"]
    if encoder.endswith("_qsv"):             # constant when maxrate equals the bitrate, else variable
        p = {"quality": "slow", "balanced": "medium", "speed": "fast"}[preset]
        return ["-c:v", encoder, "-preset", p] + rate + ["-pix_fmt", "nv12"]
    p = {"quality": "faster", "balanced": "veryfast", "speed": "veryfast"}[preset]
    return ["-c:v", "libx264", "-preset", p, "-profile:v", "high", "-x264-params",
            "nal-hrd=vbr" if vbr else "nal-hrd=cbr"] + rate + ["-pix_fmt", "yuv420p"]


def gpu_args(encoder, gpu):
    """FFmpeg options that put the encoder on one graphics card. gpu: gpus.list_gpus() index; None: the first
    card of Windows' list, which is not always the fastest."""
    if gpu is None or encoder == "libx264":
        return []
    a = ["-init_hw_device", f"d3d11va=card:{gpu}"]
    return a + ["-init_hw_device", "qsv=intel@card"] if encoder.endswith("_qsv") else a


def measure_encoder(ffmpeg, encoder, preset, width, height, fps, kbps=12000, seconds=4, gpu=None, also=None):
    """Encode a moving test picture as fast as possible; returns frames per second (0 if it failed).
    also: [(width, height, fps, encoder)] of the streams encoded at the same time; encoder "" means the same one."""
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1",
           *gpu_args(encoder, gpu), "-f", "lavfi", "-i",
           f"testsrc2=s={width}x{height}:r={fps_text(fps)},format=nv12", "-t", str(seconds)]
    cmd += encoder_args(encoder, preset, kbps, fps) + ["-f", "null", "-"]
    if also:
        at = cmd.index("-t")
        inputs, outputs = [], []
        for i, (aw, ah, afps, enc) in enumerate(also, start=1):
            inputs += ["-f", "lavfi", "-i", f"testsrc2=s={aw}x{ah}:r={fps_text(afps)},format=nv12"]
            outputs += ["-map", f"{i}:v", "-t", str(seconds)] + encoder_args(enc or encoder, preset, kbps, afps) + ["-f", "null", "-"]
        cmd = cmd[:at] + inputs + ["-map", "0:v"] + cmd[at:] + outputs
    try:
        t = time.perf_counter()
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
        took = time.perf_counter() - t
    except Exception:
        return 0.0
    if out.returncode != 0:
        return 0.0
    frames = [int(m) for m in re.findall(r"^frame=\s*(\d+)", out.stdout, re.M)]
    return (frames[-1] / took) if frames and took > 0 else 0.0


def pick_encoder(ffmpeg, width, height, fps, headroom=1.35, progress=None, gpus=(), software=True, codec="",
                 also=None):
    """Best-quality encoder that keeps up with the frame rate on this PC, with room to spare.

    Returns (encoder, preset, measured_fps, gpu id) or None. gpus: the cards that may be used, best first
    (gpus.list_gpus); empty leaves the card to FFmpeg. software: the processor may do it if no card can.
    codec: "hevc" or "h264" for only that format; as that is the user's own choice, the fastest one that just
    keeps up is taken when none has room to spare.
    also: [(width, height, fps, format)] of the streams that have to be encoded at the same time. format "" is the
    main stream's; "h264" is H.264 on the same card.
    Each candidate is timed for a few seconds; an encoder that fails once is not tried again on that card.
    """
    tries = []
    for fmt in (codec,) if codec else ("hevc", "h264"):  # H.265 on any card before H.264
        for g in gpus or (None,):
            tries += [(e, p, g) for e, p in CANDIDATES if e.startswith(fmt) and (not g or e == f"{fmt}_{g['kind']}")]
    if software and codec != "hevc":
        tries += [(e, p, None) for e, p in CANDIDATES if e == "libx264"]
    dead, close = set(), None
    for enc, preset, g in tries:
        gid = g["id"] if g else ""
        if (enc, gid) in dead:
            continue
        if progress:
            progress(f"{ENCODER_LABEL[enc]} · {preset}" + (f" · {g['name']}" if g else ""))
        got = measure_encoder(ffmpeg, enc, preset, width, height, fps, gpu=g["index"] if g else None,
                              also=[(*a[:3], a[3] and (enc if enc == "libx264" else f"{a[3]}_{enc.split('_')[1]}")) for a in also or ()])
        if got <= 0:
            dead.add((enc, gid))
            continue
        if got >= fps * headroom:
            return enc, preset, got, gid
        if codec and got >= fps * 1.05 and (close is None or (g and got > close[2])):     # a card before the CPU
            close = enc, preset, got, gid
    return close


SHAPES = ("wide", "square", "vertical")      # 16:9 as captured, 1:1, 9:16


def layout(shape):
    """(shape, cover, back) of "vertical/75/blur": the game fills 75 % of the portrait picture's height, in its middle, with
    the blurred game (or "black") above and below. Less cover shows more of the game's width; cover 0 shows all of it.
    A plain "vertical" is filled by the game."""
    base, _, rest = (shape or "wide").partition("/")
    cover, _, back = rest.partition("/")
    return base, int(cover) if cover.isdigit() and int(cover) <= 100 else 100, "black" if back == "black" else "blur"


def crop_box(width, height, shape="wide"):
    """(w, h, x, y) of the part of the capture that is sent: all of it, or the middle square or 9:16 strip (wider when
    the game does not fill the portrait picture, see layout())."""
    shape, cover, _back = layout(shape)
    if shape == "square":
        cw = min(width, height)
    elif shape == "vertical":
        cw = width if not cover else min(width, max(2, int(round(height * 9 / 16 * 100 / cover / 2)) * 2))
    else:
        return int(width), int(height), 0, 0
    cw -= cw % 2
    return cw, int(height), (int(width) - cw) // 2 // 2 * 2, 0


def output_mode(width, height, fps, out_height=0, out_fps=0, shape="wide"):
    """(width, height, fps) the stream is sent at. 0 = same as the capture. out_height is the short side
    (1080 = 1920x1080 wide, 1080x1080 square, 1080x1920 vertical). The frame rate is never raised above the
    capture's (that would only send the same pictures twice)."""
    shape = layout(shape)[0]                         # the size is that of the whole picture, not of the game in it
    width, height = crop_box(width, height, shape)[:2]
    short = min(width, height)
    if out_height and int(out_height) != short:
        f = int(out_height) / short
        width, height = int(round(width * f / 2)) * 2, int(round(height * f / 2)) * 2
        if shape == "vertical":                      # exactly 9:16 (the strip itself is rounded to even pixels)
            width, height = int(out_height), int(round(int(out_height) * 16 / 9 / 2)) * 2
    if out_fps and float(out_fps) < fps - 0.5:
        fps = float(out_fps)
    return int(width), int(height), float(fps)


def framed(box, ow, oh, shape):
    """Filters that put the cut-out part of the game (box) into the middle of a portrait picture of ow x oh, or "" when it
    fills the picture. Only the bars above and below it are
    made, from a copy blurred at a tenth of the size: that keeps the cost low."""
    base, cover, back = layout(shape)
    gh = int(round(ow * box[1] / box[0] / 2)) * 2
    if base != "vertical" or cover == 100 or gh >= oh:
        return ""
    game, y = f"scale={ow}:{gh}:flags=lanczos", (oh - gh) // 4 * 2
    if back == "black":
        return f"format=yuv420p,{game},pad={ow}:{oh}:0:{y}:black"
    sw, w, h = max(2, int(round(box[1] * 9 / 16 / 2)) * 2), ow // 20 * 2, oh // 20 * 2
    low = oh - gh - y                                # the bars: y rows above the game, low rows below it
    a, b = (max(2, int(round(n * h / oh / 2)) * 2) for n in (y, low))
    return (f"format=yuv420p,split[fg][bk];[bk]crop='min(iw,{sw})':ih,scale={w}:{h}:flags=area,"
            f"boxblur=5:2,lutyuv=y='16+(val-16)*0.55',split[b1][b2];[b1]crop={w}:{a}:0:0,scale={ow}:{y}:flags=bilinear[up];"
            f"[b2]crop={w}:{b}:0:{h - b},scale={ow}:{low}:flags=bilinear[dn];[fg]{game}[gg];[up][gg][dn]vstack=3")


def logo_filter(logo, h, pre, post, box=None):
    """filter_complex that lays the logo (input 2) over the video (input 0), whose frames come with two more
    rows below the picture (marked()): those say for each frame whether the logo is shown. logo: path, pos,
    size (% of the height), opacity (%), ratio (width / height of the image).

    The picture is converted before it is split, so that is done once; the rest works on the logo's small area.
    settb: the image must not bring its own frame rate, or pictures are lost and doubled.
    box: crop_box() of the part that is sent (the logo is placed in that part)."""
    lh = max(16, int(h * logo["size"] / 100 / 2) * 2)
    m = max(2, int(h * 0.03))
    x = str(m) if logo["pos"] in ("tl", "bl") else f"W-w-{m}"
    y = str(m) if logo["pos"] in ("tl", "tr") else f"H-h-{m}"
    alpha = max(0.05, min(1.0, logo["opacity"] / 100))
    lw = max(2, int(logo["ratio"] * lh / 2 + 0.5) * 2)
    if box and lw > box[0] - 2 * m:                  # a wide logo in a narrow picture: as wide as fits
        lw, lh = (box[0] - 2 * m) // 2 * 2, max(2, int(lh * (box[0] - 2 * m) / lw / 2) * 2)
    cut = f"{box[0]}:{box[1]}:{box[2]}:{box[3]}" if box else f"iw:{h}:0:0"
    return (f"[0:v]{pre}format=yuv420p,split[a][b];[a]crop={cut}[bg];"
            f"[b]crop=16:2:8:{h},extractplanes=y,lut=c0='if(gt(val,128),255,0)',scale={lw}:{lh}:flags=neighbor[on];"
            f"[2:v]settb=AVTB,scale={lw}:{lh}:flags=lanczos:out_color_matrix=bt709:out_range=tv,format=yuva420p,"
            f"colorchannelmixer=aa={alpha:.2f},split[lc][la];[la]alphaextract[al];[on][al]blend=all_mode=multiply[m];"
            f"[lc][m]alphamerge[lg];[bg][lg]overlay={x}:{y}:format=yuv420{post}[vout]")


# bytes per pixel step, horizontal and vertical subsampling of each plane
PLANES = {"nv12": ((1, 1, 1), (1, 1, 2)), "yuv420p": ((1, 1, 1), (1, 2, 2), (1, 2, 2)),
          "yuyv422": ((2, 1, 1),), "uyvy422": ((2, 1, 1),), "rgba": ((4, 1, 1),)}


def marked(frame, pix, w, h, on):
    """The raw frame in pieces, with two more rows below it: the last row again (so nothing foreign mixes into
    the picture's edge), its first 32 pixels white or black for logo_filter: logo shown or not."""
    at = 0
    for i, (bpp, xd, yd) in enumerate(PLANES[pix]):
        row, size = w * bpp // xd, w * bpp // xd * (h // yd)
        yield frame[at:at + size]
        last = bytearray(frame[at + size - row:at + size])
        if not i:
            step, first = {"yuyv422": (2, 0), "uyvy422": (2, 1)}.get(pix, (1, 0))
            spots = range(first, 32 * bpp, step)
            last[first:32 * bpp:step] = (b"\xEB" if on else b"\x10") * len(spots)
        yield last * (2 // yd)
        at += size


def band(frame, pix, w, h, y0, y1):
    """Only the rows y0..y1 of a raw frame, plane after plane (even numbers only)."""
    out, at = [], 0
    for bpp, xd, yd in PLANES[pix]:
        row = w * bpp // xd
        out.append(frame[at + y0 // yd * row:at + y1 // yd * row])
        at += row * (h // yd)
    return b"".join(out)


def paste_band(dst, src, pix, w, h, x0, x1, y0, y1):
    """Copy the columns x0..x1 of a band() into the raw frame dst, at the rows the band came from."""
    at = o = 0
    for bpp, xd, yd in PLANES[pix]:
        row = w * bpp // xd
        c0, c1 = x0 * bpp // xd, x1 * bpp // xd
        for y in range(y0 // yd, y1 // yd):
            dst[at + y * row + c0:at + y * row + c1] = src[o + c0:o + c1]
            o += row
        at += row * (h // yd)


def copy_box(dst, src, pix, w, h, x0, x1, y0, y1):
    """Copy the box x0..x1, y0..y1 from one raw frame to another (even numbers only)."""
    at = 0
    for bpp, xd, yd in PLANES[pix]:
        row = w * bpp // xd
        c0, c1 = x0 * bpp // xd, x1 * bpp // xd
        for o in range(at + y0 // yd * row, at + y1 // yd * row, row):
            dst[o + c0:o + c1] = src[o + c0:o + c1]
        at += row * (h // yd)


class MediaPlayer:
    """Plays a video (picture and sound) or a music file into the stream, looping until closed. A video that
    does not loop plays once: its last picture stays, and its sound is over (music under it goes on).

    One FFmpeg decodes both, so picture and sound stay together over every loop. start_s is the place in
    the stream's own time from which it is on air: the writer and the sound sender both go by that."""

    def __init__(self, ffmpeg, spec, fmt, size, fps, audio_fmt, colour, on_fail):
        """spec: path, video (False: only sound), volume; for a video also loop, fill (cover the picture),
        overlay (image file, x, y) drawn over it, and music (file whose sound replaces the video's)."""
        self.spec = spec
        self.video = spec["video"]
        path, volume = spec["path"], spec["volume"]
        self.start_s = None
        self.closed = False
        self._size = size
        self._frames = deque()
        self._room = threading.Semaphore(30)
        self._sound = bytearray()
        self._lock = threading.Lock()
        self.has_sound = False
        self.ended = self.sound_ended = False        # all of it has been read (not: shown)
        self.last = None
        pix, w, h = fmt
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(1)
        sf, rate, ch = audio_fmt
        self._cap = rate * ch * {"s16le": 2, "s32le": 4, "f32le": 4, "u8": 1}[sf] * 2     # 2 s of sound
        self._proc = None
        # starting FFmpeg takes a moment, so not on the thread that also brings in the captured frames
        threading.Thread(target=self._play, daemon=True, args=(
            ffmpeg, path, pix, w, h, fps, sf, rate, ch, volume, *colour, on_fail)).start()

    def _play(self, ffmpeg, path, pix, w, h, fps, sf, rate, ch, volume, rng, matrix, on_fail):
        m = self.spec
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
        if self.video:
            cmd += ["-hwaccel", "d3d11va"]   # decode on the GPU; FFmpeg uses the CPU where that cannot be done
        loops = not self.video or m.get("loop", True)
        cmd += ["-stream_loop", "-1" if loops else "0", "-i", path]
        sound = 0                            # which input the sound comes from; None: the video has none
        if self.video:
            about = self._about(ffmpeg, path)
            if about and " Audio: " not in about:
                sound = None
            tag = "setparams=colorspace=bt709:range=tv," if self._hd_without_colours(about) else ""
            rgb = pix == "rgba"
            col = f"out_color_matrix={matrix}:out_range={'pc' if rgb else rng}"
            if m.get("fill"):                # a background: cover the whole picture
                fit = f"scale={w}:{h}:force_original_aspect_ratio=increase:{col},crop={w}:{h}"
            else:
                fit = f"scale={w}:{h}:force_original_aspect_ratio=decrease:{col},pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"
            graph = f"[0:v:0]{tag}fps={fps_text(fps)},{fit}"
            n = 1
            if m.get("overlay"):             # title and text, drawn by the app with see-through background
                file, x, y = m["overlay"]
                cmd += ["-i", file]
                graph += (f"[v];[{n}:v]scale={col},format={'rgba' if rgb else 'yuva420p'}[t];"
                          f"[v][t]overlay={x}:{y}:format={'rgb' if rgb else 'yuv420'}")
                n += 1
            if m.get("music"):
                cmd += ["-stream_loop", "-1", "-i", m["music"]]
                sound = n
            cmd += ["-filter_complex", f"{graph},format={pix}[out]", "-map", "[out]", "-f", "rawvideo", "pipe:1"]
        if sound is not None:                # FFmpeg refuses to start with a sound output that stays empty
            cmd += ["-map", f"{sound}:a:0?", "-af",
                    f"volume={max(0, min(100, volume)) / 100:.2f},aresample={rate}:async=1:first_pts=0",
                    "-ar", str(rate), "-ac", str(ch), "-f", sf, f"tcp://127.0.0.1:{self._srv.getsockname()[1]}"]
        try:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=0,
                                          stdout=subprocess.PIPE if self.video else subprocess.DEVNULL,
                                          creationflags=NO_WINDOW | ABOVE_NORMAL)
        except OSError:
            on_fail(path)
            return
        if self.closed:                      # switched away already
            self._proc.kill()
            return
        if self.video:
            threading.Thread(target=self._read_video, daemon=True).start()
        if sound is not None:
            threading.Thread(target=self._read_sound, daemon=True).start()
        self._proc.wait()
        if not self.closed and (loops or not (self._frames or self.last)):
            on_fail(path)                    # what loops never exits by itself, so it cannot play the file

    @staticmethod
    def _about(ffmpeg, path):
        """FFmpeg's description of the file's streams, '' if there is none."""
        try:
            text = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-i", path], capture_output=True, timeout=10,
                                  creationflags=NO_WINDOW).stderr.decode("utf-8", "replace")
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return text if " Video: " in text else ""

    @staticmethod
    def _hd_without_colours(text):
        """True for an HD video that does not say which colours it uses: those are BT.709, but FFmpeg would
        take them for the older BT.601 and convert, which costs time and shifts the colours."""
        line = next((x for x in text.splitlines() if " Video: " in x), "")
        size = re.search(r", (\d{2,5})x(\d{2,5})", line)
        return bool(size and int(size.group(2)) >= 720 and " yuv" in line
                    and not re.search(r"bt709|bt2020|bt470|smpte|fcc|\(pc|yuvj", line))

    @property
    def ready(self):
        return len(self._frames) >= 4 or bool(self.ended and self._frames) if self.video else self.has_sound

    def _read_video(self):
        out = self._proc.stdout
        while not self.closed:
            self._room.acquire()
            buf, got = bytearray(self._size), 0
            view = memoryview(buf)
            while got < self._size and not self.closed:
                n = out.readinto(view[got:])
                if not n:
                    self.ended = True
                    return
                got += n
            self._frames.append(buf)

    def _read_sound(self):
        try:
            self._srv.settimeout(20)
            conn, _ = self._srv.accept()
            conn.settimeout(None)
            while not self.closed:
                if len(self._sound) > self._cap:
                    time.sleep(0.02)
                    continue
                data = conn.recv(65536)
                if not data:
                    self.sound_ended = True
                    break
                with self._lock:
                    self._sound += data
                self.has_sound = True
            conn.close()
        except OSError:
            pass

    def next_frame(self):
        if self._frames:
            self.last = self._frames.popleft()
            self._room.release()
        return self.last

    def take_sound(self, n):
        """Exactly n bytes of sound (silence where there is none yet); None when it is over."""
        with self._lock:
            if self.sound_ended and not self._sound:
                return None
            data = bytes(self._sound[:n])
            del self._sound[:n]
        return data + bytes(n - len(data))

    def close(self):
        self.closed = True
        self._room.release()
        try:
            self._srv.close()
            if self._proc is not None:
                self._proc.kill()
        except OSError:
            pass


class RtmpReplies:
    """Takes a server's RTMP messages apart and packs them again in pieces of another size.

    Needed because FFmpeg, once told to send larger pieces, also expects to receive them: replies passed on in
    the server's own small pieces would be misread, and FFmpeg would wait for ever for the missing bytes."""

    def __init__(self):
        self._buf = bytearray()
        self._greeting = 1 + 1536 + 1536     # the handshake is passed on as it is
        self._in = self.out = 128            # piece size from the server, and to FFmpeg
        self._streams = {}                   # chunk stream: [time, has long time, length, type, stream id, data]

    def feed(self, data):
        """Yield (message type or None, body, bytes to pass on) for everything complete so far."""
        self._buf += data
        if self._greeting:
            part = bytes(self._buf[:self._greeting])
            del self._buf[:len(part)]
            self._greeting -= len(part)
            if part:
                yield None, b"", part
        while not self._greeting:
            got = self._piece()
            if got is None:
                return
            if got:
                kind, body, raw = got
                if kind == 1 and len(body) >= 4:         # the server's own piece size: only for reading it
                    self._in = max(1, int.from_bytes(body[:4], "big") & 0x7FFFFFFF)
                    continue
                yield kind, body, raw

    def _piece(self):
        """Read one piece. None: more bytes are needed. (): read, but its message is not complete."""
        b = self._buf
        if not b or len(b) < {0: 2, 1: 3}.get(b[0] & 63, 1):
            return None
        fmt, cs, at = b[0] >> 6, b[0] & 63, 1
        if cs == 0:
            cs, at = 64 + b[1], 2
        elif cs == 1:
            cs, at = 64 + b[1] + 256 * b[2], 3
        head = (11, 7, 3, 0)[fmt]
        if len(b) < at + head:
            return None
        time_, long_, length, kind, sid, body = self._streams.get(cs, (0, False, 0, 0, b"\0\0\0\0", b""))
        if fmt < 3:
            time_ = int.from_bytes(b[at:at + 3], "big")
            long_ = time_ == 0xFFFFFF
        if fmt < 2:
            length, kind = int.from_bytes(b[at + 3:at + 6], "big"), b[at + 6]
        if fmt == 0:
            sid = bytes(b[at + 7:at + 11])
        at += head
        if long_:
            if len(b) < at + 4:
                return None
            time_, at = int.from_bytes(b[at:at + 4], "big"), at + 4
        n = min(self._in, length - len(body))
        if len(b) < at + n:
            return None
        body += bytes(b[at:at + n])
        del b[:at + n]
        if len(body) < length:
            self._streams[cs] = (time_, long_, length, kind, sid, body)
            return ()
        self._streams[cs] = (time_, long_, length, kind, sid, b"")
        return kind, body, self.pack(cs, kind, body, sid)

    def pack(self, cs, kind, body, sid=b"\0\0\0\0"):
        """The time is sent as 0: nothing that a server tells a sender depends on it."""
        def mark(fmt):
            if cs < 64:
                return bytes([fmt << 6 | cs])
            if cs < 320:
                return bytes([fmt << 6, cs - 64])
            return bytes([fmt << 6 | 1, (cs - 64) & 255, (cs - 64) >> 8])
        out = mark(0) + b"\0\0\0" + len(body).to_bytes(3, "big") + bytes([kind]) + sid + body[:self.out]
        for i in range(self.out, len(body), self.out):
            out += mark(3) + body[i:i + self.out]
        return out


class Uploader:
    """Carries the stream from FFmpeg (plain RTMP on this PC) to the server, encrypted for rtmps.

    FFmpeg on its own cuts the stream into 128-byte pieces unless the server asks for larger ones, which
    YouTube does not do, and encrypts and sends every piece by itself: about 20,000 a second at 20 Mbps.
    Here FFmpeg is asked for 4 KB pieces (it passes that on to the server, as streaming programs do) and
    the data is encrypted in large blocks. Being the last stop before the network, this is also the only
    place that knows what has really been sent, and whether the network keeps up."""
    CHUNK = 4096                             # what OBS Studio uses
    ROOM = 2 << 20                           # bytes Windows may hold for the line

    def __init__(self, url):
        p = urlsplit(url)
        self._tls = p.scheme == "rtmps"
        self._host, self._port = p.hostname, p.port or (443 if self._tls else 1935)
        app, _, key = p.path.lstrip("/").rpartition("/")
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(1)
        self.url = f"rtmp://127.0.0.1:{self._listener.getsockname()[1]}/{app}/{key}" + (f"?{p.query}" if p.query else "")
        self.tc_url = f"{p.scheme}://{self._host}:{self._port}/{app}"
        self._lock = threading.Lock()
        self.bytes = 0
        self.accepted = None                 # when the server agreed to take the stream
        self.closed = False
        self.error = ""
        self._bye = False                    # everything was handed over: the server may hang up now
        self._busy_s, self._since = 0.0, None        # time spent waiting for the network
        self._mark = (time.perf_counter(), 0, 0.0)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        near = far = None
        try:
            self._listener.settimeout(60)
            near, _ = self._listener.accept()
            far = socket.create_connection((self._host, self._port), 10)
            far.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, self.ROOM)     # room for a long, fast line
            far.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)        # the blocks are large already
            if self._tls:
                far = ssl.create_default_context().wrap_socket(far, server_hostname=self._host)
            far.setblocking(False)
            begin = time.perf_counter()
            replies = threading.Thread(target=self._replies, args=(near, far), daemon=True)
            replies.start()
            while data := near.recv(65536):
                self._since = time.perf_counter()
                self._send(far, data)
                self._busy_s += time.perf_counter() - self._since
                self._since = None
                self.bytes += len(data)
            if self._tls:
                with self._lock:
                    try:
                        far.unwrap()         # everything has gone out: say goodbye properly
                    except OSError:          # its answer is not waited for
                        pass
            far.shutdown(socket.SHUT_WR)
            self._bye = True
            # Windows may still hold the last pictures, and closing now could lose them. The server hangs up
            # once it has everything; one that does not is given the time this line needs, twice over.
            rate = self.bytes / max(1.0, time.perf_counter() - begin)
            replies.join(min(40.0, 3 + 2 * min(self.ROOM, self.bytes) / max(1.0, rate)))
        except (OSError, ValueError) as e:
            self.error = self.error or f"{type(e).__name__}: {e}"
        finally:
            self.closed = True
            for s in (near, far, self._listener):
                try:
                    s and s.close()
                except OSError:
                    pass

    _WAIT = (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError)

    def _send(self, far, data):
        """sendall, sharing the connection safely with _replies (an SSL socket takes one thread at a time)."""
        view, quiet = memoryview(data), time.perf_counter() + 30
        while view:
            try:
                with self._lock:
                    view = view[far.send(view):]
                quiet = time.perf_counter() + 30
            except self._WAIT as e:
                if time.perf_counter() > quiet:
                    raise TimeoutError("nothing could be sent for 30 seconds") from None
                if self.closed:
                    return
                if isinstance(e, ssl.SSLWantReadError):
                    select.select([far], [], [], 0.02)
                else:
                    select.select([], [far], [], 1)

    def _replies(self, near, far):
        """What the server says goes back to FFmpeg."""
        replies = RtmpReplies()
        try:
            while True:
                try:
                    with self._lock:
                        data = far.recv(16384)
                except self._WAIT:           # it only speaks now and then
                    select.select([far], [], [], 1)
                    if self.closed:
                        return
                    continue
                if not data:
                    break
                for kind, body, raw in replies.feed(data):
                    near.sendall(raw)
                    if self.accepted is None and kind == 20 and b"NetStream.Publish.Start" in body:
                        near.sendall(replies.pack(2, 1, struct.pack(">I", self.CHUNK)))
                        replies.out = self.CHUNK
                        self.accepted = time.perf_counter()
        except (OSError, ValueError):
            pass
        if not self.closed and not self._bye:      # the server hung up: let FFmpeg know
            self.error = self.error or "the server closed the connection"
            self.closed = True
            try:
                near.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def measure(self):
        """(kbps really sent, part of the time spent waiting for the network 0..1) since the last call."""
        now, since = time.perf_counter(), self._since
        busy = self._busy_s + (now - since if since else 0.0)
        t0, b0, w0 = self._mark
        self._mark = (now, self.bytes, busy)
        dt = max(0.001, now - t0)
        return (self.bytes - b0) * 8 / 1000 / dt, min(1.0, max(0.0, busy - w0) / dt)

    def running(self):
        return self._thread.is_alive()


class StreamCore:
    """One stream (or recording). send(name, *values) reports back to the app."""

    def __init__(self, send):
        self.emit = send
        self.proc = None
        self.ring = None
        self._lock = threading.Lock()
        self._frames = deque()     # (capture time, slot) waiting to be sent
        self._run = False
        self._end = None           # when the app asked to stop: what was captured before that is still sent
        self._cfg = None
        self._fmt = None
        self._size = 0
        self._slots = 0
        self._still = None
        self._scene_logo = True    # the game's logo also stays on during the scene
        self._mute = False
        self._media = None         # MediaPlayer on air or about to be
        self._count = None         # identifies the countdown in progress
        self._timer = None         # its box (x0, x1, y0, y1), put on top of a playing video
        self._colour = ("tv", "bt709")
        self._audio_fmt = ("s16le", 48000, 2)
        self._audio_q = deque()
        self._audio_real = False
        self._clock0 = None        # wall-clock time of the first picture sent
        self._switch_t = None      # wall-clock time from which the captured sound is used
        self._listener = None
        self._tap = None
        self._tap_bytes = 0
        self._tap_mark = (time.perf_counter(), 0)
        self._prog_mark = None
        self._errors = deque(maxlen=25)
        self._secret = ""
        self.recording = self.saving = False
        self._rec_path = None
        self.live = False
        self._up = None            # Uploader, when there is a server to send to
        self._waits = deque(maxlen=10)      # how much of each of the last seconds went to waiting for the network
        self.repeated = self.skipped = self.sent = 0
        self.write_s = self.late_s = 0.0

    # ------------------------------------------------ messages from the app
    def start(self, cfg, fmt, colour, audio_fmt, ring, slots, size):
        """fmt: (pixel format, width, height). colour: (range, matrix) of the captured picture.
        audio_fmt: (sample format, rate, channels) of the sound messages, or None for silence."""
        self._cfg, self._fmt, self._size, self._slots = cfg, fmt, size, slots
        self._secret = cfg["url"].rsplit("/", 1)[-1] if "/" in cfg["url"] else ""
        self.ring = shared_memory.SharedMemory(name=ring)
        self._audio_real = audio_fmt is not None
        self._audio_fmt = audio_fmt or ("s16le", 48000, 2)
        self._colour = colour
        self._run = True
        self._launch(colour, audio_fmt or ("s16le", 48000, 2))

    def frame(self, slot, t):
        with self._lock:
            self._frames.append((t, slot))
            late = []
            while len(self._frames) > self._slots - 6:      # hopelessly behind: make room for new ones
                late.append(self._frames.popleft()[1])
        for s in late:
            self.skipped += 1
            self.emit("free", s)

    def audio(self, data):
        if self._switch_t is not None:       # sound from before the timed pictures is not used
            self._audio_q.append(data)

    def scene(self, still, mute, countdown=None, media=None, logo=True):
        """What the viewers see instead of the captured frames (still None: back to them).

        still: one raw frame. countdown: (bands, cells, rows, end, plate): the digits 0-9 as band()s of the
        still picture, the four columns they go to, the clock time to count down to, and the columns of the
        plate that is put on top of a playing video. media: a MediaPlayer spec; a video takes the picture's
        place once it is ready, and its sound (or the music) replaces the game's. A file that is already
        playing just plays on. logo: the game's corner logo stays on during this scene."""
        if still is not None and len(still) != self._size:
            still = None
        on = still is not None
        self._mute = bool(mute and on)
        self._count = self._timer = None
        with self._lock:                     # the picture and its logo change on the same frame
            self._scene_logo = bool(logo)
            if on and countdown:
                self._start_countdown(bytearray(still), *countdown)
            else:
                self._still = still
        old = self._media
        if on and media and old is not None and old.spec == media and not old.closed:
            return
        new = None
        if on and media:
            try:
                new = MediaPlayer(self._cfg["ffmpeg"], media, self._fmt, self._size, self._cfg["fps"],
                                  self._audio_fmt, self._colour, lambda p: self.emit("media_failed", p))
            except OSError:
                self.emit("media_failed", media["path"])
        self._set_media(new)

    def _set_media(self, player):
        old, self._media = self._media, player
        if old is not None:
            old.close()

    def _start_countdown(self, base, bands, cells, rows, end, plate):
        pix, w, h = self._fmt

        def picture(left):
            m, s = divmod(min(left, 99 * 60 + 59), 60)
            pic = bytearray(base)
            for d, (x0, x1) in zip((m // 10, m % 10, s // 10, s % 10), cells):
                paste_band(pic, bands[d], pix, w, h, x0, x1, *rows)
            return pic

        def left_now():
            return max(0, int(end - time.time() + 0.999))

        shown = left_now()
        self._still = picture(shown)
        self._timer = (*plate, *rows)
        mine = self._count = object()

        def run():
            nonlocal shown
            while self._run and self._count is mine and shown > 0:
                time.sleep(0.02)
                left = left_now()
                if left != shown:
                    pic, shown = picture(left), left
                    if self._count is mine:
                        self._still = pic
        threading.Thread(target=run, daemon=True).start()

    def record(self, path):
        self._rec_path = path
        if path:
            self.recording = True
            self.emit("recording", True)

    def stop(self):
        """End the stream, but first send everything captured until now: the pictures still waiting here, then
        what waits for the network. off(True): all of it has gone out."""
        self._end = time.perf_counter()
        if self.proc is not None:
            self._writing.join(5)
        self._run = False
        self._set_media(None)
        proc, self.proc = self.proc, None
        done = False
        if proc is not None:
            time.sleep(0.05)                 # let the writer leave its last write
            try:
                proc.stdin.close()
            except OSError:
                pass
            done = self._drained(lambda: proc.poll() is not None)
            if not done:
                proc.kill()
            if self._up is not None:
                done = self._drained(lambda: not self._up.running(), 45) and done and not self._up.error
        self._close_sockets()
        self.emit("off", bool(done))

    def _drained(self, ready, quiet=15, longest=120):
        """Wait for ready() for as long as data keeps moving; a slow line may need a while for what is queued."""
        begin = moved = time.perf_counter()
        seen = None
        while not ready():
            now, count = time.perf_counter(), (self._up.bytes if self._up is not None else 0, self._tap_bytes)
            if count != seen:
                seen, moved = count, now
            if now - moved > quiet or now - begin > longest:
                return False
            time.sleep(0.02)
        return True

    def _close_sockets(self):
        for name in ("_tap", "_listener"):
            s = getattr(self, name)
            setattr(self, name, None)
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass

    # ------------------------------------------------ FFmpeg
    @staticmethod
    def _local_port():
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        return s, f"tcp://127.0.0.1:{s.getsockname()[1]}"

    def _launch(self, colour, fmt):
        c = self._cfg
        pix, w, h = self._fmt
        cmd = [c["ffmpeg"], "-hide_banner", "-loglevel", "warning", "-nostats", "-progress", "pipe:1",
               "-stats_period", "1"] + gpu_args(c["encoder"], c.get("gpu"))
        shape = c.get("shape", "wide")
        box = crop_box(w, h, shape)
        ow, oh, ofps = output_mode(w, h, c["fps"], c["out_height"], c["out_fps"], shape)
        if c["logo"] and (ow, oh) == (w, h):
            cmd += ["-filter_complex_threads", "1"]          # for so little work more threads only cost time
        if pix != "rgba":                    # say what the colours are, or FFmpeg converts them needlessly
            m = colour[1]
            cmd += ["-color_range", colour[0], "-colorspace", m, "-color_primaries", m, "-color_trc", m]
        cmd += ["-f", "rawvideo", "-pix_fmt", pix, "-s", f"{w}x{h + 2 if c['logo'] else h}", "-framerate",
                fps_text(c["fps"]), "-thread_queue_size", "16", "-i", "pipe:0"]
        block = {"s16le": 2, "s32le": 4, "f32le": 4, "u8": 1}[fmt[0]] * fmt[2]
        self._listener, addr = self._local_port()
        cmd += ["-f", fmt[0], "-ar", str(fmt[1]), "-ac", str(fmt[2]), "-thread_queue_size", "1024", "-i", addr]
        threading.Thread(target=self._audio_sender, args=(self._listener, fmt[1], block), daemon=True).start()
        vf = [f"fps={fps_text(ofps)}"] if ofps != c["fps"] else []
        size = framed(box, ow, oh, shape) or (f"scale={ow}:{oh}:flags=lanczos" if (ow, oh) != box[:2] else "")
        if c["logo"]:
            cmd += ["-i", c["logo"]["path"], "-filter_complex",
                    logo_filter(c["logo"], h, "".join(f + "," for f in vf), "," + size if size else "",
                                box if box[:2] != (w, h) else None),
                    "-map", "[vout]", "-map", "1:a:0"]
        else:
            cmd += ["-map", "0:v:0", "-map", "1:a:0"]
            if box[:2] != (w, h):
                vf.append("crop={}:{}:{}:{}".format(*box))
            if size:
                vf.append(size)
            if vf:
                cmd += ["-vf", ",".join(vf)]
        self.emit("mode", (ow, oh, ofps))
        cmd += encoder_args(c["encoder"], c["preset"], c["kbps"], ofps, c.get("rc", "cbr"))
        cmd += ["-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                "-c:a", "aac", "-b:a", f"{c['audio_kbps']}k", "-ar", "48000", "-ac", "2"]
        self._tap, tap = self._local_port()
        threading.Thread(target=self._tap_reader, args=(self._tap, c["ffmpeg"]), daemon=True).start()
        if c["url"]:
            # One encode, two destinations. Each has its own queue and thread, so a slow network never
            # holds up the encoder; only if about 20 s pile up are pictures dropped, up to a key frame.
            self._up = Uploader(c["url"])
            tc = self._up.tc_url.replace(":", "\\\\:")      # ":" separates options here, twice unpacked
            cmd += ["-flags", "+global_header", "-f", "tee", "-use_fifo", "1", "-fifo_options",
                    f"queue_size={UPLOAD_PACKETS}:drop_pkts_on_overflow=1:restart_with_keyframe=1",
                    f"[f=flv:flvflags=no_duration_filesize:rtmp_tcurl={tc}]{self._up.url}"
                    f"|[f=mpegts:onfail=ignore]{tap}"]
        else:
            cmd += ["-f", "mpegts", tap]
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         creationflags=NO_WINDOW | ABOVE_NORMAL, bufsize=0)
        except OSError as e:
            self._fail(f"Could not start FFmpeg: {e}")
            return
        for target in (self._read_progress, self._read_errors):
            threading.Thread(target=target, args=(self.proc,), daemon=True).start()
        self._writing = threading.Thread(target=self._writer, args=(self.proc,), daemon=True)
        self._writing.start()

    def _writer(self, proc):
        """Send exactly `fps` pictures a second on the wall clock, DELAY behind the capture.

        Each place in the stream takes the next captured frame. A frame may be up to 3/4 of a frame time
        early or late and still count as 'the next one', so small timing differences between the capture
        card's clock and this PC's never cause a repeat; only a frame that is really missing (or one too
        many) does. During the first moments, while FFmpeg starts and connects, the sound is silence."""
        fps = self._cfg["fps"]
        iv = 1.0 / fps
        while self._run and not self._frames:
            if self._end is not None:
                return
            time.sleep(0.002)
        ts = time.perf_counter()
        self._clock0 = ts
        n, last, warm = 0, None, True        # last: slot of the frame sent most recently
        view = self.ring.buf
        try:
            while self._run and self.proc is proc:
                due = ts + n * iv
                now = time.perf_counter()
                if self._end is not None and due - DELAY > self._end:
                    break                    # every picture from before the end has had its place
                if now < due:
                    time.sleep(min(due - now, 0.004))
                    continue
                if warm and ((now - due < 2 * iv and n >= fps * 0.5) or now - ts > 12):
                    warm = False
                    self._switch_t = now
                target = (now if warm else due) - DELAY
                new, dropped = None, []
                with self._lock:
                    q = self._frames
                    if q and (q[0][0] - target <= 0.75 * iv or last is None):
                        while len(q) > 1 and q[0][0] - target < -0.75 * iv:
                            dropped.append(q.popleft()[1])
                        new = q.popleft()[1]
                for s in dropped:
                    self.emit("free", s)
                if new is not None:
                    if last is not None:
                        self.emit("free", last)
                    last = new
                if last is None:
                    time.sleep(0.002)
                    continue
                with self._lock:
                    still, media, logo = self._still, self._media, self._scene_logo
                if media is not None:
                    if media.start_s is None and media.ready:     # on air a little ahead of now: the sound
                        media.start_s = (n + int(fps * 0.6)) / fps      # for this moment has been sent already
                    if media.video and media.start_s is not None and n / fps >= media.start_s:
                        moving, timer = media.next_frame(), self._timer
                        if moving is not None:
                            if timer and still is not None:
                                copy_box(moving, still, *self._fmt, *timer)
                            still = moving
                if not warm and still is None:
                    self.skipped += len(dropped)
                    self.repeated += new is None
                tw = time.perf_counter()
                pic = still if still is not None else view[last * self._size:(last + 1) * self._size]
                if self._cfg["logo"]:
                    for part in marked(memoryview(pic), *self._fmt, still is None or logo):
                        proc.stdin.write(part)
                else:
                    proc.stdin.write(pic)
                self.write_s += time.perf_counter() - tw
                self.late_s = max(0.0, tw - due)
                n += 1
                self.sent = n
        except (OSError, ValueError):
            pass                             # FFmpeg went away; _read_progress reports why

    def _audio_sender(self, listener, rate, block):
        """Feed FFmpeg's audio input: silence on the wall clock while starting (and for good when there is
        no audio device), then the captured sound, DELAY later so it stays with its picture."""
        try:
            listener.settimeout(30)
            conn, _ = listener.accept()
        except OSError:
            return
        zeros = bytes(block * (rate // 10))
        sent = 0                              # sample moments sent so far

        def put(data):
            """Send captured sound (or silence), or what the scene on air wants in its place."""
            nonlocal sent
            k = len(data) // block
            media = self._media
            if self._mute:
                data = bytes(len(data))
            if media is not None and media.start_s is not None and media.has_sound:
                before = max(0, min(k, int(media.start_s * rate) - sent))      # samples until it is on air
                own = media.take_sound((k - before) * block) if before < k else None
                if own is not None:
                    data = data[:before * block] + own
            conn.sendall(data)
            sent += k

        def silence(upto):
            while sent < upto and self._run:
                put(zeros[:min(upto - sent, rate // 10) * block])
        try:
            while self._run and self._clock0 is None:
                time.sleep(0.005)
            ts = self._clock0
            over = lambda: self._end is not None and time.perf_counter() > self._end + DELAY
            while self._run and not over() and (self._switch_t is None or not self._audio_real):
                silence(int((time.perf_counter() - ts) * rate))
                time.sleep(0.01)
            if self._run and self._switch_t is not None and self._audio_real:
                silence(int(round((self._switch_t - ts + DELAY) * rate)))
            starved = time.perf_counter()
            while self._run:
                if self._audio_q:
                    put(self._audio_q.popleft())
                    starved = time.perf_counter()
                    continue
                if self._end is not None:
                    break
                time.sleep(0.005)
                now = time.perf_counter()
                if now - starved > 0.3:       # the audio device stalled: fill the hole, keep the timeline
                    silence(int((now - ts + DELAY) * rate) - rate // 20)
                    starved = now
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    # ------------------------------------------------ recording
    def _tap_reader(self, listener, ffmpeg):
        """FFmpeg sends a copy of the encoded stream here as MPEG-TS. While recording it is written to a
        temporary file, starting at a key frame, and turned into an MP4 (no re-encode) at the end."""
        try:
            listener.settimeout(40)
            conn, _ = listener.accept()
        except OSError:
            if self.recording:
                self._rec_done(None, None, ffmpeg)
            return
        conn.settimeout(None)
        buf, heads, f, part, final, started = b"", {}, None, None, None, False
        try:
            while True:
                try:
                    data = conn.recv(262144)
                except OSError:
                    break
                if not data:
                    break
                self._tap_bytes += len(data)
                want = self._rec_path
                if f is not None and want != final:              # recording was stopped
                    f.close()
                    self._rec_done(part, final, ffmpeg)
                    f, started = None, False
                if want is None and len(heads) == 2:             # idle: only keep the packet alignment
                    keep = (len(buf) + len(data)) % 188
                    buf = (buf + data)[-keep:] if keep else b""
                    continue
                buf += data
                n = len(buf) - len(buf) % 188
                chunk, buf = buf[:n], buf[n:]
                if want is not None and f is None:
                    final, part = want, want + ".part.ts"
                    try:
                        f = open(part, "wb")
                    except OSError as e:
                        self._rec_path = None
                        self.recording = False
                        self.emit("recording", False)
                        self.emit("recorded", f"Could not write the recording: {e}", False)
                        f = None
                        continue
                if f is not None and started:
                    f.write(chunk)
                    continue
                for i in range(0, n, 188):                       # look for the tables and the next key frame
                    pid = ((chunk[i + 1] & 0x1F) << 8) | chunk[i + 2]
                    if pid in (0, 0x1000):
                        heads[pid] = chunk[i:i + 188]
                    elif (f is not None and pid == 0x100 and len(heads) == 2 and chunk[i + 3] & 0x20
                          and chunk[i + 4] and chunk[i + 5] & 0x40):
                        f.write(heads[0] + heads[0x1000] + chunk[i:])
                        started = True
                        break
        finally:
            try:
                conn.close()
            except OSError:
                pass
            if f is not None:
                f.close()
                self._rec_done(part, final, ffmpeg)
            elif self.recording:
                self._rec_done(None, None, ffmpeg)

    def _rec_done(self, part, final, ffmpeg):
        """Turn the temporary file into the MP4 (copy, no re-encode) and report."""
        self.saving = True
        self._rec_path = None
        self.recording = False
        self.emit("recording", False)
        if not part or not os.path.exists(part) or os.path.getsize(part) < 188 * 50:
            if part and os.path.exists(part):
                os.remove(part)
            self.emit("recorded", "Nothing was recorded (the recording was too short).", False)
            self.saving = False
            return

        def remux():
            cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", part, "-map", "0", "-c", "copy",
                   "-movflags", "+faststart"]
            if "hevc" in self._cfg["encoder"]:
                cmd += ["-tag:v", "hvc1"]
            try:
                ok = subprocess.run(cmd + [final], capture_output=True, timeout=1800,
                                    creationflags=NO_WINDOW).returncode == 0
            except Exception:
                ok = False
            if ok:
                self.emit("recorded", final, True)
                try:
                    os.remove(part)
                except OSError:
                    pass                     # a virus scanner may hold it; the MP4 is complete
            else:
                self.emit("recorded", f"The recording could not be finished as MP4; the raw file is kept: {part}", False)
            self.saving = False              # last: the process may exit as soon as this is off
        threading.Thread(target=remux, daemon=True).start()

    # ------------------------------------------------ FFmpeg out
    def _read_progress(self, proc):
        block = {}
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            block[k] = v
            if k != "progress":
                continue
            now = time.perf_counter()
            s = {"encoder": self._cfg["encoder"], "preset": self._cfg["preset"], "recording": self.recording,
                 "repeated": self.repeated, "skipped": self.skipped, "sent": self.sent, "frames": 0, "speed": 0.0,
                 "late_s": self.late_s, "write_s": self.write_s, "bytes": self._tap_bytes, "fps": 0.0}
            try:
                s["frames"] = int(block.get("frame", 0) or 0)
                s["speed"] = float(block.get("speed", "0").strip().rstrip("x") or 0)
            except ValueError:
                pass
            if self._prog_mark:              # what happens now, not the average since the start
                s["fps"] = (s["frames"] - self._prog_mark[1]) / max(0.001, now - self._prog_mark[0])
            self._prog_mark = (now, s["frames"])
            t0, b0 = self._tap_mark
            s["kbps"] = (self._tap_bytes - b0) * 8 / 1000 / max(0.001, now - t0)
            self._tap_mark = (now, self._tap_bytes)
            if self._up is not None:         # live: what has left this PC, not what was encoded
                s["kbps"], wait = self._up.measure()
                s["bytes"] = self._up.bytes
                if self.live:
                    self._waits.append(wait)
                s["net_wait"] = sum(self._waits) / len(self._waits) if len(self._waits) == 10 else 0.0
            block = {}
            if s["frames"] > 0 and not self.live and self._connected():
                self.live = True
                self.emit("live")
            self.emit("stats", s)
        code = proc.wait()
        if self.proc is proc and self._run:  # it stopped without being asked to
            time.sleep(0.2)                  # let the last error lines arrive
            text = " ".join(self._errors) or f"FFmpeg stopped (code {code})."
            if self._up is not None and self._up.error:
                self._errors.append(self._up.error)
            if self._cfg["url"] and (self._up.error or re.search(r"-1005[34]|-10060|-10061|-138|Broken pipe|Slave muxer #0 failed|Connection reset", text)):
                why = ("The connection to the streaming server was lost. Check the internet connection, then go "
                       "live again." if self.live else "The streaming server did not accept the stream. Check the "
                       "stream key and the internet connection.")
                text = f"{why} (Details: {self._errors[-1][:160]})"
            self._fail(text)

    def _connected(self):
        """True once the server has taken the stream for a second. Encoding starts before that (the upload
        queue takes the first pictures), so encoded frames alone do not mean anyone receives them."""
        u = self._up
        return u is None or (u.accepted is not None and not u.closed and time.perf_counter() - u.accepted >= 1.0)

    def _read_errors(self, proc):
        for raw in iter(proc.stderr.readline, b""):
            line = mask(raw.decode("utf-8", "replace").strip(), self._secret)
            if line:
                self._errors.append(line)

    def _fail(self, text):
        self._run = False
        self.proc = None
        self._close_sockets()
        self.emit("failed", mask(text, self._secret)[-600:])


def worker_main():
    """Entry point of the stream process: do what the app says until the stream is over."""
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.c_void_p(-1), ABOVE_NORMAL)
    conn = Client(("127.0.0.1", int(os.environ["AMDCCS_STREAM_PORT"])),
                  authkey=bytes.fromhex(os.environ["AMDCCS_STREAM_AUTH"]))
    lock = threading.Lock()

    def send(*msg):
        try:
            with lock:
                conn.send(msg)
        except (OSError, ValueError):
            pass                             # the app is gone
    core = StreamCore(send)
    try:
        while True:
            name, *args = conn.recv()
            getattr(core, name)(*args)
            if name == "stop":
                break
    except (EOFError, OSError):              # the app closed or crashed: end the stream cleanly
        core.stop()
    end = time.time() + 1900
    while (core.recording or core.saving) and time.time() < end:
        time.sleep(0.05)
    send("bye")
    time.sleep(0.1)
    os._exit(0)


if __name__ == "__main__":
    worker_main()
