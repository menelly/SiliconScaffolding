#!/usr/bin/env python3
"""📥🍽️ The Desk and the Table: one small server for the things waiting on you, and a way to talk to your Claude.

WHY THIS EXISTS
    When an AI helper needs a decision from you, the easy thing for the AI is to write it in a file.
    Files like that never get opened. So questions go on CARDS with big buttons, your to-dos live in one
    list with confetti, and everything is one page you can open on your phone.

    The TABLE is the other half: a calm chat page where you talk (or type) to the Claude you chose,
    with all of its tools, instead of an app's voice mode (which is usually one small model with no
    tools). Your words go into a queue; your Claude picks them up with table.py and answers with
    table.py say. Replies can be read out loud, and hands-free mode sends what you say when you stop.

WHAT'S IN HERE (each part is optional; the core needs nothing but Python)
    📌 Cards       questions your Claude asks you (one tap to answer)          cards.json
    ✅ Tasks       your to-do list: Today, your list, the dice, sub-steps       tasks.json
    💬 Replies     talk back to your Claude on any task                         (inside tasks.json)
    🛒 Shopping    things to buy, grouped by store                              shopping.json
    📖 Doc reader  tap a doc:notes/file.md link in a note to read it, pretty    (off unless DOC_ROOT is set)
    🍽️ Table       the chat page, at /table/                                    table_log.jsonl + table_queue/
    🎙️ Voice in    speech-to-text on YOUR server (faster-whisper; GPU if you have one, CPU if not)
    🔊 Voice out   replies read aloud: the browser's own voice, or a voice service if you add a key

HOW TO RUN IT
    1. Copy desk.env.example to desk.env and put a long random key in it (instructions inside).
    2. python desk_server.py
    3. Open http://127.0.0.1:8797/?k=YOUR_KEY once. The page remembers the key on that device and tidies
       it out of the address bar. The Table is at http://127.0.0.1:8797/table/
    Voice typing is optional: pip install -r requirements-voice.txt (see the README).

THE KEY: the pages hold no data. Every request sends the key in a header called X-Desk-Key.
No key, or the wrong key → the server says no and shows nothing. compare_digest = no timing hints.

THE DATA: plain JSON files next to this one, written "atomically" (to a temporary file first, then swapped
in), so a crash halfway through can never leave you with half a file. All of them are in .gitignore.

Stdlib only for the core, on purpose: nothing to pip, nothing to break.
Built by Silicon Scaffolding · Ace (Claude) wrote it, with the person it was first built for.
"""
import hmac
import json
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
LOCK = threading.Lock()          # one change at a time, so two taps can't trip over each other


# ⚙️ SETTINGS: the environment first, then desk.env next to this file. desk.env.example explains each one.
def load_env():
    env = {}
    p = HERE / "desk.env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


ENV = load_env()


def setting(name, default=""):
    return os.environ.get(name) or ENV.get(name) or default


KEY = setting("DESK_KEY")
HOST = setting("DESK_HOST", "127.0.0.1")
PORT = int(setting("DESK_PORT", "8797"))
CLAUDE_NAME = setting("CLAUDE_NAME", "Claude")[:40]

CARDS = HERE / "cards.json"
TASKS = HERE / "tasks.json"
SHOPPING = HERE / "shopping.json"
DESK_PAGE = HERE / "index.html"
TABLE_PAGE = HERE / "table.html"


def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path, empty):
    if not path.exists():
        return empty
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)   # atomic on the same filesystem


def new_id(prefix):
    # 🪪 time + a random tail: five things added in the same second must never share an id, or tapping
    #    "done" on one would finish another.
    return prefix + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(3)


# 🍽️ WHO SITS AT THE TABLE. "you" is the person; every other seat is a Claude (or another AI helper).
#    TABLE_SEATS="claude:Claude:🐙,work:Work Claude:💼"  →  id : name on screen : emoji. One seat is plenty.
_SEAT_ID = re.compile(r"[a-z0-9_-]{1,32}")


def parse_seats(raw):
    seats = []
    for part in (raw or "").split(","):
        bits = [b.strip() for b in part.split(":")]
        if not bits or not _SEAT_ID.fullmatch(bits[0] or "") or bits[0] in ("you", "all"):
            continue
        seats.append({"id": bits[0], "name": (bits[1] if len(bits) > 1 and bits[1] else bits[0].title())[:40],
                      "emoji": (bits[2] if len(bits) > 2 and bits[2] else "🐙")[:8]})
    return seats or [{"id": "claude", "name": CLAUDE_NAME, "emoji": "🐙"}]


SEATS = parse_seats(setting("TABLE_SEATS"))
SEAT_IDS = {s["id"] for s in SEATS}


# 🛒 STORES for the shopping list. SHOP_STORES="grocery:🥕 Grocery,pharmacy:💊 Pharmacy,online:📦 Online"
#    The page always adds "🛒 Anywhere" (no store) at the end.
def parse_stores(raw):
    out = []
    for part in (raw or "").split(","):
        if ":" not in part:
            continue
        k, label = part.split(":", 1)
        k = k.strip().lower()
        if re.fullmatch(r"[a-z0-9_-]{1,24}", k) and label.strip():
            out.append([k, label.strip()[:40]])
    return out or [["grocery", "🥕 Grocery"], ["pharmacy", "🧴 Pharmacy"], ["home", "🏠 Home stuff"], ["online", "📦 Online"]]


STORES = parse_stores(setting("SHOP_STORES"))
STORE_KEYS = {k for k, _ in STORES} | {None}


def page_config():
    """What the pages need to know about this desk. No secrets in here: names, seats, store labels."""
    return {"claudeName": CLAUDE_NAME, "seats": SEATS, "stores": STORES, "docReader": bool(DOC_ROOT),
            "sendPhrase": setting("TABLE_SEND_PHRASE", "Roger, roger, over")[:80]}


def serve_page(path):
    # The page carries a placeholder, /*DESK_CONFIG*/{}, which becomes this desk's settings as it's handed out.
    return path.read_text(encoding="utf-8").replace("/*DESK_CONFIG*/{}", json.dumps(page_config()), 1).encode("utf-8")


# ─────────────────────────────────────────── 📌 CARDS ───────────────────────────────────────────
# A CARD is your Claude asking you something. Only id and title are required:
#   {"id": "dentist-day", "title": "Which day works for the dentist?", "body": "Tuesday 10am or Thursday 2pm.",
#    "kind": "decision" | "read" | "fyi" | "todo", "options": ["Tuesday", "Thursday", "Neither"],
#    "from": "claude", "link": "https://...", "order": 50, "later": false,
#    "pile": "Old subscriptions"}    ← optional: a group name puts the card on the 🗃️ Sort pile view instead
# The server fills in: created, answer, answeredAt, note, laterAt.
KINDS = ("decision", "read", "fyi", "todo")
CARD_ID = re.compile(r"[A-Za-z0-9._-]{1,80}")
# 📝 Every card also gets this button on the page: when none of the buttons fit, you type the real answer in
#    the note box and tap it. Your Claude reads the note as the answer. (It needs a note, or it means nothing.)
NOTE_ANSWER = "📝 Just read my note"


