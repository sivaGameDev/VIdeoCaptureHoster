# Contributing

The main goal: **it must run smoothly on low-end PCs.** So every extra needs an off switch, starts switched off, does no work
while it is off, and has its cost measured before it is called cheap. Statistics are measured or shown as "—", never guessed.

- Run the tests with `python -m unittest discover -s tests`.
- Never put a stream key, a Google client file or a sign-in token in an issue, a log or a commit. FFmpeg's command line contains
  the stream key.
- By sending a change you agree that it is published under the GNU GPL version 3.

## Where things are

| File | What it does |
|---|---|
| `amd_ccs.py` | start-up, capture, shared code, Classic design |
| `ui_new.py`, `ui_pages.py`, `ui_widgets.py`, `theme.py` | New design |
| `render_screen.py`, `fsr_view.py` | Render Screen, FSR 1, frame generation |
| `stream_engine.py`, `stream_core.py` | the stream: app side, and the separate process that does the work |
| `live_panel.py`, `dashboard.py`, `youtube_api.py` | Go Live panel, stream dashboard, YouTube |
| `scenes.py`, `scene_editor.py` | scenes |
| `sysmon.py`, `gpus.py`, `secret_store.py` | PC statistics, graphics cards, encrypted storage |

## Publishing a release

1. Change `VERSION` in `version.py`, describe the changes in `CHANGELOG.md`, commit and push.
2. Make a tag with the same number and push it: `git tag v2.0.0`, then `git push origin v2.0.0`.
3. GitHub builds the zip and makes a **draft** release. Download the zip from the draft, try it, then press **Publish release**.
