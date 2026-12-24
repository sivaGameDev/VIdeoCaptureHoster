# PyInstaller recipe for the one-file CaptureStream.exe. Use packaging/build.ps1, which also tests and zips it.
import os
import sys

ROOT = os.path.dirname(SPECPATH)
sys.path.insert(0, ROOT)
from version import VERSION

from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo,
                                                 VarStruct, VSVersionInfo)

nums = tuple(int(x) for x in VERSION.split(".")) + (0,)


def about(name, text):
    return VSVersionInfo(
    ffi=FixedFileInfo(filevers=nums, prodvers=nums),
    kids=[StringFileInfo([StringTable("040904B0", [
        StringStruct("FileDescription", text), StringStruct("ProductName", "CaptureStream"),
        StringStruct("FileVersion", VERSION), StringStruct("ProductVersion", VERSION),
        StringStruct("OriginalFilename", name),
        StringStruct("LegalCopyright", "CaptureStream contributors. GNU GPL version 3.")])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])])])

pictures = ("CaptureStream.png", "banner.jpg", "ui_chevron.png", "ui_tick.png")
a = Analysis(
    [os.path.join(ROOT, "amd_ccs.py")], pathex=[ROOT],
    datas=[(os.path.join(ROOT, "assets", n), "assets") for n in pictures]
          # CaptureStream's own Google sign-in client: only on the maintainer's PC, never in git
          + ([(os.path.join(ROOT, "oauth_client.json"), ".")] if os.path.isfile(os.path.join(ROOT, "oauth_client.json")) else []),
    hiddenimports=["ui_new"],
    excludes=["tkinter", "numpy", "PIL", "PySide6.QtWebEngineCore", "PySide6.QtQml", "PySide6.QtQuick",
              "PySide6.Qt3DCore", "PySide6.QtPdf", "PySide6.QtCharts"])
exe = EXE(PYZ(a.pure), a.scripts, a.binaries, a.datas, name="CaptureStream", console=False, upx=False,
          icon=os.path.join(ROOT, "assets", "CaptureStream.ico"), version=about("CaptureStream.exe", "CaptureStream"))

# the command line: a small program of its own, because CaptureStream.exe has no console
c = Analysis([os.path.join(ROOT, "cli.py")], pathex=[ROOT],
             excludes=["tkinter", "PySide6", "shiboken6", "numpy", "PIL", "ssl", "_ssl", "unittest", "pydoc"])
cli = EXE(PYZ(c.pure), c.scripts, c.binaries, c.datas, name="capturestream-cli", console=True, upx=False,
          icon=os.path.join(ROOT, "assets", "CaptureStream.ico"),
          version=about("capturestream-cli.exe", "CaptureStream command line"))