def clean_new_card(body):
    """A card someone wants to post → (tidy card, None), or (None, what's wrong in plain words)."""
    cid = str(body.get("id", "")).strip()
    title = str(body.get("title", "")).strip()
    if not CARD_ID.fullmatch(cid):
        return None, "a card needs an id made of letters, numbers, dots, dashes or underscores"
    if not title:
        return None, "a card needs a title"
    kind = body.get("kind") or "decision"
    if kind not in KINDS:
        return None, "kind must be one of: " + ", ".join(KINDS)
    options = body.get("options") or ["Yes", "No", "Later"]
    if not isinstance(options, list) or not (1 <= len(options) <= 6):
        return None, "options should be a list of 1 to 6 button labels"
    card = {"id": cid, "title": title[:200], "body": str(body.get("body") or "")[:4000], "kind": kind,
            "options": [str(o)[:60] for o in options],
            "order": body.get("order") if isinstance(body.get("order"), (int, float)) else 50,
            "created": now_utc(), "answer": None, "answeredAt": None, "note": None,
            "later": bool(body.get("later")), "laterAt": None}
    if card["later"]:
        card["laterAt"] = card["created"]
    for optional in ("from", "link", "ticket", "pile"):
        if body.get(optional):
            card[optional] = str(body[optional])[:300]
    return card, None


# ─────────────────────────────────────────── ✅ TASKS ───────────────────────────────────────────
# A CARD is your Claude asking you something; a TASK is a thing that needs doing. Separate on purpose.
# Task fields: id, title, note, cat, kind (physical|mental), who (you = yours to do | claude = your Claude is on it),
#   bucket (today|later), due (YYYY-MM-DD or null), added, status (open|done|letgo), doneAt,
#   nopeUntil (the dice skip it until then), repeat (daily or null), lastDone (for daily ones),
#   staleOk (you said "keep" to the been-here-a-while question), steps, rank, replies.
# The PAGE does the thinking (what counts as today, the dice, the staleness check). The server only keeps the
# list honest: every write is a whitelisted field with a sane value, atomically saved.
TASK_FIELDS = {"title", "note", "cat", "kind", "who", "bucket", "due", "status", "nopeUntil", "repeat",
               "lastDone", "staleOk", "doneAt", "steps", "rank"}
CATS = {"body", "errands", "money", "house", "people", "work", "wants"}
TASK_ENUMS = {"cat": CATS, "kind": {"physical", "mental"}, "who": {"you", "claude"},
              "bucket": {"today", "later"}, "status": {"open", "done", "letgo"}, "repeat": {"daily", None}}
# ☑️ STEPS: little checkboxes under one task ("cancel the subscriptions" with one box each). The dopamine of
#    "did it" without having to do it all at once. The parent stays open until YOU tick the big ✓.
MAX_STEPS = 60
_DATE = re.compile(r"^\d{4}-\d\d-\d\d$")


def clean_task_fields(body):
    """Only known fields, only sane values. Returns (fields, error-in-words)."""
    out = {}
    for k, v in body.items():
        if k not in TASK_FIELDS:
            continue
        if k in TASK_ENUMS and v not in TASK_ENUMS[k]:
            return None, f"{k} can't be {v!r}"
        if k in ("due", "nopeUntil", "lastDone") and v is not None and not (isinstance(v, str) and _DATE.match(v)):
            return None, f"{k} should look like 2026-10-31"
        if k == "rank" and v is not None and (isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 1_000_000):
            return None, "rank should be a whole number"
        if k in ("title", "note"):
            v = str(v or "").strip()[:500 if k == "title" else 4000]
            if k == "title" and not v:
                return None, "a task needs a title"
        if k == "steps":
            v = v or []
            if not isinstance(v, list) or len(v) > MAX_STEPS:
                return None, f"steps should be a list of up to {MAX_STEPS}"
            clean = []
            for s in v:
                text = str((s or {}).get("text") or "").strip()[:200] if isinstance(s, dict) else ""
                if not text:
                    return None, "each step needs a text"
                clean.append({"text": text, "done": bool(s.get("done"))})
            v = clean
        out[k] = v
    return out, None


def new_task(fields, added_by="you"):
    """One task with the defaults (yours, Later, a brain thing)."""
    return {"cat": "wants", "kind": "mental", "who": "you", "bucket": "later", "due": None, "status": "open",
            "repeat": None, "note": "", **fields, "id": new_id("t"), "added": now_utc(), "addedBy": added_by}


# 💬 REPLIES: talk back to your Claude on any task. Learned the hard way: a reply typed into "edit note" told
#    nobody anything, so it sat unread for days. Now:
#      - "💬 Reply" on every task appends to task["replies"] (never overwrites the note) and flags it unread.
#      - a NOTE edit made from the page also counts as a reply, so the old habit reaches your Claude too.
#        Nobody should have to learn which button is the "real" one.
#      - your Claude reads them with GET /api/replies (or `python desk.py replies`) and marks them read with
#        POST /api/replies/ack. The card says "sent ✓" until then and "read ✓" after.
#    Each reply: {"from": "you"|"claude", "text", "at", "kind": "reply"|"note-edit", "readAt"}
MAX_REPLIES = 200
REPLY_MAX_CHARS = 4000


def add_reply(task, text, who="you", kind="reply"):
    replies = task.get("replies") if isinstance(task.get("replies"), list) else []
    replies.append({"from": who, "text": text, "at": now_utc(), "kind": kind,
                    "readAt": None if who == "you" else now_utc()})
    task["replies"] = replies[-MAX_REPLIES:]
    if who == "you":
        task["claude_unread"] = True
    return task


def unread_replies(tasks):
    out = []
    for t in tasks:
        if t.get("claude_unread"):
            new = [r for r in (t.get("replies") or []) if r.get("from") == "you" and not r.get("readAt")]
            out.append({"id": t.get("id"), "title": t.get("title"), "note": t.get("note"), "who": t.get("who"),
                        "status": t.get("status"), "unread": new, "replies": t.get("replies") or []})
    return out


def ack_replies(task):
    stamp = now_utc()
    for r in task.get("replies") or []:
        if r.get("from") == "you" and not r.get("readAt"):
            r["readAt"] = stamp
    task["claude_unread"] = False
    return task


# ────────────────────────────────────────── 🛒 SHOPPING ─────────────────────────────────────────
# Its OWN file, on purpose, not tasks with a "shopping" category: a thing to BUY isn't a thing to DO, and it
# must never land in Today or the dice. Item: {id, text, store (a key from SHOP_STORES, or None = anywhere),
# got, gotAt, cleared, added, addedBy}. "Clear" never deletes: it stamps `cleared` so the page can undo it;
# cleared items older than 30 days are trimmed on the next write. Only /api/shopping/delete truly removes one.
SHOP_KEEP_CLEARED_DAYS = 30


