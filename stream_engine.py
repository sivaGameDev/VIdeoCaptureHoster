# SPDX-License-Identifier: GPL-3.0-only
"""Live streaming, the app's side: hands captured frames and sound to the stream process (stream_core.py).

The frames are taken as they arrive from the capture device (not from the Render Screen), so the stream
is the untouched feed and does not depend on the window, FSR, frame generation or the stats panel.

    capture frame --+--> Render Screen (GPU)
                    +--> shared memory --> stream process --> FFmpeg (GPU encoder, H.265) --> YouTube
"""
import os
import secrets
import subprocess
import sys
import threading
import time
from multiprocessing import shared_memory
from multiprocessing.connection import Listener

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QVideoFrame, QVideoFrameFormat

from stream_core import (ENCODER_LABEL, NO_WINDOW, encoder_args, find_ffmpeg, fps_text, mask,  # noqa: F401
                         layout, output_mode, pick_encoder, SHAPES)

PF = QVideoFrameFormat.PixelFormat
YOUTUBE_INGEST = "rtmps://a.rtmps.youtube.com/live2"
RING_SECONDS = 1.1      # captured frames that can wait in shared memory


def with_ratio(logo):
    """The logo's settings with the shape of its image, or None when there is no readable image."""
    size = QImageReader(logo["path"]).size() if logo else None
    return dict(logo, ratio=size.width() / size.height()) if size and size.isValid() and size.height() else None


def stills_bytes(ffmpeg, images, pix, w, h, colour=("tv", "bt709")):
    """QImages as raw video frames in the capture's pixel format (for waiting scenes), or None."""
    raw = []
    for image in images:
        raw.append(_rgba_bytes(image, w, h))
    if pix == "rgba":
        return raw
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgba",
                              "-s", f"{w}x{h}", "-i", "pipe:0", "-vf", f"scale=out_color_matrix={colour[1]}:out_range={colour[0]}",
                              "-pix_fmt", pix, "-f", "rawvideo", "pipe:1"],
                             input=b"".join(raw), capture_output=True, timeout=30, creationflags=NO_WINDOW).stdout
    except Exception:
        return None
    n = len(out) // len(images)
    size = w * h * {"nv12": 3, "yuv420p": 3}.get(pix, 4) // 2
    return [out[i * n:(i + 1) * n] for i in range(len(images))] if n == size else None


def _rgba_bytes(image, w, h):
    img = image.convertToFormat(QImage.Format_RGBA8888)
    if (img.width(), img.height()) != (w, h):
        img = img.scaled(w, h)
    bpl, row = img.bytesPerLine(), w * 4
    mv = memoryview(img.constBits())
    raw = bytes(mv[:row * h]) if bpl == row else b"".join(mv[y * bpl:y * bpl + row] for y in range(h))
    return raw


def frame_colour(frame):
    """(range, matrix) of a captured frame in FFmpeg's words; HD video that does not say is BT.709."""
    sf = frame.surfaceFormat()
    CS = QVideoFrameFormat.ColorSpace
    full = sf.colorRange() == QVideoFrameFormat.ColorRange.ColorRange_Full
    sd = sf.colorSpace() == CS.ColorSpace_BT601 or (sf.colorSpace() == CS.ColorSpace_Undefined
                                                    and frame.height() < 720)
    return "pc" if full else "tv", "smpte170m" if sd else "bt709"


