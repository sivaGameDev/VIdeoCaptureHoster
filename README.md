# CaptureStream

![CaptureStream](assets/banner.jpg)

A desktop app for Windows that shows a live preview from a capture card, a webcam or a screen of the PC itself, with audio.
It also streams to YouTube in H.265, records, and shows honest system usage while it runs.

## Download

1. Get `CaptureStream-<version>-windows-x64.zip` from the **Releases** page of this repository and unzip it.
2. Streaming and recording need [FFmpeg](https://ffmpeg.org), a separate program: run `winget install Gyan.FFmpeg`
   in a terminal, or put `ffmpeg.exe` beside `CaptureStream.exe`. Just watching the capture card works without it.
3. Start `CaptureStream.exe`. Nothing is installed; delete the folder to remove the app.

Needs Windows 10 or 11, 64-bit. The program is not signed, so Windows may show "Windows protected your PC": compare the
zip with its `.sha256` file if you like, then choose **More info > Run anyway**.

**Tested on one PC so far:** Ryzen 5 3400G with a Radeon RX 580 and Vega 11, Windows 11. NVIDIA and Intel encoders are
supported in the code but untested. Reports from other PCs are welcome.

## Features
- **Video source** (chosen in the Render Screen setup): any capture card or webcam Windows can see. Pick the resolution, the FPS and the
  pixel format (NV12/YUY2 raw = lowest latency, MJPEG = less USB bandwidth).
- **Display capture** (source type "Display capture"): a screen of this PC as the source, for when there is no capture card.
  60 or 30 fps, in the screen's own size or smaller. Needs FFmpeg 6 or newer. Good to know:
  - Viewers see everything on that screen, notifications and private windows too. The app never picks it by itself.
  - The sound is the chosen audio input. The PC's own sound is only there if Windows offers it as an input ("Stereo Mix").
  - It needs processor power a capture card does not: measured on the PC above, about 80% of one core at 60 fps in 1080p,
    roughly half of that at 30 fps. Nothing of it runs while another source is in use.
  - There is no Render Screen, as you already see the display: **Start display capture** runs it without a window, and Go Live
    starts it by itself. Upscaling, frame generation and the stats panel belong to the Render Screen and are off.
  - The audio input is not played on your speakers, so that your microphone does not echo; viewers hear it.
- **Audio**: choose the input (for example the capture card's own "USB3 Digital Audio") and the output
  you hear it on. There is a volume slider and a mute switch.
- **Real FPS**: the frame rate actually measured, frame time (average and max), and the signal resolution.
- **System (whole PC, live every second)**: CPU % (same figure as Task Manager), clock speed, per-core load;
  GPU % with 3D, video decode, video encode and copy engines, plus VRAM; RAM and page file; disk active time,
  read and write speed; network download and upload speed; PC uptime.
- **Fullscreen** (double-click the video or press F11; Esc to leave), **screenshot** (F12),
  **record** to MP4 (Ctrl+R). Files go to `Videos\CaptureStream`. The recording goes through the same
  encoder as the live stream (H.265 or H.264, on the GPU where possible, needs FFmpeg) with the resolution, frame rate and bitrates
  chosen in the Go live panel. While live, the file is a copy of the stream's own encode, so recording
  adds no second encode; start and stop it freely. When not live, the encoder runs just for the file; to
  stream as well, stop the recording, Go Live, then press Record again.
- **Dashboard**: the main window has no video of its own; it shows glass panels (controls, video feed,
  audio, CPU, GPU, memory, network & disk) that flow into 1–4 columns to fit the window size.
  The main window shows the Render Screen settings next to the live PC stats; **Open Render Screen** starts the output (Space also opens/closes it). Settings changed while it is open apply with **Apply changes**.
- **Render Screen**: the settings in the main window cover source type, device, resolution, FPS, format, audio in/out,
  display, window mode and the stats panel; **Open Render Screen** opens the **Render Screen** window
  (title: `Render Screen | fps | resolution`). It has a compact stats panel with capture FPS, frame time,
  1% low, longest frame, hitches, dropped frames, output, PC GPU/CPU/RAM/VRAM, hardware and graphs.
  In setup's **Stats panel** column you choose the layout (Vertical, or Horizontal: a wide bar with one column per group), the density (Compact = tight rows and small text, the default; Normal = roomier), the position (corners, top/bottom centre), the size (Auto fits the window, or 75–200%), a preset (Full, Performance, Minimal, System,
  Hardware) and tick/drag each item into the order you want; it is remembered.
  **Drag the panel with the mouse** to put it anywhere (remembered); Ctrl + mouse wheel over it resizes it.
  Keys there: H vertical/horizontal, D compact/normal, F FSR on/off, G frame generation on/off, F11 fullscreen, F2 show/hide panel, - / = smaller/bigger panel, 0 auto size, `[` / `]` less/more transparent, F12 screenshot, Ctrl+R record.
- Remembers your last device and settings. Notices when devices are plugged in or out.

## Two designs: New and Classic

Both run the same capture, stream and recording code and share every setting.

- **New** (the default): left menu with Dashboard, Capture, Audio, Streaming, Overlay (visual editor for the stats
  panel), Scenes, Performance and Settings. To go back: **Settings > Appearance > Classic design**.
- **Classic**: one window with the settings form and glass panels. To go on: **Try the new UI** at the top right.

Switching closes the Render Screen, and is refused while streaming or recording. The choice is remembered.
Files: `theme.py` (colours, style, icons), `ui_widgets.py` (reusable parts), `ui_pages.py` (the pages), `ui_new.py`
(the window). Classic is in `amd_ccs.py`, which also holds the shared code.

## Run from source

Double-click `CaptureStream.bat`. The first time, it makes a `.venv` folder and installs what the app needs
(Python 3.10 or newer is required).

## Build a release

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-build.txt
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

This runs the tests, builds the one-file exe, lets that exe check itself, and writes the zip and its checksum to
`release\`. The version comes from `version.py`. See [CONTRIBUTING.md](CONTRIBUTING.md) for publishing a release.

Put CaptureStream's `oauth_client.json` in the repository root first to build in the Google sign-in
(never commit it; see [docs/google-verification.md](docs/google-verification.md)).

## Troubleshooting: window never appears / app freezes on start
On some AMD Radeon driver installs, the driver's hotkey hook (`amdihk64.dll`) keeps a list of every
3D app launched under `HKCU\Software\AMD\HKIDs`. When that list gets large (hundreds of entries),
any app that starts Direct3D 9 (all Qt apps do) can freeze on startup. To fix it, back up the key,
then clear it (AMD Software rebuilds it as needed):

```powershell
reg export "HKCU\Software\AMD\HKIDs" "$env:USERPROFILE\Desktop\HKIDs_backup.reg"
reg delete "HKCU\Software\AMD\HKIDs" /va /f
```

## FSR 1 upscaling (optional)

Setup → **4 Screen → Upscaling: FSR 1 · Upscale + Sharpen** draws the Render Screen with AMD FidelityFX
Super Resolution 1 on the GPU (OpenGL 3.3): **EASU** upscales the capture to the size it fills on screen,
then **RCAS** sharpens it (Sharpness slider, 0–100%). If the window is not bigger than the capture there is
nothing to upscale, so only RCAS sharpening runs. The panel's **FSR 1** line shows what is happening,
e.g. `1920X1080>2560X1440` or `RCAS ONLY`. Press **F** to compare with a plain resize.

FSR only changes what the Render Screen shows (and so what OBS captures from that window); recordings
made with Ctrl+R are the raw capture. FSR 2/3/4 cannot be used here: they need the game's own motion
vectors and depth, which a capture card does not provide. EASU/RCAS are ports of AMD's MIT-licensed FidelityFX FSR 1 code
(notice in `fsr_view.py`).

## Stats inside the feed

The Render Screen draws the video and the stats panel into one OpenGL picture, so the panel is part of the
feed rather than a separate window on top. It stays visible in fullscreen, and switching windows no longer
makes it disappear. Drag it with the mouse and resize it with Ctrl + wheel, as before. If the PC has no
OpenGL 3.3, the Render Screen falls back to Qt's video widget with the panel as an overlay window.

## Go live on YouTube (optional)

The **Go live** panel in the main window streams the captured feed straight to YouTube, so no
second program is needed. It needs **FFmpeg**: install it (`winget install Gyan.FFmpeg`) or put `ffmpeg.exe`
beside the app.

- **What is sent:** the frames as they arrive from the capture device, plus the chosen audio input. Not the
  Render Screen: FSR, frame generation and the stats panel are not in the stream, and the stream does not
  change when the window is resized or fullscreen. The Render Screen has to stay open while live (closing
  it ends the stream; Space and Apply changes are blocked while live so that cannot happen by accident).
- **Encoder:** on the first Go live (or **Test encoder**) the app times this PC's encoders at the capture
  resolution and keeps the best-looking one that holds the frame rate with room to spare: H.265 on the GPU
  first (AMD, NVIDIA, Intel), then H.264 on the GPU, then H.264 on the CPU. Constant bitrate, key frame
  every 2 seconds, AAC audio.
- **Video format:** Automatic (as above), or always H.265, or always H.264. H.265 usually looks better at the same bitrate; H.264 can
  be opened by every player and editor. Recordings use the same format. If the chosen format only just keeps up, the app says so.
- **Shape:** landscape 16:9, or the middle of the picture as square 1:1 or vertical 9:16.
- **Dual output:** Go Live starts two streams at once, the landscape one and a portrait one (9:16, the middle of the picture)
  with the same title and "| Portrait" after it (the title box keeps room for that), its own size (720x1280 or 1080x1920), frame rate and bitrate. Each has its own page and chat on
  YouTube, both have the same visibility, and they end together; if the portrait stream fails, the landscape one goes on.
  Test encoder times both at once. The upload carries both: 12 + 6 Mbps needs about 27 Mbps. Recordings are of the landscape
  stream. Without the Google sign-in it needs a second, different stream key.
- **Scale** (portrait pictures): how much of the height the game fills, in the middle. 100% cuts off the most at the sides (a
  third of the width is left); 75% shows 42% of the width, 65% about half, **Whole game** all of it. **Empty space** above and
  below is the blurred game, or black. Waiting scenes are scaled the same way.
- **Resolution:** same as the capture, or 1440p / 1080p / 720p / 480p. Larger than the capture adds no detail.
- **Frame rate:** same as the capture, or 60 / 50 / 48 / 30 / 24. Never raised above the capture's rate;
  rates that do not divide it evenly (48 from 60) look less smooth.
- **Video bitrate:** 3 to 20 Mbps. Higher looks cleaner in fast motion and needs about 1.5x that upload speed.
- **Audio bitrate:** 96 to 320 kbps (AAC, stereo, 48 kHz).
- **Smooth under load:** the stream runs in its own process (you will see a second CaptureStream and an ffmpeg
  in Task Manager while live), so drawing the window cannot hold it up. Frames wait 0.2 s in a timing buffer
  so a late one still gets its place, and about 20 s of encoded stream can wait for a slow network before
  anything is dropped.
- **End stream:** everything captured up to the click is still sent, also what waits for a slow connection; then the
  app disconnects. With the YouTube sign-in it closes the broadcast only after the viewers' delay (30 s normal, 15 s
  low, 8 s ultra-low), so that they see the end too; **Close now** skips that wait. With a stream key YouTube
  closes the broadcast itself.
- **Direct stream (core source only):** on by default. The captured picture goes straight to the encoder
  exactly as it comes from the capture device and is encoded once; the logo and scene options are hidden.
  Untick it to use the extras below. There is no canvas and no second encode in either mode.
- **Logo:** an image (PNG with transparency works best) drawn in a corner of the stream picture, with a
  size and opacity. Viewers only: it is not drawn on the Render Screen. Fixed for the whole stream.
- **Logo on the other scenes:** each scene has its own: on or off (tick **Logo** on its card on the Scenes page),
  and in the scene editor its image, place, size and opacity. "Same as on the game" keeps the corner logo.
  It can be changed while live.
- **Scene:** what the viewers see. GAME FEED, STARTING SOON, BE RIGHT BACK, STREAM ENDING, CUSTOM IMAGE or
  VIDEO (untick Direct stream to use them). You keep seeing the game on the Render Screen. Scenes can be
  switched while live and mute the game sound unless you untick that. Choose a scene before Go Live to start
  the stream with it.
- **Edit…** beside the scene opens the scene editor, with a preview: title, line of text, colours, and a
  background that can be a picture or a video (**Loop** on: it starts again; off: it plays once and its last
  picture stays); looping music with its volume; and a countdown
  (1 to 60 minutes) for any scene. The timer is always drawn on top of everything else. It starts when the
  scene goes on air and stays at 00:00 (you switch to the game yourself). The VIDEO scene shows your file
  as it is, without a title. A video needs a moment to start; until then viewers see the scene without it.
  Changes to a scene that is on air are sent with "Show changes to viewers". A video plays with its own
  sound, or with the music if you choose some; either replaces the game's sound.
  Use only music and videos you have the rights to.
- **YouTube page** (there while you are signed in; in the classic design **YouTube details…**): title, visibility,
  description, tags, thumbnail (JPG or PNG up to 2 MB), audience ("made for kids"), category, playlist, languages, translated
  titles, licence, paid promotion, altered content, embedding, likes, delay (normal / low / ultra-low), rewind (DVR). It is
  saved as you type and used by the next Go Live; **Apply to live stream** sends it to what is live now. While live, each
  stream has its own watch page, chat, control room and link. **Ads** shows only for channels that YouTube allows ads on.
  **Scheduled streams**: create an upcoming stream for a date and time (with Dual output, both), pick one with **Use for
  next Go Live**, or delete it. If YouTube refuses one detail, the stream still starts and the app says which.
- The encoder is tested again for each stream resolution and frame rate, and these choices lock while live.
- **Panel figures:** frames per second and Mbps actually sent, plus "repeated" (a frame was late, the
  previous one was sent again) and "skipped" (the encoder was behind, a frame was not sent).

Two ways to connect:

1. **Stream key (recommended):** paste the key from YouTube Studio (Go live → Stream). Title and visibility are then
   whatever is set in YouTube Studio.
2. **YouTube account (optional):** sign in once and the app creates each broadcast itself with your **title** and
   **visibility: Private** (only you; the default), **Unlisted** (anyone with the link) or **Public**.
   A private or unlisted stream does not appear on the channel. Visibility can be changed while live, and
   going public always asks first. The broadcast starts when the stream arrives and ends when it stops.

**Sign in with Google** is built into the release build. Google has not approved the app yet, so it may show a
warning, and only 100 people in total can sign in; a stream key has no such limit. When you sign in, your browser opens Google's page, you
approve, and the app never sees your password. CaptureStream asks only for permission to manage your live
broadcasts; see the [privacy policy](https://sivagamedev.github.io/VIdeoCaptureHoster/privacy.html).

Running from source has no built-in sign-in; there, **Set up Google sign-in…** takes a client from your own
Google Cloud project (YouTube Data API v3 enabled, a **Desktop app** OAuth client, and the project published so
the sign-in is not ended after 7 days).

Live streaming must be enabled on the channel (youtube.com/features; the first activation takes about a day).

The stream key, your own Google client (if any) and the sign-in token are stored encrypted for this Windows user
(Windows DPAPI) and are never written to logs or shown on screen. **Sign out** revokes the app's access.

### Kick

**Stream to** sends the stream to YouTube, to Kick, or to **YouTube and Kick** at once (with Dual output, that is three streams).

- **Server URL and stream key:** copy both from [Kick's dashboard](https://dashboard.kick.com/stream), Channel → Stream URL and Key.
  Title and category are then set on Kick.
- **Sign in with Kick:** brings the server URL and key in by itself, and lets you set title, category and up to 10 tags, also while
  live. Kick's sign-in needs a client secret, which an open program cannot keep, so you make your own Kick app once: Kick →
  Settings → Developer, redirect URL `http://localhost:47825/callback`, with permission to read and change the channel and to
  read the stream key ([Kick's guide](https://docs.kick.com/getting-started/kick-apps-setup)). Its ID and secret are stored like
  the stream key.
- **What Kick gets:** landscape H.264 at a constant bitrate, at most 1080p60 and 8 Mbps, because
  [Kick takes nothing else](https://help.kick.com/en/articles/7066931-how-to-stream-on-kick-com). Beside YouTube it is an encode of
  its own; Test encoder times all streams together. 12 Mbps to YouTube and 7.5 to Kick need about 29 Mbps of upload.
- If Kick fails, YouTube goes on. If the YouTube stream ends, Kick ends too. Recordings are of the YouTube stream, or of Kick's
  when that is the only one.
- In the Kick Partner Program, turn on Multistreaming in Kick's dashboard while you are also on YouTube
  ([Kick's rules](https://help.kick.com/en/articles/11091744-multistreaming-on-the-kick-partner-program)).

### Command line

`capturestream-cli.exe`, beside `CaptureStream.exe`, controls the app from a terminal or a script (from source: `python cli.py`).

```
capturestream-cli open                     start the app
capturestream-cli set title "GTA 6 night"  change a setting; `settings` lists them, `settings NAME` shows the choices
capturestream-cli live                     go live, and wait until it is
capturestream-cli scene brb                game, starting, brb, ending, image or video
capturestream-cli record start             record stop prints the file
capturestream-cli status --watch           --json for scripts
capturestream-cli end                      end the stream
```

The whole YouTube page works too, once you are signed in inside the app:

```
capturestream-cli set description --file text.txt      a description of several lines
capturestream-cli set thumbnail cover.png              also: playlist, made-for-kids, title-language, licence, ads ...
capturestream-cli translate es --title "Noche de GTA"  title in another language
capturestream-cli schedule add "2027-01-31 20:00"      also: schedule list, use ID, delete ID
capturestream-cli set kick-category "Grand Theft Auto VI"
capturestream-cli apply                                send changes to the stream that is live now
```

There is also `ads break|pause`, `capture start|stop`, `screenshot`, `key youtube|portrait|kick`, `test-encoder` and `close`; `--help` explains each.

- It uses the app's own settings, checks and locks. A stream that everyone can see (public on YouTube, or Kick) needs `--yes`,
  and so does deleting a scheduled stream.
- AI agents can use it: `settings --json` and `status --json` are made for programs. Tell your agent to ask you before it adds
  `--yes`, and before it answers made-for-kids, paid-promotion, altered-content or ads, because those answers are yours to give.
- `key` asks for the stream key without showing it, or reads it from a pipe, so it does not end up in the terminal's history. A
  key can be set but never read.
- Commands go through a named pipe that only your own Windows user on this PC can open. Nothing listens on the network.
- Exit codes: 0 done, 1 refused or failed (the text says why), 2 wrong command, 3 the app is not open.

### Encoding GPU

With more than one graphics card, choose which one encodes the stream and the recordings. **Automatic** tries the
dedicated card first, then the one built into the processor. Without a choice FFmpeg takes the first card of Windows'
list, which can be the slow one. Tested with AMD cards; NVIDIA and Intel use the same list but are untested.

### Drawing GPU and GPU shown

- **Drawing GPU** (Capture page): the card that draws the Render Screen, FSR and frame generation. *Auto* uses the card
  the chosen display is connected to, which is the smoothest. A card needs a connected screen to be chosen: Windows
  gives OpenGL the card of the screen a window starts on, so the app starts the window there and then moves it.
- **GPU shown** (Overlay page): whose load, video memory and name the GPU statistics show, in the whole app.

### Bitrate mode

- **Constant (CBR)**, recommended for live: about the same amount of data every second, quiet scenes included.
- **Variable (VBR)**: quiet pictures use much less, busy ones up to 1.5x the video bitrate. Good for recordings.

The limits (a 1 second buffer for constant, 1.5x peak for variable) are the ones OBS Studio uses.

### Viewers see the video stop and load

- Choose **12 Mbps** (what YouTube advises for H.265 at 1080p60).
- In YouTube Studio, set the stream's latency to **Normal**. Low and ultra-low latency make loading more likely.
- The panel warns when the internet upload is not keeping up. The Mbps and MB shown while live are what has really
  left the PC: the app sends the stream itself (`Uploader` in `stream_core.py`), FFmpeg only encodes it.

## Frame generation (optional)

Setup → **4 Screen → Frame gen: ON · Match screen Hz** fills a high-refresh screen from a 60 FPS card.
On the GPU it measures the motion between the last two captured frames (block matching at 1/16, 1/8
and 1/4 size, up to about 160 px per frame, helped by the previous frame's motion and sub-pixel refined)
and draws in-between pictures at the monitor's refresh rate. At motion edges each pixel also tries its
neighbours' motion and keeps whichever lines the two frames up best, which avoids pixels being dragged
along by the wrong object. e.g. 60 → 144 on a 144 Hz screen. Press **G** to switch it on/off.

These are generated pictures, not frames from the card: the **FRAME GEN** panel line shows both numbers
(e.g. `60 > 142 FPS`), and the FPS line keeps showing the real capture rate. It adds one captured frame
of delay (about 17 ms at 60 FPS), and fast motion or things appearing from behind others can smear.
On a 60 Hz screen there is nothing to gain: it switches itself off there and the panel says so.

## Licence

CaptureStream is free software under the [GNU General Public License, version 3](LICENSE). It comes with no warranty.
Parts made by others are listed in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). CaptureStream is not connected with
or endorsed by YouTube, Google, Kick, AMD, NVIDIA, Intel or OBS.
