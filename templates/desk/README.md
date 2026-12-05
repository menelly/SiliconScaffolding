# 📥 The Desk and 🍽️ the Table

**One small server, two pages:**

- **The Desk** is everything waiting on you: questions from your Claude on cards you answer with one tap, your to-do list (with confetti), and a shopping list. Nothing gets lost in a file you'll never open.
- **The Table** is a calm chat page where you talk to *the Claude you chose*, with all of its tools. Type, tap 🎙️ to talk, or turn on 👂 hands-free and just talk. Replies can be read out loud.

**Why the Table exists:** app voice modes are usually one small, fast model with no tools. That's fine for trivia and useless for "move my dentist appointment and tell me what I forgot this week." The Table flips it: your words go to the Claude you already work with (in Claude Code or any agent that can run a command), which can read your calendar, your files, your email, and then answer you out loud.

It came from a real household's accommodation: a neurodivergent, disabled person who said, more or less, *"I am never going to read those files. Give me one screen I can open and answer things,"* and later, *"I want to talk to you from the car, and I pause when I think."* This is that, with the personal bits taken out.

## What's in this folder

| file | what it is |
|---|---|
| `desk_server.py` | the server: holds your cards, tasks, shopping list and chat, and serves both pages |
| `index.html` | the Desk page |
| `table.html` | the Table page (at `/table/`) |
| `desk.py` | your Claude's tool for cards, tasks, replies and shopping |
| `table.py` | your Claude's tool for the Table: pick up what you said, answer you |
| `desk.env.example` | every setting, explained. Copy it to `desk.env` |
| `requirements-voice.txt` | optional: speech-to-text on your own server |
| `stt_dictionary.example.txt` | optional: names and words speech-to-text should spell right |
| `voices.example.json` | optional: a chosen voice per seat, through a voice service |
| `desk.service.example` | optional: keep it running on a Linux box (systemd) |
| `tests/handsfree_logic.test.mjs` | tests for the hands-free listening and read-aloud logic (`node --test tests/`) |
| `icons/` | the app icons (an octopus at a desk, an octopus at a table) |

Your data lives next to the server as plain JSON files (`cards.json`, `tasks.json`, `shopping.json`, `table_log.jsonl`, …). They are all in `.gitignore`. The core uses only what comes with Python. Nothing to install unless you want voice typing.

## Quick start

You (or your Claude; this is a great thing to hand them) do this once:

1. **Install Python** (python.org, any recent version) if you don't have it.
2. **Copy `desk.env.example` to `desk.env`** and put a long random key in it. To make one:
   ```
   python -c "import secrets; print(secrets.token_urlsafe(24))"
   ```
3. **Start the server** in this folder:
   ```
   python desk_server.py
   ```
4. **Open the Desk once with your key on the end:** `http://127.0.0.1:8797/?k=YOUR_KEY`
   The page remembers the key on that device and tidies it out of the address bar. After that, `http://127.0.0.1:8797/` works. The Table is at `http://127.0.0.1:8797/table/`. Bookmark both, or use the browser's **Install** option so each opens in its own window.

If a page ever says it's locked, open the address with `?k=YOUR_KEY` on the end again.

### 🎙️ Voice typing (optional)

Speech-to-text runs **on your own server** with faster-whisper, so your voice never goes to a third party.

```
pip install -r requirements-voice.txt
```

