# SPDX-License-Identifier: GPL-3.0-only
"""Whole-PC system monitor for CaptureStream: CPU, GPU, RAM, disk and network.

Uses the same Windows performance counters Task Manager uses, so the numbers
describe the entire computer (every process), not just this app. GPU usage
works for AMD, NVIDIA and Intel GPUs.
"""
import ctypes
import threading
import time
from ctypes import wintypes

import psutil
from PySide6.QtCore import QObject, Signal

from gpus import list_gpus
PDH_FMT_DOUBLE = 0x00000200
PDH_FMT_NOCAP100 = 0x00008000
PDH_MORE_DATA = 0x800007D2


class _FmtValue(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("longValue", ctypes.c_long),
                    ("doubleValue", ctypes.c_double),
                    ("largeValue", ctypes.c_longlong)]
    _fields_ = [("CStatus", wintypes.DWORD), ("u", _U)]


class _FmtItem(ctypes.Structure):
    _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", _FmtValue)]


class _PdhCounterSet:
    """PDH counters (wildcards allowed) read as {instance_name: value}."""

    def __init__(self, paths):
        self.ok = False
        try:
            self.pdh = ctypes.WinDLL("pdh")
        except OSError:
            return
        self.query = ctypes.c_void_p()
        if self.pdh.PdhOpenQueryW(None, None, ctypes.byref(self.query)) != 0:
            return
        self.counters = {}
        for key, path in paths.items():
            h = ctypes.c_void_p()
            if self.pdh.PdhAddEnglishCounterW(self.query, ctypes.c_wchar_p(path), None, ctypes.byref(h)) == 0:
                self.counters[key] = h
        self.ok = bool(self.counters)
        if self.ok:
            self.pdh.PdhCollectQueryData(self.query)

    def read(self):
        if not self.ok:
            return {}
        self.pdh.PdhCollectQueryData(self.query)
        out = {}
        for key, h in self.counters.items():
            size = wintypes.DWORD(0)
            count = wintypes.DWORD(0)
            fmt = PDH_FMT_DOUBLE | PDH_FMT_NOCAP100
            r = self.pdh.PdhGetFormattedCounterArrayW(h, fmt, ctypes.byref(size), ctypes.byref(count), None)
            if (r & 0xFFFFFFFF) != PDH_MORE_DATA or size.value == 0:
                out[key] = {}
                continue
            buf = (ctypes.c_byte * size.value)()
            r = self.pdh.PdhGetFormattedCounterArrayW(h, fmt, ctypes.byref(size), ctypes.byref(count), buf)
            vals = {}
            if r == 0:
                items = ctypes.cast(buf, ctypes.POINTER(_FmtItem))
                for i in range(count.value):
                    it = items[i]
                    if it.FmtValue.CStatus in (0, 1):  # valid / new data
                        vals[it.szName] = it.FmtValue.u.doubleValue
            out[key] = vals
        return out


def _gpu_info_from_registry():
    """Return (name, total_vram_bytes) of the GPU with the most VRAM."""
    best = ("GPU", 0)
    try:
        import winreg
        base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as root:
            for i in range(64):
                try:
                    sub = winreg.EnumKey(root, i)
                except OSError:
                    break
                try:
                    with winreg.OpenKey(root, sub) as k:
                        name = winreg.QueryValueEx(k, "DriverDesc")[0]
                        try:
                            mem = int(winreg.QueryValueEx(k, "HardwareInformation.qwMemorySize")[0])
                        except OSError:
                            raw = winreg.QueryValueEx(k, "HardwareInformation.MemorySize")[0]
                            mem = int.from_bytes(raw, "little") if isinstance(raw, bytes) else int(raw)
                        if mem > best[1]:
                            best = (name, mem)
                except OSError:
                    continue
    except Exception:
        pass
    return best