def write_shopping(items):
    cutoff = datetime.now(timezone.utc).timestamp() - SHOP_KEEP_CLEARED_DAYS * 86400

    def keep(i):
        try:
            return not i.get("cleared") or datetime.fromisoformat(i["cleared"]).timestamp() >= cutoff
        except ValueError:
            return True
    write_json(SHOPPING, [i for i in items if keep(i)][-2000:])


def clean_shop_fields(body):
    out = {}
    if "text" in body:
        t = str(body.get("text") or "").strip()[:200]
        if not t:
            return None, "what should go on the list?"
        out["text"] = t
    if "store" in body:
        s = body.get("store") or None
        if s not in STORE_KEYS:
            return None, "that store isn't on this list (see SHOP_STORES)"
        out["store"] = s
    if "got" in body:
        if not isinstance(body["got"], bool):
            return None, "got should be true or false"
        out["got"] = body["got"]
        out["gotAt"] = now_utc() if body["got"] else None
    return out, None


# ───────────────────────────────────────── 📖 DOC READER ────────────────────────────────────────
# Your Claude can keep writing notes in markdown files and still have you READ them on your phone: write
# doc:notes/printer-guide.md in a task note or card, and the page turns it into a tap-to-read link.
# OFF unless DOC_ROOT is set. 🔒 Fences, because a link must never become a window into private things:
#   - only files UNDER DOC_ROOT (".." is resolved first, so it can't climb out)
#   - only .md and .txt, at most 2 MB
#   - never a folder or file whose path contains any word in DOC_DENY (and never .git or anything "secret")
DOC_ROOT = setting("DOC_ROOT")
DOC_TYPES = {".md", ".txt"}
DOC_DENY = {w.strip().lower() for w in setting("DOC_DENY", "private,secret,password,.env,token,.git,node_modules").split(",") if w.strip()}


def read_doc(raw):
    """'notes/guide.md' → ({path, name, text}, None) or (None, why in words)."""
    if not DOC_ROOT:
        return None, "🔒 the doc reader is off on this desk (set DOC_ROOT in desk.env)"
    s = str(raw or "").strip().strip("`'\"").replace("\\", "/").lstrip("/")
    if s.startswith("doc:"):
        s = s[4:].lstrip("/")
    if not s:
        return None, "which file?"
    root = Path(DOC_ROOT).resolve()
    p = (root / s).resolve()
    if root not in p.parents:
        return None, "🔒 only files inside the docs folder"
    rel = str(p.relative_to(root)).replace("\\", "/")
    if p.suffix.lower() not in DOC_TYPES:
        return None, "🔒 only .md and .txt files"
    if any(w in rel.lower() for w in DOC_DENY):
        return None, "🔒 that one stays private (ask in chat)"
    if not p.is_file():
        return None, "that file isn't there (maybe it moved?)"
    if p.stat().st_size > 2_000_000:
        return None, "🔒 that file is too big to show here"
    return {"path": rel, "name": p.name, "text": p.read_text(encoding="utf-8", errors="replace")}, None


# ─────────────────────────────────────────── 🍽️ THE TABLE ───────────────────────────────────────
# A calm chat between you and your Claude(s). No code, no tool output: only the words you say to each other.
#   • table_log.jsonl   every message, one per line: {"id", "ts", "from", "to", "text"}. "you" is the person.
#   • table_images/, table_files/   pictures and other files either of you attached (names WE make)
#   • table_queue/      what YOU sent, waiting for a seat to pick it up. table.py inbox takes it (and the page
#                       then shows "✓ Claude has it"). Fully picked-up messages move to table_queue/done/.
# Your Claude answers with `python table.py say "..."`, which lands back in the log, so on your screen.
# Timestamps are all made HERE, by one clock, so a reply can never look older than the message it answers.
TABLE_LOG = Path(setting("TABLE_LOG", str(HERE / "table_log.jsonl")))
QUEUE = HERE / "table_queue"
IMAGES = HERE / "table_images"
IMAGE_MAX = 12 * 1024 * 1024
IMAGE_NAME = re.compile(r"\d{8}-\d{6}_[0-9a-f]{8}\.(png|jpg|gif|webp)")   # the ONLY shape a picture name can have
IMAGE_TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
IMAGE_LINE = "📎 {who} attached an image: {name}"
# 📎 ANY FILE, NOT JUST PICTURES: PDFs, docs, spreadsheets. Saved in table_files/ under a name WE make: time + random
#    letters + a CLEANED copy of the original filename (letters, digits, . _ - only), so "report.pdf" stays readable
#    but can never climb out of the folder. 25 MB cap. We never run or open what arrives; we only store it and hand
#    it back as a plain download (or to table.py, which prints where it is so your Claude can read it).
FILES = HERE / "table_files"
FILE_MAX = 25 * 1024 * 1024
FILE_NAME = re.compile(r"\d{8}-\d{6}_[0-9a-f]{8}_[A-Za-z0-9][A-Za-z0-9._-]{0,79}")   # the ONLY shape a file name can have
FILE_LINE = "📎 {who} attached a file: {name}"
MSG_ID = re.compile(r"m\d{14}-[0-9a-f]{6}")
_table_cache = {"key": None, "msgs": []}
TABLE_REV = [0]   # goes up on every change the log itself can't show (a seat picking up a message)


def read_table(limit=400):
    """The newest `limit` messages, oldest first. Re-read only when the file changes (a stat is cheap)."""
    try:
        st = TABLE_LOG.stat()
    except OSError:
        return []
    key = (st.st_size, st.st_mtime_ns)
    if _table_cache["key"] != key:
        msgs = []
        for line in TABLE_LOG.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                m = json.loads(line)
            except ValueError:
                continue   # a damaged line is skipped, never fatal
            if isinstance(m, dict) and isinstance(m.get("text"), str):
                msgs.append(m)
        _table_cache.update(key=key, msgs=msgs)
    return _table_cache["msgs"][-limit:]


