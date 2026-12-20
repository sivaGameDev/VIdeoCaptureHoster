# Parts made by others

CaptureStream itself is under the GNU GPL version 3 (`LICENSE`). It contains, or is shipped with, the following.

| Part | Where | Licence |
|---|---|---|
| AMD FidelityFX Super Resolution 1 (EASU, RCAS), ported to GLSL | `fsr_view.py` | MIT, `licenses/fsr1.txt` |
| [Qt 6](https://www.qt.io) and [PySide6 / Shiboken6](https://doc.qt.io/qtforpython-6/) | in the exe | LGPL 3 or GPL 3 (the Virtual Keyboard module: GPL 3) |
| [FFmpeg](https://ffmpeg.org) libraries that come with Qt Multimedia | in the exe | LGPL 2.1 or newer |
| [Python](https://www.python.org) and what its Windows build includes (OpenSSL, libffi, expat, bzip2, xz, zlib) | in the exe | PSF licence, `licenses/python.txt`; the included libraries: <https://docs.python.org/3.12/license.html> |
| [psutil](https://github.com/giampaolo/psutil) | in the exe | BSD 3-Clause, `licenses/psutil.txt` |
| [Mesa](https://www.mesa3d.org) software OpenGL (`opengl32sw.dll`, comes with Qt) | in the exe | MIT and similar |
| [PyInstaller](https://pyinstaller.org) start-up program | in the exe | GPL 2 or newer, with an exception for the programs it packs |
| Microsoft Visual C++ runtime | in the exe | Microsoft redistributable terms |

The source code of Qt and PySide6 is at <https://download.qt.io>, and that of the FFmpeg libraries Qt ships is described at
<https://doc.qt.io/qt-6/qtmultimedia-attribution-ffmpeg.html>. Because the source of CaptureStream is public, the exe can be
rebuilt with changed versions of these libraries (`packaging/build.ps1`).

**Not included:** the `ffmpeg.exe` used for streaming and recording. You install it yourself, under its own licence. It is run
as a separate program.

H.264, H.265 and AAC may be covered by patents in some countries. CaptureStream contains no encoder of its own for these; it uses
the ones in your graphics card and in the FFmpeg you install.
