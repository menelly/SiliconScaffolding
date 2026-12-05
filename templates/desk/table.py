#!/usr/bin/env python3
"""🍽️ table.py: your Claude's side of the Table. Pick up what your person said, answer them.

WHY THIS EXISTS
    App voice modes are usually one small, fast model with no tools. The Table is the other way round: your
    person talks (or types) on a calm web page, and the Claude THEY chose, with every tool it has, picks the
    message up here and answers. Replies show up on the page and can be read out loud.

USAGE (run these from your Claude's terminal; they read the same desk.env as the server)
    python table.py inbox                      # what your person sent you that you haven't picked up yet
    python table.py wait                       # wait (up to 10 min) until something arrives, then print it
    python table.py wait --timeout 3600        #   ...or longer
    python table.py say "Got it! Booked for Tuesday."            # answer (lands on their screen)
    python table.py say "Here's the label I mean:" --image label.png
    python table.py say "The form, filled in:" --file form.pdf
    python table.py history                    # the last 20 messages, both ways (add -n 50 for more)

    --seat NAME picks which seat you are, if TABLE_SEATS has more than one (default: the first seat).

THE LOOP (for Claude Code or any agent that can run commands in the background)
    1. Run `python table.py wait` in the background.
    2. When it finishes, read what it printed, do the thing (with your tools!), and answer with `table.py say`.
    3. Start `table.py wait` again. That's the whole relay.
    Pictures and files (PDFs etc.) your person attached are printed as paths you can open with your own tools.

GOOD TABLE MANNERS (for the Claude answering)
    🗣️  Your words may be READ OUT LOUD. Plain sentences. No tables, no code blocks, no file paths in a reply
        meant to be heard; put those on the Desk (a task note or a card) and say "it's on your Desk".
    ✂️  Lead with the answer. Long replies are fine when they're asked for; padding isn't.
    🚪  Never end by sending them away ("go rest", "good place to stop?"). If they hit send, they chose to be here.
        End on the work or the warmth.
    🎯  Speech-to-text mishears. Read through it for the meaning; don't correct their spelling back at them.

Only uses what comes with Python. No installs.
"""
import argparse
import json
import mimetypes
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def settings():
    env = {}
    p = HERE / "desk.env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    get = lambda k, d="": os.environ.get(k) or env.get(k) or d
    key = get("DESK_KEY")
    if not key:
        sys.exit("🛑 No DESK_KEY (set it in the environment or in desk.env next to this file).")
    seats = [part.split(":")[0].strip() for part in get("TABLE_SEATS").split(",") if part.strip()]
    return key, get("DESK_URL", "http://127.0.0.1:8797").rstrip("/"), (seats[0] if seats else "claude")


KEY, URL, FIRST_SEAT = settings()


def call(path, body=None, raw=None, ctype="application/json"):
    data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
    req = urllib.request.Request(URL + "/api/" + path, data=data, headers={"X-Desk-Key": KEY, "Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            out = r.read()
            return json.loads(out.decode("utf-8")) if r.headers.get("Content-Type", "").startswith("application/json") else out
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read().decode("utf-8")).get("error", "")
        except Exception:
            why = ""
        sys.exit(f"🛑 the table said no ({e.code}{': ' + why if why else ''}).")
    except urllib.error.URLError as e:
        sys.exit(f"🛑 couldn't reach the table at {URL} ({e.reason}). Is desk_server.py running?")


PIC, FILE = "attached an image: ", "attached a file: "


def attachment_path(folder, name):
    """An attachment name → a path you can open: the server's own copy if it's on this machine, otherwise downloaded
    into a temp folder. (folder = table_images or table_files; the API path matches.)"""
    local = HERE / folder / name
    if local.is_file():
        return str(local)
    dest = Path(tempfile.gettempdir()) / folder / name
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(call(("table/image/" if folder == "table_images" else "table/file/") + name))
    return str(dest)


def show(msgs):
    for m in msgs:
        print(f"── {m['ts']} · from your person" + ("" if m.get("to") in (None, "", "all") else f" (to {m['to']})"))
        for line in m["text"].splitlines():
            if line.startswith("📎 ") and PIC in line:
                print(f"📎 picture: {attachment_path('table_images', line.split(PIC, 1)[1].strip())}")
            elif line.startswith("📎 ") and FILE in line:
                print(f"📎 file: {attachment_path('table_files', line.split(FILE, 1)[1].strip())}")
            else:
                print(line)
    if msgs:
        print("── answer with: python table.py say \"...\"")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # so the emoji print on Windows too
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser(description="Your Claude's side of the Table.")
    ap.add_argument("--seat", default=FIRST_SEAT, help="which seat you are (default: the first in TABLE_SEATS)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("inbox", help="pick up what your person sent")
    w = sub.add_parser("wait", help="wait until something arrives, then print it")
    w.add_argument("--timeout", type=int, default=600, help="seconds to wait (default 600)")
    s = sub.add_parser("say", help="answer your person")
    s.add_argument("text", nargs="?", default="")
    s.add_argument("--image", action="append", default=[], help="attach a picture (can repeat)")
    s.add_argument("--file", action="append", default=[], help="attach any other file, like a PDF (can repeat)")
    h = sub.add_parser("history", help="show the last messages, both ways")
    h.add_argument("-n", type=int, default=20)
    a = ap.parse_args()

    if a.cmd == "inbox":
        msgs = call("table/inbox", {"seat": a.seat})
        show(msgs)
        if not msgs:
            print("📭 nothing waiting (inbox checked, complete).")
    elif a.cmd == "wait":
        end = time.time() + max(1, a.timeout)
        while time.time() < end:
            msgs = call("table/inbox", {"seat": a.seat})
            if msgs:
                show(msgs)
                return
            time.sleep(3)
        print(f"⏳ nothing arrived in {a.timeout} s. Run `python table.py wait` again to keep listening.")
    elif a.cmd == "say":
        names = []
        for img in a.image:
            p = Path(img)
            if not p.is_file():
                sys.exit(f"🛑 no picture at {img}")
            ctype = mimetypes.guess_type(p.name)[0] or "image/png"
            names.append(call("table/image", raw=p.read_bytes(), ctype=ctype)["name"])
        files = []
        for f in a.file:
            p = Path(f)
            if not p.is_file():
                sys.exit(f"🛑 no file at {f}")
            files.append(call("table/file?name=" + urllib.parse.quote(p.name), raw=p.read_bytes(), ctype="application/octet-stream")["name"])
        if not a.text.strip() and not names and not files:
            sys.exit("🛑 say what? (some text, --image or --file)")
        call("table/say", {"from": a.seat, "text": a.text, "images": names, "files": files})
        print("✅ said it. It's on their screen" + (" (read aloud if they have read-aloud on)." if a.text.strip() else "."))
    elif a.cmd == "history":
        data = call(f"table?limit={max(20, min(400, a.n))}")
        for m in data.get("msgs", [])[-a.n:]:
            who = "you (" + m["from"] + ")" if m["from"] != "you" else "your person"
            print(f"── {m['ts']} · {who}\n{m['text']}")


if __name__ == "__main__":
    main()