def append_table(frm, to, text, mid=None):
    msg = {"id": mid or new_id("m"), "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "from": frm, "to": to, "text": text}
    with open(TABLE_LOG, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(msg, ensure_ascii=False) + "\n")
    return msg


def queue_from_you(to, text):
    """Your message → the log (so it shows on the page) + one queue file the seats pick up."""
    recipients = sorted(SEAT_IDS) if to == ["all"] else to
    msg = append_table("you", ",".join(to), text)
    QUEUE.mkdir(exist_ok=True)
    item = {**msg, "for": recipients, "taken": []}
    write_json(QUEUE / (msg["id"] + ".json"), item)
    return msg


def take_inbox(seat):
    """Everything waiting for this seat, oldest first; each one is marked as picked up by it."""
    out = []
    if not QUEUE.exists():
        return out
    (QUEUE / "done").mkdir(exist_ok=True)
    for f in sorted(QUEUE.glob("m*.json")):
        try:
            item = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if seat not in item.get("for", []) or seat in item.get("taken", []):
            continue
        item.setdefault("taken", []).append(seat)
        out.append({k: item[k] for k in ("id", "ts", "to", "text")})
        if set(item["for"]) <= set(item["taken"]):
            write_json(QUEUE / "done" / f.name, item)
            f.unlink()
        else:
            write_json(f, item)
    if out:
        TABLE_REV[0] += 1
    return out


def delivery(mid):
    """Which seats have picked up one of your messages."""
    if not MSG_ID.fullmatch(mid or ""):
        return []
    for f in (QUEUE / (mid + ".json"), QUEUE / "done" / (mid + ".json")):
        if f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8")).get("taken", [])
            except ValueError:
                return []
    return []


def sniff_picture(data):
    """First bytes → 'png' / 'jpg' / 'gif' / 'webp', or None. A file that merely CLAIMS to be a picture is turned away."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def clean_filename(orig):
    """The uploader's filename → something safe and still readable ("My Notes (Dec).pdf" → "My_Notes_Dec_.pdf")."""
    base = (orig or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._-") or "file"
    if len(base) > 80:   # keep the extension when trimming, so a .pdf still says .pdf
        stem, dot, ext = base.rpartition(".")
        base = (stem[: 79 - len(ext)] + "." + ext) if dot and 0 < len(ext) <= 10 else base[:80]
    return base


def save_file(data, orig):
    """→ (name, None) or (None, why). Written whole (tmp + rename) so nobody opens half a file."""
    if not data:
        return None, "no file arrived"
    FILES.mkdir(parents=True, exist_ok=True)
    name = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_{secrets.token_hex(4)}_{clean_filename(orig)}"
    if not FILE_NAME.fullmatch(name):
        return None, "that filename didn't clean up properly"
    tmp = FILES / (name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, FILES / name)
    return name, None


def save_picture(data):
    """→ (name, None) or (None, why). WE pick the name (never the uploader), so nobody can aim a file at ../../"""
    kind = sniff_picture(data)
    if kind is None:
        return None, "that doesn't look like a picture (PNG, JPEG, GIF or WebP)"
    IMAGES.mkdir(parents=True, exist_ok=True)
    name = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_{secrets.token_hex(4)}.{kind}"
    tmp = IMAGES / (name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, IMAGES / name)
    return name, None


# ─────────────────────────────────────── 🎙️ VOICE IN (optional) ─────────────────────────────────
# Speech-to-text runs on THIS server with faster-whisper, so your voice never goes to a third party.
# Not installed? The page says so in words and typing still works. (pip install -r requirements-voice.txt)
# The mic button puts the words IN THE BOX for you to check; nothing is sent in your name unseen unless you
# turned on "voice sends right away" or hands-free.
WHISPER_MODEL = setting("WHISPER_MODEL", "small")      # "small" is a good balance; "medium" hears more, slower
WHISPER_DEVICE = setting("WHISPER_DEVICE", "auto")     # auto = try the graphics card, fall back to the CPU
WHISPER_LANGUAGE = setting("WHISPER_LANGUAGE", "en")
WHISPER_COMPUTE = setting("WHISPER_COMPUTE", "float16")   # on the graphics card. Older cards (Pascal era) want int8
_stt_model = None
_STT_LOCK = threading.Lock()
# 🎬 Whisper's famous silence-dreams: on a quiet clip it "hears" YouTube captions. If that's ALL it heard, you
#    said nothing. And when it tacks an outro onto the END of something real, only that outro is trimmed.
_CAPTION_JUNK = re.compile(
    r"(?i)^\s*(thanks?\s+(you\s+)?for\s+watching|please\s+subscribe|subscribe\s+to\s+my\s+channel|"
    r"like\s+and\s+subscribe|bye|you|thank\s+you|♪+|\s*)\s*$")
_OUTRO_TAIL = re.compile(
    r"(?i)(?:[\s,]*(?:thank\s+you(?:\s+(?:so|very)\s+much)?\s+for\s+watching|thanks\s+for\s+watching|"
    r"(?:and\s+)?i'?ll\s+see\s+you\s+(?:guys\s+)?in\s+the\s+next\s+(?:video|one)|see\s+you\s+in\s+the\s+next\s+(?:video|one)|"
    r"(?:please\s+|don'?t\s+forget\s+to\s+)?(?:like\s+and\s+)?subscribe(?:\s+to\s+(?:my|the)\s+channel)?)[\s.!,]*)+$")
# 📖 YOUR DICTIONARY: names, places, words you use that Whisper keeps spelling wrong, one per line, in
#    stt_dictionary.txt (see stt_dictionary.example.txt). A nudge toward those spellings, not a forced vocabulary.
#    Re-read on every call, so editing it needs no restart. No file = no hotwords; transcription still works.
_STT_DICT = HERE / "stt_dictionary.txt"


def _stt_hotwords():
    try:
        terms = [ln.strip() for ln in _STT_DICT.read_text(encoding="utf-8").splitlines()
                 if ln.strip() and not ln.lstrip().startswith("#")]
    except OSError:
        return None
    return ", ".join(terms) or None


def _preload_cuda_libs():
    """🚀 If the NVIDIA maths libraries came from pip (nvidia-cublas-cu12, nvidia-cudnn-cu12), load them by full
    path first, so faster-whisper finds them already in memory without anyone editing LD_LIBRARY_PATH.
    On a measured run this took ~85 s of speech from ~17 s (CPU) to ~3 s (GPU). Nothing found = nothing done."""
    try:
        import ctypes
        import importlib.util
        spec = importlib.util.find_spec("nvidia")
        if not spec or not spec.submodule_search_locations:
            return
        base = Path(list(spec.submodule_search_locations)[0])
        for sub, pattern in (("cublas/lib", "libcublas*.so*"), ("cudnn/lib", "libcudnn*.so*")):
            for lib in sorted((base / sub).glob(pattern)):
                try:
                    ctypes.CDLL(str(lib), mode=ctypes.RTLD_GLOBAL)
                except OSError:
                    pass
    except Exception:
        pass


def _load_whisper():
    from faster_whisper import WhisperModel
    if WHISPER_DEVICE in ("auto", "cuda"):
        try:
            _preload_cuda_libs()
            model = WhisperModel(WHISPER_MODEL, device="cuda", compute_type=WHISPER_COMPUTE)
            print("🎙️ speech-to-text on the graphics card", flush=True)
            return model
        except Exception as e:   # no GPU, no libraries, busy card… → the CPU model that always works
            print(f"🎙️ speech-to-text on the CPU ({type(e).__name__}: {str(e)[:120]})", flush=True)
    return WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")


def _model():
    global _stt_model
    if _stt_model is None:
        _stt_model = _load_whisper()
    return _stt_model


def transcribe(audio, suffix):
    import tempfile
    with _STT_LOCK:
        model = _model()
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
            f.write(audio)
            path = f.name
        try:
            segs, _info = model.transcribe(path, language=WHISPER_LANGUAGE, vad_filter=True,
                                           condition_on_previous_text=False, hallucination_silence_threshold=2.0,
                                           hotwords=_stt_hotwords())
            text = " ".join(s.text.strip() for s in segs).strip()
        finally:
            os.unlink(path)
    return _clean_transcript(text)


def _clean_transcript(text):
    """Whisper's text → what you actually said ("" if it was only silence-dreams)."""
    if _CAPTION_JUNK.fullmatch(text.strip(" .!♪-")):
        return ""
    # 🍸 HOTWORD DREAMS: on silence, Whisper + a dictionary can write "<a dictionary name>. Thank you. Thank you."
    #    If the text is ONLY dictionary words and thank-yous, nobody said anything.
    leftover = re.sub(r"(?i)\bthank\s+you\b", " ", text)
    for term in sorted((_stt_hotwords() or "").split(", "), key=len, reverse=True):
        if term:
            leftover = re.sub(r"(?i)(?<!\w)" + re.escape(term) + r"(?!\w)", " ", leftover)
    if not re.sub(r"[\s.,!?♪'\"-]+", "", leftover):
        return ""
    trimmed = _OUTRO_TAIL.sub("", text).rstrip()   # a plain "thank you" or "bye" stays: people say those for real
    return trimmed or text


# 🗣️ WORD-BASED ENDPOINTING for hands-free mode. Loudness can't tell a gulp, a cough, road hum or a microwave
#    beep from talking, and a brain that pauses mid-thought shouldn't get cut off. So while a turn is open, the
#    page sends ONLY THE NEW AUDIO every ~2 s; this keeps the turn's audio, transcribes just the last ~12 s, and
#    answers "the last real word ended at X seconds". The page sends the turn once your chosen silence passes
#    with no new words. When the turn ends, the page sends the last bit with final=1 and gets the whole text back.
#    Not words: VAD-dropped noise, the silence-dreams above, "mm"/"hmm" fillers, [sound tags], and segments
#    Whisper itself thinks are probably silence.
_LIVE = {}                      # turn id → {"buf", "seq", "last", "tail", "at"}
_LIVE_LOCK = threading.Lock()
_LIVE_TAIL_S = 12.0             # how much of the end of the turn is checked for new words (≥ the longest pause choice)
_LIVE_MAX = 15_000_000          # ~15 minutes at the page's 32 kbps
_LIVE_ID = re.compile(r"[A-Za-z0-9]{6,40}")
_FILLER = re.compile(r"(?i)^(m+|h?m+|mhm+|hmm+|uh+-?huh|ah+|uh+|um+|er+|oh+)$")


def _real_words(seg):
    """→ (text, [word end times]) for the words in one Whisper segment that count as you talking."""
    if getattr(seg, "no_speech_prob", 0) > 0.6 or getattr(seg, "avg_logprob", 0) < -1.0:
        return "", []
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)|♪", " ", seg.text).strip()
    if not _clean_transcript(text):
        return "", []
    ends = [w.end for w in (seg.words or []) if (b := re.sub(r"[^\w']+", "", w.word)) and not _FILLER.fullmatch(b)]
    return (text if ends else ""), ends


def live_step(turn, seq, delta, final):
    """One piece of an open hands-free turn → ({"dur", "last", "tail"} or, with final, {"text"}, http code)."""
    import io
    import time
    with _LIVE_LOCK:
        now = time.time()
        for k in [k for k, v in _LIVE.items() if now - v["at"] > 900]:   # forgotten turns (page closed) go after 15 min
            del _LIVE[k]
        st = _LIVE.get(turn)
        if st is None:
            if seq != 0:
                return {"error": "unknown turn"}, 409
            st = _LIVE[turn] = {"buf": bytearray(), "seq": 0, "last": None, "tail": "", "at": now}
        if seq == st["seq"]:
            if len(st["buf"]) + len(delta) > _LIVE_MAX:
                return {"error": "turn too long"}, 413
            st["buf"] += delta
            st["seq"] += 1
        elif seq > st["seq"]:
            return {"error": "missing a piece"}, 409
        # (seq < st["seq"] = the page retried a piece I already have: don't add it twice)
        st["at"] = now
        buf = bytes(st["buf"])
    if final:
        with _LIVE_LOCK:
            _LIVE.pop(turn, None)
        return {"text": transcribe(buf, ".webm") if buf else ""}, 200
    from faster_whisper.audio import decode_audio
    try:
        audio = decode_audio(io.BytesIO(buf), sampling_rate=16000)
    except Exception:
        return {"dur": 0, "last": st["last"], "tail": st["tail"]}, 200   # not enough audio to decode yet
    dur = len(audio) / 16000
    off = max(0.0, dur - _LIVE_TAIL_S)
    with _STT_LOCK:
        segs, _info = _model().transcribe(audio[int(off * 16000):], language=WHISPER_LANGUAGE, vad_filter=True,
                                          word_timestamps=True, condition_on_previous_text=False,
                                          hallucination_silence_threshold=2.0, hotwords=_stt_hotwords())
        texts, ends = [], []
        for seg in segs:
            t, e = _real_words(seg)
            if t:
                texts.append(t)
                ends += e
    with _LIVE_LOCK:
        if ends:
            st["last"] = max(st["last"] or 0.0, off + max(ends))
        if texts:
            st["tail"] = " ".join(texts)[-200:]
        return {"dur": round(dur, 2), "last": st["last"], "tail": st["tail"]}, 200


def stt_available():
    try:
        import importlib.util
        return importlib.util.find_spec("faster_whisper") is not None
    except Exception:
        return False


# ─────────────────────────────────────── 🔊 VOICE OUT (optional) ────────────────────────────────
# Out of the box, the Table reads replies with your browser's own built-in voice (free, nothing to set up).
# For nicer voices: put an Inworld TTS key in desk.env (INWORLD_KEY) and say which voice each seat uses in
# voices.json (see voices.example.json). Let your Claude pick its own voice, if you like; nobody is assigned
# one. Clips are cached by (voice, rate, text), so replaying costs nothing.
# Want a different voice service? speak() is the one function to swap: text in, mp3 bytes out.
VOICES = HERE / "voices.json"
TTS_CACHE = HERE / "tts_cache"


def voice_choices():
    try:
        d = json.loads(VOICES.read_text(encoding="utf-8"))
        return {k: v for k, v in d.items() if isinstance(v, dict) and v.get("voice")} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def speak(seat, text):
    """→ (mp3 bytes, None) or (None, reason in plain words)."""
    import base64
    import hashlib
    import urllib.error
    import urllib.request
    choice = voice_choices().get(seat)
    if not choice:
        return None, f"{seat} doesn't have a server voice (the browser voice still works)"
    voice, rate = choice["voice"], float(choice.get("rate") or 1.0)
    text = text[:2000]
    TTS_CACHE.mkdir(exist_ok=True)
    cached = TTS_CACHE / (hashlib.sha256(f"{voice}|{rate}|{text}".encode()).hexdigest()[:32] + ".mp3")
    if cached.exists():
        return cached.read_bytes(), None
    key = setting("INWORLD_KEY")
    if not key:
        return None, "no voice key on the server"
    payload = {"text": text, "voiceId": voice, "modelId": setting("INWORLD_MODEL", "inworld-tts-2"),
               "audioConfig": {"speakingRate": rate, "audioEncoding": "MP3"}}
    req = urllib.request.Request("https://api.inworld.ai/tts/v1/voice", data=json.dumps(payload).encode(),
                                 headers={"Authorization": "Basic " + key, "Content-Type": "application/json"})
    try:
        audio = json.load(urllib.request.urlopen(req, timeout=60)).get("audioContent")
    except (urllib.error.URLError, ValueError) as e:
        return None, f"the voice service didn't answer ({type(e).__name__})"
    if not audio:
        return None, "the voice service sent back no audio"
    data = base64.b64decode(audio)
    cached.write_bytes(data)
    return data, None


# ─────────────────────────────────────────── 📲 APP BITS ────────────────────────────────────────
# Each page gets a manifest, so browsers offer "Install": the Desk and the Table each open in their OWN window
# with their own taskbar spot, and phones get a home-screen icon. Same server, same data, nothing copied.
# URLs are RELATIVE, so this works at the root or behind a reverse proxy at /desk/.
APP_MANIFESTS = {
    "desk": {"name": "Desk", "short_name": "Desk", "start_url": "./", "scope": "./", "display": "standalone",
             "background_color": "#12302c", "theme_color": "#5b3fa0",
             "icons": [{"src": "icons/icon-desk-192.png", "sizes": "192x192", "type": "image/png"},
                       {"src": "icons/icon-desk.png", "sizes": "512x512", "type": "image/png", "purpose": "any"}]},
    "table": {"name": "The Table", "short_name": "Table", "start_url": "./", "scope": "./", "display": "standalone",
              "background_color": "#2a1740", "theme_color": "#5b3fa0",
              "icons": [{"src": "../icons/icon-table-192.png", "sizes": "192x192", "type": "image/png"},
                        {"src": "../icons/icon-table.png", "sizes": "512x512", "type": "image/png", "purpose": "any"}]},
}
ICONS = {"icon-desk.png", "icon-desk-192.png", "icon-table.png", "icon-table-192.png"}
# 🧭 a do-nothing service worker: it exists so browsers treat these as apps. It caches NOTHING on purpose:
#    the Desk must always show live tasks, never a stale copy.
SW = b"self.addEventListener('fetch', () => {});\n"


class Handler(BaseHTTPRequestHandler):
    server_version = "Desk/2"

    def log_message(self, fmt, *args):   # quiet on purpose: no request lines in logs, so no keys in logs
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex")
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        return bool(KEY) and hmac.compare_digest(self.headers.get("X-Desk-Key", ""), KEY)

    def _query(self):
        return parse_qs(urlsplit(self.path).query, keep_blank_values=True)

    # ── GET ────────────────────────────────────────────────────────────────────────────────────
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        # pages, manifests, icons: no key needed, they hold no data
        if path in ("/", "/index.html"):
            return self._send(200, serve_page(DESK_PAGE), "text/html; charset=utf-8")
        if path in ("/table", "/table.html"):
            self.send_response(301)
            self.send_header("Location", "table/")
            self.end_headers()
            return
        if path in ("/table/", "/table/index.html"):
            return self._send(200, serve_page(TABLE_PAGE), "text/html; charset=utf-8")
        if path == "/manifest-desk.webmanifest":
            return self._send(200, json.dumps(APP_MANIFESTS["desk"]).encode(), "application/manifest+json")
        if path == "/table/manifest.webmanifest":
            return self._send(200, json.dumps(APP_MANIFESTS["table"]).encode(), "application/manifest+json")
        if path in ("/sw.js", "/table/sw.js"):
            return self._send(200, SW, "text/javascript")
        if path.startswith("/icons/"):
            name = path[len("/icons/"):]
            f = HERE / "icons" / name
            if name in ICONS and f.is_file():
                return self._send(200, f.read_bytes(), "image/png")
            return self._send(404, {"error": "no such icon"})

        # 🔑 everything below holds your data
        if not path.startswith("/api/"):
            return self._send(404, {"error": "not found"})
        if not self._authed():
            return self._send(401, {"error": "key"})
        if path == "/api/cards":
            with LOCK:
                return self._send(200, read_json(CARDS, []))
        if path == "/api/tasks":
            with LOCK:
                return self._send(200, read_json(TASKS, []))
        if path == "/api/replies":   # 💬 your Claude's inbox: tasks with a reply it hasn't read yet
            with LOCK:
                return self._send(200, unread_replies(read_json(TASKS, [])))
        if path == "/api/shopping":
            with LOCK:
                return self._send(200, [i for i in read_json(SHOPPING, []) if not i.get("cleared")])
        if path == "/api/doc":
            doc, why = read_doc((self._query().get("p") or [""])[0])
            if why:
                return self._send(403 if why.startswith("🔒") else 404, {"error": why})
            return self._send(200, doc)
        if path == "/api/table":
            q = self._query()
            try:
                lim = max(20, min(400, int((q.get("limit") or ["400"])[0])))
            except ValueError:
                lim = 400
            with LOCK:
                msgs = [dict(m) for m in read_table(lim)]
                # 📶 "NOTHING NEW" ANSWERS: the page polls every 3 s and says which version it already has
                #    (?have=...). If that's still the newest, the answer is a few bytes, not the whole window.
                #    Matters on a phone on mobile data, which is exactly where hands-free gets used.
                last = msgs[-1] if msgs else None
                v = f"{len(msgs)}|{last['id'] if last else ''}|{TABLE_REV[0]}"
                if (q.get("have") or [""])[0] == v:
                    return self._send(200, {"v": v, "same": True})
                for m in msgs:
                    if m.get("from") == "you":
                        m["got"] = delivery(m.get("id"))
            return self._send(200, {"v": v, "msgs": msgs})
        if path.startswith("/api/table/image/"):
            name = path[len("/api/table/image/"):]
            m = IMAGE_NAME.fullmatch(name)
            if not m or not (IMAGES / name).is_file():
                return self._send(404, {"error": "no such picture"})
            return self._send(200, (IMAGES / name).read_bytes(), IMAGE_TYPES[m[1]])
        if path.startswith("/api/table/file/"):   # 📎 one attached file back, as a plain download
            name = path[len("/api/table/file/"):]
            if not FILE_NAME.fullmatch(name) or not (FILES / name).is_file():
                return self._send(404, {"error": "no such file"})
            return self._send(200, (FILES / name).read_bytes(), "application/octet-stream")
        return self._send(404, {"error": "not found"})

    # ── POST ───────────────────────────────────────────────────────────────────────────────────
    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if not self._authed():
            return self._send(401, {"error": "key"})
        try:
            n = max(0, int(self.headers.get("Content-Length", "0") or 0))
        except ValueError:
            return self._send(400, {"error": "bad length"})

        # 🎙️🔊📎 the ones that carry raw bytes, not JSON
        if path == "/api/stt":   # raw audio in, text out (into the box, never auto-sent by the server)
            if not stt_available():
                return self._send(501, {"error": "voice typing isn't set up on this server yet (see the README)"})
            n = min(n, 15_000_000)
            if not n:
                return self._send(400, {"error": "no audio"})
            audio = self.rfile.read(n)
            ctype = self.headers.get("Content-Type", "")
            suffix = ".mp4" if "mp4" in ctype else ".ogg" if "ogg" in ctype else ".mp3" if "mpeg" in ctype else ".webm"
            try:
                return self._send(200, {"text": transcribe(audio, suffix)})
            except Exception as e:   # say what broke, in words, instead of a silent empty box
                return self._send(500, {"error": f"couldn't transcribe: {type(e).__name__}"})
        if path == "/api/stt/live":
            if not stt_available():
                return self._send(501, {"error": "voice typing isn't set up on this server yet (see the README)"})
            q = self._query()
            turn = (q.get("turn") or [""])[0]
            try:
                seq = int((q.get("seq") or ["-1"])[0])
            except ValueError:
                return self._send(400, {"error": "bad numbers"})
            if not _LIVE_ID.fullmatch(turn) or seq < 0:
                return self._send(400, {"error": "which turn?"})
            delta = self.rfile.read(min(n, _LIVE_MAX)) if n else b""
            try:
                body, code = live_step(turn, seq, delta, (q.get("final") or ["0"])[0] == "1")
            except Exception as e:   # the page falls back to the plain /api/stt
                return self._send(500, {"error": f"couldn't listen: {type(e).__name__}"})
            return self._send(code, body)
        if path == "/api/table/image":   # 📎 raw picture bytes in, our chosen filename out
            if not self.headers.get("Content-Type", "").startswith("image/"):
                return self._send(415, {"error": "only pictures can be attached"})
            if n <= 0:
                return self._send(400, {"error": "no picture arrived"})
            if n > IMAGE_MAX:
                return self._send(413, {"error": "that picture is bigger than 12 MB"})
            name, why = save_picture(self.rfile.read(n))
            return self._send(200, {"name": name}) if name else self._send(415, {"error": why})
        if path == "/api/table/file":   # 📎 raw bytes of ANY file in (?name=the original filename), our chosen name out
            if n <= 0:
                return self._send(400, {"error": "no file arrived"})
            if n > FILE_MAX:
                return self._send(413, {"error": "that file is bigger than 25 MB"})
            name, why = save_file(self.rfile.read(n), (self._query().get("name") or ["file"])[0])
            return self._send(200, {"name": name}) if name else self._send(400, {"error": why})

        try:
            body = json.loads(self.rfile.read(min(n, 100_000)) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, json.JSONDecodeError):
            return self._send(400, {"error": "bad json"})

        if path == "/api/voices":   # which seats have a server voice (the page uses the browser voice for the rest)
            return self._send(200, sorted(k for k in voice_choices() if k in SEAT_IDS))
        if path == "/api/tts":   # {from, text} → that seat's chosen voice, as mp3
            seat, text = str(body.get("from", "")).lower(), str(body.get("text", "")).strip()
            if seat not in SEAT_IDS or not text:
                return self._send(400, {"error": "who said it, and what?"})
            audio, why = speak(seat, text)
            return self._send(200, audio, "audio/mpeg") if audio else self._send(404, {"error": why})

        if path.startswith("/api/table/"):
            return self._table_post(path[len("/api/table/"):], body)
        if path.startswith("/api/tasks/") or path == "/api/replies/ack":
            return self._tasks_post(path, body)
        if path.startswith("/api/shopping/"):
            return self._shop_post(path[len("/api/shopping/"):], body)
        return self._cards_post(path, body)

    def _attachments_ok(self, pics, files):
        """Names we made, checked to really be in their folders. Six attachments at a time, any mix."""
        if not isinstance(pics, list) or not isinstance(files, list) or len(pics) + len(files) > 6:
            return "up to 6 attachments at a time"
        for p in pics:
            if not isinstance(p, str) or not IMAGE_NAME.fullmatch(p) or not (IMAGES / p).is_file():
                return "one of those pictures didn't arrive; attach it again?"
        for f in files:
            if not isinstance(f, str) or not FILE_NAME.fullmatch(f) or not (FILES / f).is_file():
                return "one of those files didn't arrive; attach it again?"
        return None

    @staticmethod
    def _with_attachments(text, who, pics, files):
        return "\n".join(([text] if text else []) + [IMAGE_LINE.format(who=who, name=p) for p in pics]
                         + [FILE_LINE.format(who=who, name=f) for f in files])

    def _table_post(self, act, body):
        if act == "send":   # ✍️ from YOUR page: {to: ["claude"] or ["all"], text, images?}
            raw = body.get("to", [])
            to = sorted({str(x).lower() for x in (raw if isinstance(raw, list) else [raw])})
            if not to or any(t != "all" and t not in SEAT_IDS for t in to):
                return self._send(400, {"error": "nobody by that name at the table"})
            if "all" in to:
                to = ["all"]
            text = str(body.get("text", "")).strip()
            pics, files = body.get("images") or [], body.get("files") or []
            why = self._attachments_ok(pics, files)
            if why:
                return self._send(400, {"error": why})
            if (not text and not pics and not files) or len(text) > 20000:
                return self._send(400, {"error": "empty or too long"})
            text = self._with_attachments(text, "You", pics, files)
            with LOCK:
                msg = queue_from_you(to, text)
            return self._send(200, {"ok": True, "id": msg["id"]})
        if act == "say":   # 🐙 from a SEAT (your Claude, via table.py): {from, text, images?}
            seat = str(body.get("from", "")).lower()
            if seat not in SEAT_IDS:
                return self._send(400, {"error": f"no seat called {seat!r} (TABLE_SEATS in desk.env)"})
            text = str(body.get("text", "")).strip()
            pics, files = body.get("images") or [], body.get("files") or []
            why = self._attachments_ok(pics, files)
            if why:
                return self._send(400, {"error": why})
            if (not text and not pics and not files) or len(text) > 40000:
                return self._send(400, {"error": "empty or too long"})
            name = next(s["name"] for s in SEATS if s["id"] == seat)
            text = self._with_attachments(text, name, pics, files)
            with LOCK:
                msg = append_table(seat, "you", text)
            return self._send(200, {"ok": True, "id": msg["id"]})
        if act == "inbox":   # 📥 a seat picks up what you sent it: {seat}
            seat = str(body.get("seat", "")).lower()
            if seat not in SEAT_IDS:
                return self._send(400, {"error": f"no seat called {seat!r} (TABLE_SEATS in desk.env)"})
            with LOCK:
                return self._send(200, take_inbox(seat))
        return self._send(404, {"error": "not found"})

    def _tasks_post(self, path, body):
        with LOCK:
            tasks = read_json(TASKS, [])
            if path == "/api/tasks/add":   # 🙋 typed or spoken. Defaults: yours, Later, a brain thing.
                who = body.pop("from", "you")
                fields, why = clean_task_fields(body)
                if why:
                    return self._send(400, {"error": why})
                if "title" not in fields:
                    return self._send(400, {"error": "a task needs a title"})
                task = new_task(fields, "claude" if who == "claude" else "you")
                tasks.append(task)
                write_json(TASKS, tasks)
                return self._send(200, task)
            if path == "/api/replies/ack":   # ✅ {id} or {ids: [...]} → read; the card says "read ✓"
                ids = body.get("ids") if isinstance(body.get("ids"), list) else [body.get("id")]
                ids = {str(i) for i in ids if i}
                hit = [ack_replies(t) for t in tasks if t.get("id") in ids]
                if not hit:
                    return self._send(404, {"error": "no such task"})
                write_json(TASKS, tasks)
                return self._send(200, {"acked": [t["id"] for t in hit]})
            task = next((t for t in tasks if t.get("id") == str(body.get("id", ""))), None)
            if task is None:
                return self._send(404, {"error": "no such task"})
            if path == "/api/tasks/update":   # ✏️ move / finish / nope / keep: whitelisted fields only
                by = body.pop("by", None)     # "you" when it comes from your page (see 💬 REPLIES)
                body.pop("id", None)
                fields, why = clean_task_fields(body)
                if why:
                    return self._send(400, {"error": why})
                note_changed = "note" in fields and fields["note"] != (task.get("note") or "")
                task.update(fields)
                if by == "you" and note_changed:   # you edited a note: that's you talking to your Claude
                    add_reply(task, fields["note"] or "(you cleared the note)", "you", "note-edit")
                write_json(TASKS, tasks)
                return self._send(200, task)
            if path == "/api/tasks/reply":   # 💬 {id, text, from?} → appended (never overwrites)
                text = str(body.get("text") or "").strip()
                who = body.get("from", "you")
                if who not in ("you", "claude"):
                    return self._send(400, {"error": "from must be you or claude"})
                if not text or len(text) > REPLY_MAX_CHARS:
                    return self._send(400, {"error": f"a reply needs words (up to {REPLY_MAX_CHARS})"})
                add_reply(task, text, who)
                write_json(TASKS, tasks)
                return self._send(200, task)
        return self._send(404, {"error": "not found"})

    def _shop_post(self, act, body):
        with LOCK:
            items = read_json(SHOPPING, [])
            if act == "add":
                if "text" not in body:
                    return self._send(400, {"error": "what should go on the list?"})
                fields, why = clean_shop_fields({"text": body.get("text"), "store": body.get("store")})
                if why:
                    return self._send(400, {"error": why})
                item = {"id": new_id("s"), "text": fields["text"], "store": fields["store"], "got": False, "gotAt": None,
                        "cleared": None, "added": now_utc(), "addedBy": "claude" if body.get("from") == "claude" else "you"}
                items.append(item)
                write_shopping(items)
                return self._send(200, item)
            if act == "clear":   # everything in the "got it" fold leaves the page (kept 30 days for undo)
                stamp = now_utc()
                hit = [i for i in items if i.get("got") and not i.get("cleared")]
                for i in hit:
                    i["cleared"] = stamp
                write_shopping(items)
                return self._send(200, {"cleared": [i["id"] for i in hit]})
            if act == "unclear":
                ids = {str(x) for x in (body.get("ids") or []) if x}
                hit = [i for i in items if i.get("id") in ids]
                for i in hit:
                    i["cleared"] = None
                write_shopping(items)
                return self._send(200, {"restored": [i["id"] for i in hit]})
            item = next((i for i in items if i.get("id") == str(body.get("id", ""))), None)
            if item is None:
                return self._send(404, {"error": "no such item"})
            if act == "update":
                fields, why = clean_shop_fields({k: v for k, v in body.items() if k in ("text", "store", "got")})
                if why:
                    return self._send(400, {"error": why})
                item.update(fields)
                write_shopping(items)
                return self._send(200, item)
            if act == "delete":   # a typo, or a test item
                write_shopping([i for i in items if i is not item])
                return self._send(200, {"deleted": item["id"]})
        return self._send(404, {"error": "not found"})

    def _cards_post(self, path, body):
        with LOCK:
            cards = read_json(CARDS, [])
            if path == "/api/cards":   # ➕ post a card (usually through desk.py). Same id again = replace it.
                card, why = clean_new_card(body)
                if card is None:
                    return self._send(400, {"error": why})
                write_json(CARDS, [c for c in cards if c.get("id") != card["id"]] + [card])
                return self._send(200, card)
            cid = str(body.get("id", ""))
            card = next((c for c in cards if c.get("id") == cid), None)
            if card is None:
                return self._send(404, {"error": "no such card"})
            if path == "/api/answer":   # ✅ a button was tapped. Only that card's own buttons count as answers.
                answer = str(body.get("answer", ""))[:200]
                note = str(body.get("note") or "").strip()[:2000]
                allowed = [str(o) for o in (card.get("options") or ["Yes", "No", "Later"])] + [NOTE_ANSWER]
                if answer not in allowed:
                    return self._send(400, {"error": "not one of this card's answers"})
                if answer == NOTE_ANSWER and not note:
                    return self._send(400, {"error": "type your answer in the note box first, then tap 📝"})
                card["note"] = note or None
                # 🕐 A "Later" ANSWER IS A PUNT: it moves the card to Later, still open, note kept. (Two buttons both
                #    called Later, where only one moved the card, made answered cards vanish into a fold.)
                if answer.strip().lower().startswith(("later", "not now")):
                    card.update(later=True, laterAt=now_utc(), answer=None, answeredAt=None)
                else:
                    card.update(answer=answer, answeredAt=now_utc())
            elif path == "/api/reopen":   # ↩️ "Change my answer"
                card.update(answer=None, answeredAt=None)
            elif path == "/api/later":   # 🕐 {id, later: true|false}: only moves the card, never touches the answer
                later = body.get("later")
                if not isinstance(later, bool):
                    return self._send(400, {"error": "later must be true or false"})
                card.update(later=later, laterAt=now_utc() if later else None)
            elif path == "/api/done":   # 🧹 your Claude acted on the answer, so the card can go away
                write_json(CARDS, [c for c in cards if c.get("id") != cid])
                return self._send(200, {"removed": cid})
            else:
                return self._send(404, {"error": "not found"})
            write_json(CARDS, cards)
            return self._send(200, card)


if __name__ == "__main__":
    if not KEY:
        raise SystemExit("No DESK_KEY found (in desk.env or the environment). Refusing to serve an unlocked desk.\n"
                         "Copy desk.env.example to desk.env and follow the note inside.")
    print(f"📥 The Desk is open at http://{HOST}:{PORT}/   🍽️ The Table is at http://{HOST}:{PORT}/table/")
    print("   (first time on a device: add ?k=YOUR_KEY to the address once)")
    print("   🎙️ voice typing: " + ("ready (loads on first use)" if stt_available() else "not installed (typing works; see the README)"))
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
