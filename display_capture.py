# SPDX-License-Identifier: GPL-3.0-only
"""Display capture: a screen of this PC as a video source, for when there is no capture card.

FFmpeg's ddagrab copies the screen on the graphics card that drives it and sends NV12 pictures through a pipe.
(Qt can capture screens too, but measured it gives only about 30 pictures a second.)

DisplayDevice looks like a QCameraDevice and DisplayCapture like a QCamera, so the rest of the app needs to know
little about the difference. Nothing here runs unless a display is the chosen source and the capture is started."""
import ctypes
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from ctypes import wintypes

from PySide6.QtCore import QObject, QSize, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtMultimedia import QMediaDevices, QVideoFrame, QVideoFrameFormat

from gpus import _call
from stream_core import NO_WINDOW, find_ffmpeg

PREFIX = b"display:"
HEIGHTS = (1440, 1080, 720)                  # smaller sizes offered besides the display's own
RATES = (60.0, 30.0)
WAITING = 3                                  # pictures that may wait for the app's window before new ones are left out


class _OutputDesc(ctypes.Structure):         # DXGI_OUTPUT_DESC
    _fields_ = [("name", wintypes.WCHAR * 32), ("area", wintypes.RECT), ("attached", wintypes.BOOL),
                ("rotation", wintypes.UINT), ("monitor", ctypes.c_void_p)]


class _Format:
    """One picture size and rate, with the three questions the app asks a QCameraFormat."""

    def __init__(self, w, h, fps):
        self._size, self._fps = QSize(w, h), fps

    def resolution(self):
        return self._size

    def maxFrameRate(self):
        return self._fps

    def pixelFormat(self):
        return QVideoFrameFormat.PixelFormat.Format_NV12


