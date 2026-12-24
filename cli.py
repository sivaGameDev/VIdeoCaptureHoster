# SPDX-License-Identifier: GPL-3.0-only
"""capturestream-cli: control the CaptureStream app from a terminal or a script.

It talks to the running app through a named pipe that only the same Windows user can open (command_link.py).
Uses nothing but Python itself, so that the built program is small and starts at once.
"""
import argparse
import getpass
import json
import os
import re
import subprocess
import sys
import threading
import time

from version import VERSION

PIPE = "CaptureStream.commands." + (os.environ.get("USERNAME") or "user")
OK, FAILED, USAGE, NOT_RUNNING = 0, 1, 2, 3
SCENES = ("game", "starting", "brb", "ending", "image", "video")
EXAMPLES = """examples:
  capturestream-cli open                     start the app
  capturestream-cli set title "GTA 6 night"  title of the next stream
  capturestream-cli set visibility private
  capturestream-cli live                     go live (public or Kick needs --yes)
  capturestream-cli scene brb                BE RIGHT BACK
  capturestream-cli record start
  capturestream-cli status --watch
  capturestream-cli end

for AI agents:
  `settings --json` and `status --json` are easy to read. Never add --yes, and never set made-for-kids, paid-promotion,
  altered-content or ads, unless the user told you to for this stream. The user signs in to Google and Kick in the app.

exit codes: 0 done, 1 refused or failed, 2 wrong command, 3 the app is not open"""


class NotRunning(Exception):
    pass


class Failed(Exception):
    pass


def ask(do, wait=15, **more):
    """Send one command; returns the app's answer. Raises Failed when the app refuses."""
    out = {}

    def talk():
        end = time.monotonic() + 3
        while True:
            try:
                with open(rf"\\.\pipe\{PIPE}", "r+b", buffering=0) as p:
                    p.write(json.dumps(dict(more, do=do)).encode() + b"\n")
                    data = b""
                    while not data.endswith(b"\n"):
                        got = p.read(65536)
                        if not got:
                            break
                        data += got
                out["answer"] = json.loads(data)
                return
            except FileNotFoundError:
                out["error"] = NotRunning()
                return
            except (OSError, ValueError) as e:          # another command is being answered: a moment later
                out["error"] = Failed(f"The app did not answer: {e}")
                if time.monotonic() > end:
                    return
                time.sleep(0.05)
    t = threading.Thread(target=talk, daemon=True)
    t.start()
    t.join(wait)
    if "answer" in out:
        if not out["answer"].get("ok"):
            raise Failed(out["answer"].get("message") or "The app refused.")
        return out["answer"]
    raise out.get("error") or Failed("The app does not answer. It may be busy.")


def job(do, **more):
    """A command that YouTube or Kick has to answer: wait for that answer. Returns what `job` told."""
    got = ask(do, **more)
    if not got.get("job"):
        return got
    end = time.monotonic() + 180
    while time.monotonic() < end:
        time.sleep(0.15)
        j = ask("job")
        if not j["running"]:
            if not j["good"]:
                raise Failed(j["message"] or "It did not work.")
            return j
    raise Failed("No answer after 3 minutes. Look in the app how it goes.")


