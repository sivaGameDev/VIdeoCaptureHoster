CaptureStream
=============

1. Unzip this folder anywhere (do not run the app from inside the zip).
2. For streaming, recording and display capture, CaptureStream needs FFmpeg, which is a separate program. Either
   - open a terminal, run:   winget install Gyan.FFmpeg   and start CaptureStream again, or
   - put your own ffmpeg.exe beside CaptureStream.exe.
   Watching the capture card works without it.
3. Start CaptureStream.exe.

capturestream-cli.exe controls the app from a terminal or a script. Keep it beside CaptureStream.exe and run
capturestream-cli --help to see the commands. You do not need it to use the app.

Windows may say "Windows protected your PC", because this program is not signed. Check that you downloaded it from
the project's own GitHub page, compare the SHA-256 checksum there if you like, then choose More info > Run anyway.

To remove it, delete this folder. Recordings and screenshots stay in Videos\CaptureStream. Saved settings (and the
encrypted stream key, if you saved one) are in the Windows registry under HKEY_CURRENT_USER\Software\AMD_CCS.

Needs Windows 10 or 11, 64-bit. Free software under the GNU GPL version 3, with no warranty: see LICENSE. The source
code is on the same GitHub release page ("Source code"). Parts made by others: THIRD-PARTY-NOTICES.md.