class SystemMonitor(QObject):
    """Samples whole-PC stats on a background thread and emits them every interval."""

    updated = Signal(dict)

    def __init__(self, interval=1.0, parent=None):
        super().__init__(parent)
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="sysmon", daemon=True)
        self.gpu_name, self.vram_total = _gpu_info_from_registry()
        self.gpu_id = ""                     # gpus.list_gpus() id of the card to show; "": the dedicated one
        self._cards, self._cards_t = [], 0.0

    def _card(self, seen):
        """The card whose figures are shown. seen: the counters' card numbers; they change when a driver restarts."""
        for again in (False, True):
            if not self._cards or again:
                if self._cards_t and time.monotonic() - self._cards_t < 10:
                    break
                self._cards, self._cards_t = list_gpus(), time.monotonic()
            card = next((g for g in self._cards if g["id"] == self.gpu_id), None) or next(iter(self._cards), None)
            if card and (not seen or any(card["luid"] in s.lower() for s in seen)):
                return card
        return None

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self):
        pdh = _PdhCounterSet({
            "engine": r"\GPU Engine(*)\Utilization Percentage",
            "vram": r"\GPU Adapter Memory(*)\Dedicated Usage",
            "shared": r"\GPU Adapter Memory(*)\Shared Usage",
            "cpu_util": r"\Processor Information(_Total)\% Processor Utility",
            "cpu_perf": r"\Processor Information(_Total)\% Processor Performance",
            "disk_idle": r"\PhysicalDisk(*)\% Idle Time",
        })
        try:
            f = psutil.cpu_freq()
            base_mhz = (f.max or f.current) if f else 0
        except Exception:
            base_mhz = 0
        psutil.cpu_percent(None)
        psutil.cpu_percent(None, percpu=True)
        last_t = time.perf_counter()
        net0 = psutil.net_io_counters()
        disk0 = psutil.disk_io_counters()
        while not self._stop.wait(self.interval):
            try:
                now = time.perf_counter()
                dt = max(1e-3, now - last_t)
                last_t = now
                c = pdh.read()
                vm = psutil.virtual_memory()
                sw = psutil.swap_memory()
                cores = psutil.cpu_percent(None, percpu=True)
                cpu = psutil.cpu_percent(None)
                util = c.get("cpu_util", {}).get("_Total")
                if util is not None:
                    cpu = min(100.0, util)  # same figure Task Manager shows
                perf = c.get("cpu_perf", {}).get("_Total")
                net1, disk1 = psutil.net_io_counters(), psutil.disk_io_counters()
                data = {
                    "cpu": cpu,
                    "cpu_cores": cores,
                    "cpu_mhz": base_mhz * perf / 100.0 if (perf and base_mhz) else base_mhz,
                    "procs": len(psutil.pids()),
                    "ram": vm.percent,
                    "ram_used": vm.used,
                    "ram_total": vm.total,
                    "ram_avail": vm.available,
                    "swap_used": sw.used,
                    "swap_total": sw.total,
                    "gpu": None,
                    "gpu_engines": {},
                    "gpu_name": self.gpu_name,
                    "vram_used": None,
                    "vram_total": self.vram_total,
                    "shared_used": None,
                    "net_down": (net1.bytes_recv - net0.bytes_recv) / dt if (net0 and net1) else 0,
                    "net_up": (net1.bytes_sent - net0.bytes_sent) / dt if (net0 and net1) else 0,
                    "disk_read": (disk1.read_bytes - disk0.read_bytes) / dt if (disk0 and disk1) else 0,
                    "disk_write": (disk1.write_bytes - disk0.write_bytes) / dt if (disk0 and disk1) else 0,
                    "disk_active": None,
                    "uptime": time.time() - psutil.boot_time(),
                }
                net0, disk0 = net1, disk1
                card = self._card(c.get("vram"))
                if card:
                    data["gpu_name"], data["vram_total"] = card["name"], card["vram"]

                    def mine(values):
                        return {k: v for k, v in (values or {}).items() if card["luid"] in k.lower()}
                    c.update({k: mine(c.get(k)) for k in ("engine", "vram", "shared")})
                    if not c["engine"] and c["vram"]:
                        data["gpu"] = 0.0    # no program uses this card at all
                eng = c.get("engine")
                if eng:
                    # Sum every process per physical engine; GPU load = busiest engine (Task Manager rule).
                    per_engine, etype_of = {}, {}
                    for name, v in eng.items():
                        if "_luid_" not in name or "_engtype_" not in name:
                            continue
                        key, etype = name.split("_luid_", 1)[1].split("_engtype_", 1)
                        per_engine[key] = per_engine.get(key, 0.0) + v
                        etype_of[key] = etype
                    by_type = {}
                    for key, v in per_engine.items():
                        t = etype_of[key]
                        by_type[t] = max(by_type.get(t, 0.0), min(100.0, v))
                    data["gpu"] = max(by_type.values()) if by_type else 0.0
                    data["gpu_engines"] = by_type
                if c.get("vram"):
                    data["vram_used"] = max(c["vram"].values())
                if c.get("shared"):
                    data["shared_used"] = max(c["shared"].values())
                idle = {k: v for k, v in c.get("disk_idle", {}).items() if k != "_Total"}
                if idle:
                    data["disk_active"] = max(0.0, min(100.0, 100.0 - min(idle.values())))
                self.updated.emit(data)
            except Exception as e:  # never kill the monitor thread
                print("sysmon error:", e)
                time.sleep(1)


def hardware_info():
    """Static hardware summary: CPU name/threads/clock, RAM size/speed/sticks, GPU name/VRAM."""
    import json
    import subprocess
    info = {"cpu_name": "", "threads": psutil.cpu_count() or 0, "cpu_ghz": 0.0,
            "ram_total": psutil.virtual_memory().total, "ram_mts": 0, "ram_sticks": 0,
            "gpu_name": "", "vram_total": 0}
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            info["cpu_name"] = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
            info["cpu_ghz"] = winreg.QueryValueEx(k, "~MHz")[0] / 1000.0
    except Exception:
        pass
    try:
        f = psutil.cpu_freq()
        if f and f.max:
            info["cpu_ghz"] = f.max / 1000.0
    except Exception:
        pass
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Get-CimInstance Win32_PhysicalMemory | Select-Object Capacity,ConfiguredClockSpeed,Speed | ConvertTo-Json"],
            capture_output=True, text=True, timeout=15, creationflags=0x08000000)  # CREATE_NO_WINDOW
        sticks = json.loads(out.stdout or "[]")
        if isinstance(sticks, dict):
            sticks = [sticks]
        info["ram_sticks"] = len(sticks)
        speeds = [s.get("ConfiguredClockSpeed") or s.get("Speed") or 0 for s in sticks]
        info["ram_mts"] = max(speeds) if speeds else 0
    except Exception:
        pass
    info["gpu_name"], info["vram_total"] = _gpu_info_from_registry()
    return info