def _layout(pf, w, h):
    return {PF.Format_NV12: ("nv12", ((w, h), (w, h // 2))),
            PF.Format_YUV420P: ("yuv420p", ((w, h), (w // 2, h // 2), (w // 2, h // 2))),
            PF.Format_YUYV: ("yuyv422", ((w * 2, h),)),
            PF.Format_UYVY: ("uyvy422", ((w * 2, h),))}.get(pf)


def frame_info(frame):
    """(ffmpeg pix_fmt, width, height, bytes per frame) the stream uses for this kind of frame."""
    w, h = frame.width(), frame.height()
    lay = _layout(frame.pixelFormat(), w, h)
    if lay is None:                         # MJPEG and other formats: Qt decodes them to RGBA
        return "rgba", w, h, w * h * 4
    return lay[0], w, h, sum(r * n for r, n in lay[1])


def copy_frame(frame, out):
    """Copy the frame's pixels, without the driver's line padding, into the buffer `out`."""
    fr = QVideoFrame(frame)
    w, h = fr.width(), fr.height()
    lay = _layout(fr.pixelFormat(), w, h)
    img = None
    if lay is None:
        img = fr.toImage().convertToFormat(QImage.Format_RGBA8888)
        if img.isNull() or (img.width(), img.height()) != (w, h):
            return False
        src, planes = [(memoryview(img.constBits()), img.bytesPerLine())], ((w * 4, h),)
    else:
        if not fr.map(QVideoFrame.ReadOnly):
            return False
        planes = lay[1]
        src = [(memoryview(fr.bits(i)), fr.bytesPerLine(i)) for i in range(len(planes))]
    try:
        at = 0
        for (mv, bpl), (row, rows) in zip(src, planes):
            if bpl == row:
                out[at:at + row * rows] = mv[:row * rows]
            else:
                for y in range(rows):
                    out[at + y * row:at + (y + 1) * row] = mv[y * bpl:y * bpl + row]
            at += row * rows
        return True
    finally:
        if lay is not None:
            fr.unmap()


class _Worker:
    """The stream process and the line to it. on_message(worker, name, args) runs on a thread."""

    def __init__(self, on_message):
        auth = secrets.token_bytes(32)
        self._listener = Listener(("127.0.0.1", 0), authkey=auth)
        env = dict(os.environ, AMDCCS_STREAM_PORT=str(self._listener.address[1]), AMDCCS_STREAM_AUTH=auth.hex())
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--stream-worker"]
        else:
            cmd = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "stream_core.py")]
        self._on_message = on_message
        self._conn = None
        self._early = []
        self._lock = threading.Lock()
        self.ring = None
        self.free = []
        self.proc = subprocess.Popen(cmd, env=env, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._guard, daemon=True).start()

    def _guard(self):
        """If the process dies before it connects, stop waiting for it."""
        self.proc.wait()
        if self._conn is None:
            try:
                self._listener.close()
            except OSError:
                pass

    def _read(self):
        try:
            conn = self._listener.accept()
            with self._lock:
                for m in self._early:
                    conn.send(m)
                self._early = []
                self._conn = conn
            while True:
                name, *args = conn.recv()
                if name == "bye":
                    break
                if name == "free":
                    self.free.append(args[0])
                else:
                    self._on_message(self, name, args)
        except Exception:                    # closed, crashed or never connected
            pass
        self._on_message(self, "gone", [])

    def send(self, *msg):
        with self._lock:
            if self._conn is None:
                self._early.append(msg)
                return
            try:
                self._conn.send(msg)
            except (OSError, ValueError):
                pass

    def make_ring(self, size, slots):
        self.ring = shared_memory.SharedMemory(create=True, size=size * slots)
        self.free = list(range(slots))
        return self.ring.name

    def close_ring(self):
        ring, self.ring = self.ring, None
        if ring is not None:
            try:
                ring.close()
                ring.unlink()
            except (OSError, BufferError):
                pass


class StreamEngine(QObject):
    """One live stream. start() -> push_frame() for every captured frame -> stop()."""

    stateChanged = Signal(str)     # off / starting / live / ending
    statsChanged = Signal(dict)
    failed = Signal(str)           # the stream stopped by itself; text says why
    recordingChanged = Signal(bool)
    recorded = Signal(str, bool)   # (file, True) saved / (what went wrong, False)
    mediaFailed = Signal(str)      # a scene's video or music file that cannot be played
    _died = Signal(str)            # from a thread: clean up on the GUI thread

    def __init__(self, parent=None):
        super().__init__(parent)
        self.state = "off"
        self.streaming = False     # this run uploads to a server (False: it only records)
        self.recording = False
        self.make_still = None     # callable(pix, w, h) -> the waiting scene, or None: {'still': raw
                                   # frame, 'countdown': ..., 'media': ...} (see StreamCore.scene)
        self.colour = ("tv", "bt709")      # (range, matrix) of the captured picture
        self.out_mode = None       # (width, height, fps) being sent
        self.stats = {}
        self.started_at = 0.0
        self._w = None             # the stream process of the current run
        self._busy = set()         # stream processes that have not exited yet (perhaps finishing a file)
        self._cfg = None
        self._fmt = None
        self._scene_on = self._mute = False
        self._audio_src = self._audio_io = None
        self._stamp0 = None        # device frame stamp -> this PC's clock
        self._lost = 0             # frames with no room left in shared memory
        self.all_sent = False      # the last stream was sent to its very end
        self._died.connect(self._on_died)

    @property
    def active(self):
        return self.state in ("starting", "live")

    @property
    def saving(self):
        """A finished recording may still be being turned into its MP4."""
        return bool(self._busy)

    # ------------------------------------------------ control
    def start(self, url, encoder, preset, kbps, fps, audio_device=None, ffmpeg=None, audio_kbps=160,
              out_height=0, out_fps=0, logo=None, rc="cbr", gpu=None, shape="wide"):
        """Begin a stream to url (rtmp/rtmps address including the key). FFmpeg starts with the first frame.
        url '' encodes without uploading (recording only; see record_start).

        fps is the capture rate. out_height / out_fps (0 = same as the capture) are what is sent.
        shape: "wide" sends the whole picture, "square" (1:1) or "vertical" (9:16) its middle;
        "vertical/75/blur": stream_core.layout().
        rc: "cbr" constant or "vbr" variable bitrate (stream_core.encoder_args).
        gpu: which graphics card encodes (index in gpus.list_gpus()); None leaves it to FFmpeg.
        logo: dict(path, pos tl/tr/bl/br, size % of picture height, opacity %) drawn over the picture."""
        if self.state != "off":
            return False
        ffmpeg = ffmpeg or find_ffmpeg()
        if not ffmpeg:
            self.failed.emit("FFmpeg was not found. Put ffmpeg.exe beside the app or install FFmpeg.")
            return False
        self._cfg = dict(url=url, encoder=encoder, preset=preset, kbps=int(kbps), fps=float(fps),
                         audio_device=audio_device, ffmpeg=ffmpeg, audio_kbps=int(audio_kbps),
                         out_height=int(out_height or 0), out_fps=float(out_fps or 0),
                         logo=with_ratio(logo), rc=rc, gpu=gpu, shape=shape if layout(shape)[0] in SHAPES else "wide")
        self.streaming = bool(url)
        self._fmt = self._stamp0 = None
        self._scene_on = self._mute = False
        self._lost = 0
        self.stats = {}
        try:
            self._w = _Worker(self._on_message)
        except OSError as e:
            self.failed.emit(f"Could not start the stream process: {e}")
            return False
        self._busy.add(self._w)
        self.started_at = time.time()
        self._set_state("starting")
        return True

    def stop(self):
        """End the stream cleanly (all that was captured until now is still sent; a recording becomes its MP4)."""
        if self.state in ("off", "ending"):
            return
        self.all_sent = False
        if self._audio_io is not None:
            self._on_audio()                 # the last bit of sound
        self._set_state("ending")
        self._stop_audio()
        self._w.send("stop")

    def record_start(self, path):
        """Save the encoded stream (the very same H.265 the viewers get) to an MP4 file from the next key
        frame on. Works while live and in a recording-only run; call after start()."""
        if not self.active or self.recording:
            return False
        self.recording = True
        self._w.send("record", path)
        return True

    def record_stop(self):
        """Finish the file; the stream (if any) carries on. recorded() tells when the file is ready."""
        if self._w is not None:
            self._w.send("record", None)

    def set_scene(self, on, mute=True):
        """Show a waiting scene to the viewers instead of the game feed (on=False: back to the game).
        Returns False when the scene picture could not be made. Call after start(), on the GUI thread."""
        self._scene_on, self._mute = bool(on), bool(on and mute)
        if self._fmt is None:
            return True                      # made when the first frame tells the picture format
        scene = self.make_still(*self._fmt) if on and self.make_still else None
        if scene:
            self._w.send("scene", scene["still"], self._mute, scene.get("countdown"), scene.get("media"),
                         scene.get("logo", True))
        else:
            self._w.send("scene", None, False)
        if on and not scene:
            self._scene_on = self._mute = False
            return False
        return True

    def _set_state(self, s):
        if s != self.state:
            self.state = s
            self.stateChanged.emit(s)

    # ------------------------------------------------ frames and sound
    def push_frame(self, frame):
        """Call for every captured frame (GUI thread). Cheap: one copy into shared memory."""
        if not self.active:
            return
        name, w, h, size = frame_info(frame)
        wk = self._w
        if self._fmt is None:
            if not self._open(frame, name, w, h, size):
                return
        elif self._fmt != (name, w, h):
            return                           # the source changed format mid-stream: ignore until restart
        t = self._capture_time(frame)
        try:
            slot = wk.free.pop()
        except IndexError:
            if self.state == "live":         # while the stream process is still starting this is normal
                self._lost += 1
            return
        ring = wk.ring
        if ring is not None and copy_frame(frame, ring.buf[slot * size:(slot + 1) * size]):
            wk.send("frame", slot, t)
        else:
            wk.free.append(slot)

    def _open(self, frame, name, w, h, size):
        """The first frame tells the picture format: make room for frames and start the encoder."""
        slots = max(24, int(self._cfg["fps"] * RING_SECONDS))
        try:
            ring = self._w.make_ring(size, slots)
        except OSError as e:
            self._on_died(f"Not enough memory for the stream: {e}")
            return False
        self._fmt = (name, w, h)
        self.colour = frame_colour(frame)
        audio = self._open_audio(self._cfg["audio_device"])
        cfg = {k: v for k, v in self._cfg.items() if k != "audio_device"}
        self._w.send("start", cfg, self._fmt, self.colour, audio, ring, slots, size)
        if self._scene_on:
            self.set_scene(True, self._mute)
        return True

    def _capture_time(self, frame):
        """When the frame was captured, on this PC's clock. The device stamps every frame; those stamps
        are steadier than the moment the app gets round to the frame, so they are used when present."""
        now = time.perf_counter()
        stamp = frame.startTime()
        if stamp < 0:
            return now
        t = stamp / 1e6
        if self._stamp0 is None or abs((t + self._stamp0) - now) > 0.5:   # first frame, or the stamps jumped
            self._stamp0 = now - t
        elif t + self._stamp0 > now:        # a frame cannot be captured after it arrived: tighten the offset
            self._stamp0 = now - t
        return t + self._stamp0

    def _open_audio(self, device):
        """Start capturing the audio device. Returns (ffmpeg sample format, rate, channels) or None."""
        if device is None:
            return None
        want = QAudioFormat()
        want.setSampleRate(48000)
        want.setChannelCount(2)
        want.setSampleFormat(QAudioFormat.Int16)
        fmt = want if device.isFormatSupported(want) else device.preferredFormat()
        name = {QAudioFormat.Int16: "s16le", QAudioFormat.Int32: "s32le", QAudioFormat.Float: "f32le",
                QAudioFormat.UInt8: "u8"}.get(fmt.sampleFormat())
        if name is None:
            return None
        self._audio_src = QAudioSource(device, fmt, self)
        self._audio_io = self._audio_src.start()
        if self._audio_io is None:
            self._audio_src = None
            return None
        self._audio_io.readyRead.connect(self._on_audio)
        return name, fmt.sampleRate(), fmt.channelCount()

    def _on_audio(self):
        if self._audio_io is None or self._w is None:
            return
        data = self._audio_io.readAll().data()
        if data:
            self._w.send("audio", data)

    def _stop_audio(self):
        if self._audio_src is not None:
            try:
                self._audio_src.stop()
            except RuntimeError:
                pass
            self._audio_src.deleteLater()
        self._audio_src = None
        self._audio_io = None

    # ------------------------------------------------ news from the stream process (on its thread)
    def _on_message(self, wk, name, args):
        current = wk is self._w
        if name == "recorded":
            self.recorded.emit(*args)
        elif name == "gone":
            wk.close_ring()
            self._busy.discard(wk)
            if current and self.state != "off":
                if self.state == "ending":
                    self._set_state("off")
                else:
                    self._died.emit("The stream process stopped unexpectedly.")
            if current and self.recording:
                self.recording = False
                self.recordingChanged.emit(False)
        elif not current:
            return
        elif name == "recording":
            self.recording = args[0]
            self.recordingChanged.emit(args[0])
        elif name == "mode":
            self.out_mode = args[0]
        elif name == "live":
            if self.state == "starting":
                self._set_state("live")
        elif name == "stats":
            s = args[0]
            s["skipped"] += self._lost
            self.stats = s
            self.statsChanged.emit(s)
        elif name == "off":
            self.all_sent = bool(args and args[0])
            self._set_state("off")
        elif name == "media_failed":
            self.mediaFailed.emit(args[0])
        elif name == "failed":
            self._died.emit(args[0])

    def _on_died(self, text):
        if self.state == "off":
            return
        self._stop_audio()
        self._w.send("stop")                 # lets it finish a recording, then exit
        self._set_state("off")
        self.failed.emit(text)