class DisplayDevice:
    def __init__(self, card, output, name, x, y, w, h):
        """card, output: how Windows (and FFmpeg) count the graphics cards and their displays."""
        self.card, self.output, self.name, self.corner, self.size = card, output, name, (x, y), (w, h)

    def id(self):
        return PREFIX + self.name.encode()

    def description(self):
        screens = QGuiApplication.screens()
        s = next((s for s in screens if (s.geometry().x(), s.geometry().y()) == self.corner), None)
        main = " · main" if self.corner == (0, 0) else ""
        return f"Display {self.name.lstrip(chr(92) + '.').removeprefix('DISPLAY')}" + (f" · {s.name()}" if s else "") + main

    def videoFormats(self):
        w, h = self.size
        sizes = [(w // 2 * 2, h // 2 * 2)] + [(round(w * n / h / 2) * 2, n) for n in HEIGHTS if n < h]
        return [_Format(*size, fps) for size in sizes for fps in RATES]


def is_display(device):
    return isinstance(device, DisplayDevice)


def list_displays():
    """The displays Windows shows its desktop on, the main one first."""
    found, factory = [], ctypes.c_void_p()
    if sys.platform != "win32":
        return found
    try:
        iid = uuid.UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le        # IDXGIFactory1
        if ctypes.WinDLL("dxgi").CreateDXGIFactory1(iid, ctypes.byref(factory)) < 0:
            return found
        for i in range(16):
            card = ctypes.c_void_p()
            if _call(factory, 12, i, ctypes.byref(card), types=(wintypes.UINT, ctypes.c_void_p)) < 0:
                break
            for k in range(16):
                out, d = ctypes.c_void_p(), _OutputDesc()
                if _call(card, 7, k, ctypes.byref(out), types=(wintypes.UINT, ctypes.c_void_p)) < 0:
                    break
                if _call(out, 7, ctypes.byref(d), types=(ctypes.c_void_p,)) >= 0 and d.attached:
                    a = d.area
                    if all(x.name != d.name for x in found):
                        found.append(DisplayDevice(i, k, d.name, a.left, a.top, a.right - a.left, a.bottom - a.top))
                _call(out, 2)
            _call(card, 2)
        _call(factory, 2)
    except (OSError, AttributeError, ValueError):
        return []
    return sorted(found, key=lambda x: (x.corner != (0, 0), x.name))


def video_devices():
    """Everything that can be the video source: capture cards and webcams, then displays."""
    return list(QMediaDevices.videoInputs()) + list_displays()


def chosen_devices(chosen, current=None):
    """video_devices() for use without asking the user: a display only if exactly that one was chosen (its id).
    A capture card that is unplugged, perhaps while live, must never turn into a picture of the desktop by itself."""
    chosen = bytes(chosen or b"")
    found = [d for d in video_devices() if not is_display(d) or d.id() == chosen]
    if is_display(current) and current.id() == chosen and not any(is_display(d) for d in found):
        found.append(current)                # switched off for a moment: keep waiting for it
    return found


def steady(last, now, step):
    """The time of a picture, in seconds. FFmpeg takes them at an even pace but they arrive unevenly, and the
    stream needs the even times. last: the time given to the picture before. The times follow the arrivals
    slowly, so one late picture changes little; after a real gap they start again from the arrival."""
    due = last + step
    return now if now - due > 0.1 else min(due + 0.05 * (now - due), now)


def capture_command(ffmpeg, device, w, h, fps):
    """-vf, not part of the input: then FFmpeg takes and converts pictures side by side, or it misses some at 60 fps.
    passthrough: otherwise it doubles and drops pictures to even out their times; steady() does that better."""
    scale = f"scale={w}:{h}:flags=bilinear:out_color_matrix=bt709:out_range=tv,format=nv12"
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-init_hw_device", f"d3d11va=card:{device.card}",
            "-filter_hw_device", "card", "-f", "lavfi", "-i",
            f"ddagrab=output_idx={device.output}:framerate={fps:g}", "-vf", f"hwdownload,format=bgra,{scale}",
            "-fps_mode", "passthrough", "-enc_time_base", "1:90000", "-f", "rawvideo", "-flush_packets", "1", "pipe:1"]


class DisplayCapture(QObject):
    """Plays the part of a QCamera. frameReady brings the pictures to the app's own thread."""
    frameReady = Signal(QVideoFrame)
    errorOccurred = Signal(int, str)
    activeChanged = Signal(bool)
    _state = Signal(bool, str)

    def __init__(self, device, fmt, parent=None):
        super().__init__(parent)
        self._device = device
        fmt = fmt or device.videoFormats()[0]
        self._w, self._h, self._fps = fmt.resolution().width(), fmt.resolution().height(), fmt.maxFrameRate()
        self._run = self._active = False
        self._proc = None
        self._lock = threading.Lock()
        self._waiting = deque()
        self._state.connect(self._on_state)

    def isActive(self):
        return self._active

    def start(self):
        ffmpeg = find_ffmpeg()
        if ffmpeg is None:
            self.errorOccurred.emit(0, "Display capture needs FFmpeg. Install FFmpeg or put ffmpeg.exe beside the app.")
            return
        self._run = True
        self._active = True
        self.activeChanged.emit(True)
        threading.Thread(target=self._work, args=(ffmpeg,), daemon=True).start()

    def stop(self):
        was, self._active, self._run = self._active, False, False
        with self._lock:
            if self._proc is not None:
                self._proc.kill()
        if was:
            self.activeChanged.emit(False)

    def taken(self):
        """The app has dealt with one picture."""
        if self._waiting:
            self._waiting.popleft()

    def _on_state(self, active, text):
        if not active and self._active:
            self.stop()
        if text:
            self.errorOccurred.emit(0, text)

    def _work(self, ffmpeg):
        """Windows ends a capture when the display changes mode, for example when a game goes to full screen or
        the lock screen comes: then it is started again, for as long as the source is wanted."""
        failed = 0
        while self._run:
            device = next((d for d in list_displays() if d.name == self._device.name), None)
            got = self._capture(ffmpeg, device) if device is not None else 0
            if not self._run:
                return
            failed = 0 if got else failed + 1
            if failed >= 20:                 # about 10 seconds without one picture
                self._state.emit(False, "This display cannot be captured. It may be off, or FFmpeg is older than version 6.")
                return
            time.sleep(0.5 if failed else 0.1)

    def _capture(self, ffmpeg, device):
        """Read pictures until FFmpeg ends; returns how many came."""
        cmd = capture_command(ffmpeg, device, self._w, self._h, self._fps)
        try:
            with self._lock:
                if not self._run:
                    return 0
                proc = self._proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=0,
                                                     stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        except OSError:
            return 0
        fmt = QVideoFrameFormat(QSize(self._w, self._h), QVideoFrameFormat.PixelFormat.Format_NV12)
        fmt.setColorSpace(QVideoFrameFormat.ColorSpace.ColorSpace_BT709)
        fmt.setColorRange(QVideoFrameFormat.ColorRange.ColorRange_Video)
        fmt.setStreamFrameRate(self._fps)
        count, size = 0, self._w * self._h
        data = memoryview(bytearray(size * 3 // 2))
        due = 0.0
        try:
            while self._run:
                at = 0
                while at < len(data):
                    n = proc.stdout.readinto(data[at:])
                    if not n:
                        return count
                    at += n
                count += 1
                due = steady(due, time.perf_counter(), 1 / self._fps)
                if len(self._waiting) >= WAITING:
                    continue                 # the window is busy: newer pictures matter more than a queue of old ones
                frame = QVideoFrame(fmt)
                if not frame.map(QVideoFrame.MapMode.WriteOnly):
                    continue
                for plane, part, rows in ((0, data[:size], self._h), (1, data[size:], self._h // 2)):
                    to, step = memoryview(frame.bits(plane)), frame.bytesPerLine(plane)
                    if step == self._w:
                        to[:len(part)] = part
                    else:
                        for r in range(rows):
                            to[r * step:r * step + self._w] = part[r * self._w:(r + 1) * self._w]
                frame.unmap()
                frame.setStartTime(round(due * 1e6))
                self._waiting.append(1)
                self.frameReady.emit(frame)
        except (OSError, ValueError, RuntimeError):
            pass
        finally:
            proc.kill()
            proc.wait()
        return count