def text_from(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return f.read().rstrip("\n")
    except (OSError, UnicodeDecodeError) as e:
        raise Failed(f"Could not read {path}: {e}") from None


def until(done, seconds, show=None):
    """Follow the app's status until done(status). None: it took too long."""
    end, last = time.monotonic() + seconds, ""
    while time.monotonic() < end:
        s = ask("status")
        if done(s):
            return s
        line = show(s).splitlines()[0] if show and show(s) else ""
        if line != last and line:
            print(f"  {line}", file=sys.stderr)
            last = line
        time.sleep(0.4)
    return None


def clock(s):
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def report(s):
    """The status in words."""
    place = {"youtube": "YouTube", "kick": "Kick", "both": "YouTube and Kick"}[s["stream_to"]]
    rows = [("State", s["state"].upper() + (f"  {clock(s['seconds'])}" if s["state"] == "live" else "")),
            ("Stream to", place + (" + portrait" if s["portrait"] else "")), ("Title", s["title"])]
    if s["state"] == "live":
        rows += [("Visibility", s["visibility"] or "set on the website"), ("Sending", f"{s['fps']:.0f} fps, {s['kbps'] / 1000:.1f} Mbps, "
                 f"{s['sent_mb']:.0f} MB sent"), ("Frames", f"{s['repeated']} repeated, {s['skipped']} skipped")]
        rows += [("Also", ln) for ln in (s["portrait_line"], s["kick_line"], s["youtube_line"]) if ln]
        rows += [("Link", x) for x in s["links"]]
    rows += [("Scene", s["scene_name"]), ("Capture", f"{s['source']}, {s['capture']}" if s["capturing"] else "stopped"),
             ("Recording", "yes" if s["recording"] else "saving the file" if s["saving"] else "no")]
    if s["scheduled"]:
        rows.append(("Next", f"goes to the scheduled stream “{s['scheduled']}”"))
    if s["last_recording"]:
        rows.append(("Last file", s["last_recording"]))
    if s["state"] != "live" and s["message"]:
        rows.append(("Message", s["message"]))
    return "\n".join(f"{n + ':':12}{str(v).replace(chr(10), chr(10) + ' ' * 12)}" for n, v in rows)


# ---------------------------------------------------- commands
def do_open(_a):
    try:
        ask("show")
        print("CaptureStream is already open.")
        return OK
    except NotRunning:
        pass
    if getattr(sys, "frozen", False):
        app = [os.path.join(os.path.dirname(sys.executable), "CaptureStream.exe")]
    else:
        app = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "amd_ccs.py")]
    if not os.path.isfile(app[-1]):
        raise Failed(f"CaptureStream.exe is not beside this program ({os.path.dirname(app[-1])}). Open it yourself.")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI"))}       # it unpacks its own files
    subprocess.Popen(app, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    end = time.monotonic() + 60
    while time.monotonic() < end:
        time.sleep(0.4)
        try:
            print(f"CaptureStream {ask('status')['version']} is open.")
            return OK
        except NotRunning:
            pass
    raise Failed("CaptureStream did not open within a minute.")


def do_status(a):
    while True:
        s = ask("status")
        s.pop("ok", None)
        text = json.dumps(s, ensure_ascii=False) if a.json else report(s)
        print(text + ("\n" if a.watch and not a.json else ""), flush=True)
        if not a.watch:
            return OK
        time.sleep(2)


def do_live(a):
    ask("live", yes=a.yes)
    if a.no_wait:
        print("Starting.")
        return OK
    s = until(lambda s: s["state"] in ("live", "offline"), 180, lambda s: s["message"])
    if s is None:
        raise Failed("Not live after 3 minutes. The app keeps trying; `status` shows how it goes.")
    if s["state"] != "live":
        raise Failed(s["message"] or "The stream did not start.")
    print("\n".join(["LIVE", *s["links"]]))
    return OK


def do_end(a):
    ask("end", now=a.now)
    if a.now and not a.no_wait:              # skip the wait for viewers who are some seconds behind
        s = until(lambda s: s["state"] in ("finishing", "offline"), 150)
        if s and s["state"] == "finishing":
            ask("end", now=True)
    if not a.no_wait:
        s = until(lambda s: s["state"] == "offline", 240, lambda s: s["message"])
        if s is None:
            raise Failed("Still ending. `status` shows how it goes.")
        print(s["message"] or "Ended.")
    return OK


def do_capture(a):
    ask("capture", on=a.what == "start", wait=60)
    print("Capture started." if a.what == "start" else "Capture stopped.")
    return OK


def do_scene(a):
    print(ask("scene", name=a.name)["message"])
    return OK


def do_record(a):
    if a.what == "start":
        ask("record", on=True)
        s = until(lambda s: s["recording"] or s["state"] == "offline", 180, lambda s: s["message"])
        if not s or not s["recording"]:
            raise Failed(ask("status")["message"] or "The recording did not start.")
        print("Recording.")
        return OK
    before = ask("status")["last_recording"]
    ask("record", on=False)
    s = until(lambda s: not s["recording"] and s["last_recording"] != before, 300)
    if not s:
        raise Failed("The file is not ready yet. `status` shows it when it is.")
    print(s["last_recording"])
    return OK


def do_screenshot(_a):
    print(ask("screenshot")["message"])
    return OK


def do_settings(a):
    if a.name == "playlist":
        job("playlists")
    got = ask("settings")["settings"]
    if a.name:
        got = [s for s in got if s["name"] == a.name]
        if not got:
            raise Failed(f"No setting called “{a.name}”. `settings` lists them.")
    if a.json:
        print(json.dumps(got, ensure_ascii=False))
        return OK
    for s in got:
        value = s["value"].replace("\n", " ")
        if s["name"] in ("category", "playlist"):                      # codes of YouTube: say what they mean
            value = dict(s["choices"]).get(s["value"], "") or value
        print(f"{s['name']:21}{value[:60] + ('…' if len(value) > 60 else ''):24} {s['about']}")
        if a.name:
            for key, text in s["choices"]:
                print(f"    {key:17}{text}")
    return OK


def do_set(a):
    if bool(a.value) == bool(a.file):
        raise Failed("Give a value, or --file with a text file that holds it.")
    value = text_from(a.file) if a.file else " ".join(a.value)
    if a.name in ("logo", "thumbnail") and value.lower() != "none":
        value = os.path.abspath(value)       # seen from this terminal, not from the app
    if a.name == "playlist":
        job("playlists")
    got = job("set", name=a.name, value=value, yes=a.yes)
    print(f"{a.name} = {got['value']}" if "value" in got else got["message"])
    if got.get("note"):
        print(got["note"], file=sys.stderr)
    return OK


def do_translate(a):
    if not a.lang:
        for t in ask("translate")["texts"]:
            print(f"{t['language']:8}{t['title']}")
        return OK
    print(ask("translate", lang=a.lang, title=a.title, description=text_from(a.file) if a.file else a.description,
              remove=a.remove)["message"])
    return OK


def do_apply(_a):
    s = ask("status")
    todo = (["youtube"] if s["visibility"] else []) + (["kick"] if s["stream_to"] != "youtube" and s["signed_in"]["kick"] else [])
    if s["state"] != "live" or not todo:
        raise Failed("Nothing is live that this app can change: it needs a live stream and the sign-in.")
    bad = False
    for name in todo:                        # one that fails must not keep the other from its update
        try:
            print(job("apply", name=name)["message"])
        except Failed as e:
            print(e, file=sys.stderr)
            bad = True
    return FAILED if bad else OK


def do_ads(a):
    print(job("ads", what=a.what)["message"])
    return OK


def do_schedule(a):
    if a.what == "add":
        print(job("schedule-add", when=a.when, hours=a.hours, yes=a.yes)["message"])
        return OK
    if a.what == "use" and a.id == "none":
        print(ask("schedule-use", id="none")["message"])
        return OK
    rows = job("schedule-list")["data"]
    if a.what == "list":
        if a.json:
            print(json.dumps(rows, ensure_ascii=False))
        else:
            for r in rows:
                print(f"{r['id']}  {r['start'] or 'no time':16}  {r['visibility']:8}  {r['title']}"
                      + (" + portrait" if r["portrait"] else "") + ("  <- next live" if r["next"] else ""))
            if not rows:
                print("No scheduled streams.")
        return OK
    more = {"yes": a.yes} if a.what == "delete" else {}
    print(job("schedule-" + a.what, id=a.id.removeprefix("id="), **more)["message"])
    return OK


def do_key(a):
    """Typed unseen or piped in, never as an argument: those stay in the terminal's history."""
    if a.remove:
        value = ""
    else:
        value = getpass.getpass("Stream key (not shown): ") if sys.stdin.isatty() else sys.stdin.readline()
        if not value.strip():
            raise Failed("No key was given.")
    print(ask("key", name=a.name, value=value)["message"])
    return OK


def do_test_encoder(_a):
    ask("test-encoder")
    s = until(lambda s: s["state"] != "preparing", 300, lambda s: s["encoder_test"])
    text = s["encoder_test"] if s else "The test takes unusually long."
    if not s or "✕" in text:
        raise Failed(text)
    print(text)
    return OK


def do_close(a):
    ask("close", yes=a.yes)
    print("Closing.")
    return OK


def parser():
    p = argparse.ArgumentParser(prog="capturestream-cli", description="Control the CaptureStream app from a terminal or a script.",
                                epilog=EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"capturestream-cli {VERSION}")
    sub = p.add_subparsers(dest="command", metavar="COMMAND", required=True)

    def add(name, fn, about):
        c = sub.add_parser(name, help=about, description=about)
        c.set_defaults(fn=fn)
        return c

    def yes(c, about):
        c.add_argument("--yes", action="store_true", help=about)
    add("open", do_open, "start the app, or bring its window to the front")
    c = add("status", do_status, "what the app is doing")
    c.add_argument("--json", action="store_true", help="for scripts")
    c.add_argument("--watch", action="store_true", help="again every 2 seconds, until Ctrl+C")
    c = add("capture", do_capture, "start or stop the capture, with the settings chosen in the app")
    c.add_argument("what", choices=("start", "stop"))
    c = add("live", do_live, "go live with the app's settings")
    yes(c, "go live even if everyone can see it (public on YouTube, or Kick)")
    c.add_argument("--no-wait", action="store_true", help="do not wait until it is live")
    c = add("end", do_end, "end the stream")
    c.add_argument("--now", action="store_true", help="do not wait for viewers who are some seconds behind")
    c.add_argument("--no-wait", action="store_true", help="do not wait until it has ended")
    c = add("scene", do_scene, "what viewers see: " + ", ".join(SCENES))
    c.add_argument("name")
    c = add("record", do_record, "start or stop recording")
    c.add_argument("what", choices=("start", "stop"))
    add("screenshot", do_screenshot, "save a picture of the game")
    c = add("settings", do_settings, "show the settings, or one of them with its choices")
    c.add_argument("name", nargs="?")
    c.add_argument("--json", action="store_true", help="for scripts")
    c = add("set", do_set, "change a setting: set title My stream")
    yes(c, "also when it makes a live stream public")
    c.add_argument("name")
    c.add_argument("value", nargs="*")
    c.add_argument("--file", help="a text file that holds the value, for a description of several lines")
    c = add("translate", do_translate, "title and description in another language; without a language: list them")
    c.add_argument("lang", nargs="?", metavar="LANGUAGE", help="es, de, hi, ...")
    c.add_argument("--title")
    c.add_argument("--description")
    c.add_argument("--file", help="a text file that holds the description")
    c.add_argument("--remove", action="store_true")
    add("apply", do_apply, "send changed title and details to the stream that is live now")
    c = add("ads", do_ads, "an ad break now, or no automatic ads for 10 minutes")
    c.add_argument("what", choices=("break", "pause"))
    c = add("schedule", do_schedule, "scheduled YouTube streams: list, add, use, delete")
    c.set_defaults(what="list", json=False)
    what = c.add_subparsers(dest="what", metavar="WHAT", required=True)
    x = what.add_parser("list", help="show them")
    x.add_argument("--json", action="store_true", help="for scripts")
    x = what.add_parser("add", help="schedule one with the current title and details")
    x.add_argument("when", help='in this PC\'s time: "2027-01-31 20:00"')
    x.add_argument("--hours", type=int, default=0, help="planned length")
    yes(x, "also when it shows on the channel to everyone")
    x = what.add_parser("use", help="the next `live` sends to it; `none`: create a new stream again")
    x.add_argument("id")
    x = what.add_parser("delete", help="delete it from the channel; cannot be undone")
    x.add_argument("id")
    yes(x, "really delete it")
    c = add("key", do_key, "store a stream key; it is asked for, not typed after the command")
    c.add_argument("name", choices=("youtube", "portrait", "kick"))
    c.add_argument("--remove", action="store_true", help="forget the stored key")
    add("test-encoder", do_test_encoder, "find the best encoder for the current settings")
    c = add("close", do_close, "close the app")
    yes(c, "also when a stream or recording is running: it is ended first")
    return p


def main(argv=None):
    for f in (sys.stdout, sys.stderr):
        if hasattr(f, "reconfigure"):
            f.reconfigure(encoding="utf-8" if not f.isatty() else None, errors="replace")
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["schedule"]:             # some ids on YouTube start with "-", like an option
        argv = [f"id={x}" if re.fullmatch(r"-[\w-]{10}", x) else x for x in argv]
    a = parser().parse_args(argv)
    try:
        return a.fn(a)
    except NotRunning:
        print("CaptureStream is not open. Start it with: capturestream-cli open", file=sys.stderr)
        return NOT_RUNNING
    except Failed as e:
        print(e, file=sys.stderr)
        return FAILED
    except KeyboardInterrupt:
        return OK


if __name__ == "__main__":
    sys.exit(main())