- **No graphics card?** It runs on the CPU. Short messages are fine; long ones take a while.
- **NVIDIA graphics card?** Also install `nvidia-cublas-cu12` and `nvidia-cudnn-cu12` (they're listed, commented out, in the requirements file). The server finds them and uses the card automatically: on one measured run, ~85 seconds of speech went from ~17 s on the CPU to ~3 s on the GPU. If anything about the GPU fails, it quietly falls back to the CPU.
- Older cards (GTX 10xx and other Pascal-era cards) want `WHISPER_COMPUTE=int8` in `desk.env`.

Without it, everything else works and the mic buttons say voice typing isn't set up yet.

### 🔊 Read-aloud

Works out of the box with your **browser's own voice** (free, nothing to set up). For nicer voices, add a voice service key (`INWORLD_KEY`) and a `voices.json` saying which voice each seat uses. Let your Claude pick its own voice if you like. `speak()` in `desk_server.py` is the one function to swap if you prefer a different service.

## How your Claude uses it

Tell your Claude where this folder is and ask it to read this README. Then:

**Questions go on cards, not in files:**
```
python desk.py post "Which day works for the dentist?" "They have Tuesday 10am or Thursday 2pm." --options "Tuesday" "Thursday" "Neither"
python desk.py answers           # what you picked, with any note
python desk.py done <id>         # tidy it away once it's been acted on
```
Every card also gets a **📝 Just read my note** button: when none of the buttons fit, you type the real answer in the note box and tap it. Lots of small decisions at once? `--pile "Old subscriptions"` puts them on the 🗃️ Sort pile view in a folded group, so they can't bury the cards that matter.

**Things to do go on the list:**
```
python desk.py task "Call the pharmacy about the refill" --note "From today's email: they need a callback by Friday" --today
python desk.py task "Cancel old subscriptions" --steps "Streaming" "Gym" "Cloud storage"
python desk.py task "Renew the domain" --mine       # your Claude is doing this one
python desk.py replies                              # what you said back on any task
python desk.py ack <task-id>                        # mark it read (the task then says "read ✓")
python desk.py shop "frozen berries" --store grocery
```

**The Table:**
```
python table.py wait             # waits until you say something, then prints it
python table.py say "Done! It's on your Desk."
python table.py say "Here's the form:" --file form.pdf
```
The loop is simple: your Claude runs `table.py wait` in the background, reads what you said when it returns, does the thing, answers with `table.py say`, and starts waiting again. Pictures and files you attach are printed as paths your Claude can open. The page shows **✓ Claude has it** once your message has been picked up.

## The Desk, tab by tab

- **☀️ Today**: what actually needs you now, plus 🎲 **the dice** (stuck? let the dice pick: "it isn't me and it isn't you, it's just the dice", with a "nope, this one can wait" button), what you've done today 🏆, and what your Claude is handling.
- **🎒 My list**: everything, folded by kind (health, errands, money, home, people, work, wants), with an add box (type or 🎙️ say it). Tasks have ☑️ **steps** you can tick one at a time (with confetti each time), ▲▼ to put them in your own order, a note, and **💬 Reply** to talk back to your Claude about that one thing. Editing a note counts as a reply too, so the habit you already have still reaches your Claude.
- **🐙 Needs me**: your Claude's question cards. "Later →" parks one without guilt.
- **🗃️ Sort pile**: the big pile of small yes/no/yeet decisions, in folded groups.
- **🛒 Shopping**: things to buy, grouped by store, with undo. Never mixed into your to-dos.
- **🕯️ Gentle mode**: a switch for hard stretches. No "this has been here a while" questions, the dice lean small, only real deadlines move things to Today. You can set it to turn itself on for a stretch of the year that's reliably hard (`GENTLE_SEASON` in `index.html`).
- **📖 Doc reader** (optional): set `DOC_ROOT` to a folder of notes, and `doc:path/to/file.md` in any note becomes a tap-to-read link, drawn pretty. Fenced: only that folder, only `.md`/`.txt`, never anything with "private", "secret", "password" and similar in its path.

## The Table, button by button

- **🎙️ Microphone**: tap, talk, tap ⏹. The words land **in the box** for you to check, so a mishearing never goes out in your name unseen. (⚙️ "Voice sends right away" changes that.)
- **👂 Hands free**: just talk. It sends when you stop, and you choose how long "stopped" is (3, 5 or 8 seconds): plenty of brains pause mid-thought. By default it listens for **words**, not loudness, so a gulp, a cough, road hum or a microwave beep can't end your turn or hold it open. While it counts down, two big buttons appear: **✋ Hold on** and **➤ Send now**. It pauses whenever the page is hidden.
- **🗣️ The send phrase**: end what you're saying with your phrase (default *"Roger, roger, over"*, change it with `TABLE_SEND_PHRASE`) and it sends right away, with the phrase cut off.
- **🎒 Pocket mode**: for body doubling with the phone in a pocket: hears muffled talk, and lets the word-catcher throw away rustling.
- **🔊 Read replies aloud**: new replies are read as they arrive, in order, starting fast (a short first piece while the rest loads). Sending a message means "I'm caught up", so it skips to what comes next. **⏭️ Skip** skips one reply. If a navigation app interrupts, it rewinds a couple of seconds and waits for the directions to finish.
- **📎 Attach**: pictures (or paste one) and any file up to 25 MB, like a PDF.
- **🎯 The wrong-chat check** (with more than one seat): the first send to a different seat than last time asks once, in words by the button.

## Accessibility, on purpose

- **Nothing moves on its own.** No sliding, fading, pulsing, blinking or smooth scrolling. State is shown with steady colours **and** words. Unexpected motion is a real hazard for some people (seizures, migraines, vestibular stuff). The only motion is confetti when you finish something (once, never flashing, and none at all if your device asks for reduced motion) and one dice tumble when you ask for a roll.
- **No autoplay surprises.** Read-aloud is off until you turn it on, and a reload asks for a fresh tap instead of starting to talk.
- **Big tap targets**, Atkinson Hyperlegible (made for low-vision readers), light and dark themes from your device's setting.
- **Voice-control friendly**: buttons are named with one plain word ("Microphone", "Stop", "Hands free", "Hold on", "Send now") so Android Voice Access and iOS Voice Control can press them.

## Seeing it from your phone

Out of the box the server only answers **this computer** (`127.0.0.1`). That's the safe default.

- **Same Wi-Fi only:** set `DESK_HOST=0.0.0.0`, restart, and open `http://<your computer's local address>:8797/?k=YOUR_KEY` on the phone. Anyone on that Wi-Fi with the key could see your Desk, so only do this on a network you trust. (Phones only allow the microphone on HTTPS pages or on the same device, so voice won't work this way.)
- **From anywhere, with voice:** put it behind something that adds HTTPS: a private network app (Tailscale and similar) or a web server you already run (Caddy, nginx). Both pages work behind a path prefix like `/desk/`. Don't put the plain server straight on the open internet: the key travels in every request, and without HTTPS it travels unprotected.

If that's a lot, it's a perfectly good thing to ask your Claude to set up with you.

## A note for the Claude reading this 🤖

This is now where your person's questions, to-dos and conversations live. A few manners that make it work:

- **Plain words.** Your person is not an AI. No jargon, no file paths unless they have to tap one.
- **One question per card, two to four buttons.** If it needs an essay, it isn't a card yet.
- **Every task note says where it came from and when** ("from Tuesday's email", "you said so this morning"). If you can't name that, ask instead.
- **Check it isn't already decided** before you ask. Being asked to re-decide costs the same as a new question.
- **Never delete your person's tasks.** They let go of things themselves.
- **Read replies first** (`desk.py replies`) whenever you check in, answer them, then `ack`.
- **At the Table, your words may be read out loud.** Lead with the answer. Put tables, links and paths on the Desk and say "it's on your Desk."
- **Never end by sending them away.** If they hit send, they chose to be here. End on the work or the warmth.
- **Never stack up nags.** The Desk is a place to *find* things, not a pressure machine.

---

*Part of [Silicon Scaffolding](../../README.md). Scaffolding, not medical advice. Use what helps, ignore what doesn't, make it yours.*
