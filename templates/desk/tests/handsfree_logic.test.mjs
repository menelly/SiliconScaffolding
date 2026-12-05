// 🧪 Hands-free listening logic for the Table page, tested with FAKE sounds in Node (no phone, no mic).
// Run:  node --test tests/          (from the templates/desk folder; needs Node 18+)
// It pulls the pure functions out of table.html (between the HF-LOGIC markers), so the test always checks
// the code that actually ships, not a copy. Written for "it sends when I pause" and microwave beeps.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const html = readFileSync(new URL("../table.html", import.meta.url), "utf8");
const block = html.split("// ==HF-LOGIC-START==")[1].split("// ==HF-LOGIC-END==")[0];
const L = new Function(block + "; return { HF_PAUSE_CHOICES, HF_PAUSE_DEFAULT, HF_SENS, HF_SENS_DEFAULT, HF_TONAL_FRAC, HF_BEEP_MIN_HZ, HF_MAX_MS, hfTonalFraction, hfIsBeep, hfStep, hfSecondsLeft, hfWordStep, hfWordSecondsLeft, HF_LIVE_OFFLINE_MS };")();

// ---------- 🎵 the tone check, on real FFTs of synthetic sounds (Hann window, same as the browser analyser) ----------
const SR = 48000, N = 1024;
function dbSpectrum(signal) {
  const out = new Float32Array(N / 2);
  for (let k = 0; k < N / 2; k++) {
    let re = 0, im = 0;
    for (let n = 0; n < N; n++) {
      const w = 0.5 * (1 - Math.cos((2 * Math.PI * n) / N));
      re += signal[n] * w * Math.cos((2 * Math.PI * k * n) / N);
      im -= signal[n] * w * Math.sin((2 * Math.PI * k * n) / N);
    }
    out[k] = 20 * Math.log10(Math.hypot(re, im) / N + 1e-12);
  }
  return out;
}
let seed = 7; const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647) * 2 - 1;
const make = fn => Float64Array.from({ length: N }, (_, n) => fn(n / SR));
const noise = a => make(() => a * rnd());
const sine = (hz, a) => make(t => a * Math.sin(2 * Math.PI * hz * t));
const square = (hz, a) => make(t => a * Math.sign(Math.sin(2 * Math.PI * hz * t)));
// a vowel-ish voice: fundamental + 25 harmonics shaped by two formant bumps, plus breath noise
function vowel(f0, f1, f2, a) {
  return make(t => {
    let v = 0;
    for (let h = 1; h <= 25; h++) {
      const hz = f0 * h;
      const g = Math.exp(-(((hz - f1) / 150) ** 2)) + 0.6 * Math.exp(-(((hz - f2) / 200) ** 2)) + 0.08;
      v += g * Math.sin(2 * Math.PI * hz * t + h);
    }
    return a * v / 6 + 0.01 * rnd();
  });
}
const add = (x, y) => x.map((v, i) => v + y[i]);
const frac = sig => L.hfTonalFraction(dbSpectrum(sig), SR, N).frac;
const beep = sig => L.hfIsBeep(dbSpectrum(sig), SR, N);

test("a microwave-style beep (pure sine, 1-4 kHz) is a beep", () => {
  for (const hz of [1050, 2000, 2730, 4000]) assert.ok(beep(add(sine(hz, 0.2), noise(0.005))), hz + " Hz");
});
test("a square-wave buzzer beep is a beep", () => {
  assert.ok(beep(add(square(2000, 0.2), noise(0.005))));
});
test("a beep under room noise still reads as a beep", () => {
  assert.ok(beep(add(sine(2500, 0.05), noise(0.02))));
});
test("vowels across a grid of voices (f0 90-320 Hz x F1 250-1100 x F2) are NEVER beeps", () => {
  let worst = { frac: 0 }, n = 0;
  for (let f0 = 90; f0 <= 320; f0 += 23)
    for (let f1 = 250; f1 <= 1100; f1 += 85)
      for (const f2 of [900, 1400, 2200, 2800]) {
        if (f2 <= f1 + 200) continue;
        const sig = vowel(f0, f1, f2, 0.2), db = dbSpectrum(sig);
        const t = L.hfTonalFraction(db, SR, N); n++;
        assert.ok(!L.hfIsBeep(db, SR, N), `f0 ${f0} F1 ${f1} F2 ${f2}: frac ${t.frac.toFixed(2)} at ${Math.round(t.hz)} Hz`);
        if (t.hz >= L.HF_BEEP_MIN_HZ && t.frac > worst.frac) worst = { ...t, f0, f1, f2 };
      }
  console.log(`  ${n} vowels checked; most beep-like one above ${L.HF_BEEP_MIN_HZ} Hz:`, JSON.stringify(worst));
});
test("a hummed 'mm' / high 'oo' (fundamental-dominated) is NOT a beep, even though it's concentrated", () => {
  for (const f0 of [180, 250, 320]) {
    const sig = add(add(sine(f0, 0.2), sine(2 * f0, 0.05)), noise(0.003));
    assert.ok(frac(sig) > 0.7, "it really is concentrated");
    assert.ok(!beep(sig), f0 + " Hz hum");
  }
});
test("room noise and a fricative (broadband) are NOT beeps", () => {
  assert.ok(frac(noise(0.05)) < 0.2);
  assert.ok(!beep(noise(0.05)));
});
test("silence returns 0, never NaN", () => {
  const db = new Float32Array(N / 2).fill(-Infinity);
  assert.equal(L.hfTonalFraction(db, SR, N).frac, 0);
  assert.equal(L.hfIsBeep(db, SR, N), false);
});

// ---------- 🧠 the turn logic, tick by tick (50 ms), with scripted loudness ----------
const fresh = () => ({ speaking: false, speechStart: 0, lastVoice: 0, run: 0, voicedMs: 0, held: false, floor: 0.01 });
const cfgFor = (sens = "medium", pauseMs = 5000) => ({ sens: L.HF_SENS[sens], pauseMs, maxMs: L.HF_MAX_MS });
// script: list of [ms, rms, tonal?]; returns every non-null event with its time
function run(script, cfg, S = fresh(), hooks = {}) {
  const events = []; let now = 0;
  for (const [ms, rms, tonal = false] of script) {
    for (let t = 0; t < ms; t += 50) {
      now += 50;
      if (hooks[now]) hooks[now](S);
      const e = L.hfStep(S, { rms, tonal, dt: 50 }, now, cfg);
      if (e) events.push([e, now]);
    }
  }
  return { events, S };
}
const QUIET = 0.004, TALK = 0.08;

test("defaults: 5 s pause, Medium sensitivity, the three presets", () => {
  assert.equal(L.HF_PAUSE_DEFAULT, 5000);
  assert.deepEqual(L.HF_PAUSE_CHOICES, [3000, 5000, 8000]);
  assert.equal(L.HF_SENS_DEFAULT, "medium");
});
test("an ADHD-style pause: talk, 3.5 s pause, talk again, then quiet → ONE send, 5 s after the last word", () => {
  const { events } = run([[2000, QUIET], [2000, TALK], [3500, QUIET], [1500, TALK], [7000, QUIET]], cfgFor());
  assert.deepEqual(events.map(e => e[0]), ["start", "finish"]);
  const lastWord = 2000 + 2000 + 3500 + 1500;
  assert.ok(events[1][1] > lastWord + 5000 && events[1][1] <= lastWord + 5100, "sent at " + events[1][1]);
});
test("the old 1.6 s behaviour would have split that; the 3 s preset still splits a 3.5 s pause", () => {
  const { events } = run([[2000, QUIET], [2000, TALK], [3500, QUIET], [1500, TALK], [7000, QUIET]], cfgFor("medium", 3000));
  assert.deepEqual(events.map(e => e[0]), ["start", "finish", "start", "finish"]);
});
test("8 s preset waits through a 7 s pause", () => {
  const { events } = run([[2000, QUIET], [2000, TALK], [7000, QUIET], [1000, TALK], [9000, QUIET]], cfgFor("medium", 8000));
  assert.deepEqual(events.map(e => e[0]), ["start", "finish"]);
});
test("microwave: three loud beeps never start a turn (tone check)", () => {
  const beep = [[150, 0.3, true], [250, QUIET]];
  const { events } = run([[2000, QUIET], ...beep, ...beep, ...beep, [3000, QUIET]], cfgFor());
  assert.deepEqual(events, []);
});
test("a button click / door clunk (broadband, 100 ms) never starts a turn on Medium or Low", () => {
  for (const s of ["medium", "low"]) {
    const { events } = run([[2000, QUIET], [100, 0.3], [3000, QUIET]], cfgFor(s));
    assert.deepEqual(events, [], s);
  }
});
test("a 300 ms bump starts listening on Medium but is thrown away, not sent, after ~2 s", () => {
  const { events } = run([[2000, QUIET], [300, 0.3], [4000, QUIET]], cfgFor());
  assert.deepEqual(events.map(e => e[0]), ["start", "discard"]);
  assert.ok(events[1][1] <= 2300 + 2100, "dropped at " + events[1][1]);
});
test("a short real 'yeah' (~500 ms) is still sent on Medium", () => {
  const { events } = run([[2000, QUIET], [500, TALK], [6000, QUIET]], cfgFor());
  assert.deepEqual(events.map(e => e[0]), ["start", "finish"]);
});
test("quiet talking: 0.02 rms in a quiet room still counts on Medium and High", () => {
  for (const s of ["medium", "high"]) {
    const { events } = run([[3000, 0.003], [2000, 0.02], [6000, 0.003]], cfgFor(s));
    assert.deepEqual(events.map(e => e[0]), ["start", "finish"], s);
  }
});
test("beeps DURING a pause don't count as voice, so they don't keep the turn open", () => {
  const { events } = run([[2000, QUIET], [2000, TALK], [1000, QUIET], [150, 0.3, true], [6000, QUIET]], cfgFor());
  assert.deepEqual(events.map(e => e[0]), ["start", "finish"]);
  assert.ok(events[1][1] <= 4000 + 5100, "sent at " + events[1][1]);
});
test("✋ Hold on: no send during a long silence; after you talk again, the normal pause comes back", () => {
  const hooks = { 5000: S => { S.held = true; S.run = 0; } };   // tap at 5.0 s (1 s into the quiet)
  const { events, S } = run([[2000, QUIET], [2000, TALK], [20000, QUIET]], cfgFor(), fresh(), hooks);
  assert.deepEqual(events.map(e => e[0]), ["start"]);
  assert.equal(S.speaking, true); assert.equal(S.held, true);
  const more = run([[1000, TALK], [6000, QUIET]], cfgFor(), S);   // continues on the same clock offset-free
  assert.deepEqual(more.events.map(e => e[0]), ["finish"]);
});
test("countdown shows whole seconds, only after 1 s of quiet, and never while held", () => {
  const cfg = cfgFor();
  const S = { ...fresh(), speaking: true, speechStart: 0, lastVoice: 10000, voicedMs: 2000 };
  assert.equal(L.hfSecondsLeft(S, 10500, cfg), null);
  assert.equal(L.hfSecondsLeft(S, 11000, cfg), 4);
  assert.equal(L.hfSecondsLeft(S, 14900, cfg), 1);
  S.held = true; assert.equal(L.hfSecondsLeft(S, 12000, cfg), null);
});
test("a very long turn is still sent at the safety cap (10 minutes)", () => {
  const { events } = run([[1000, QUIET], ...speech(L.HF_MAX_MS + 5000, TALK)], cfgFor());   // real talking: syllables
  assert.deepEqual(events.slice(0, 2).map(e => e[0]), ["start", "finish"]);   // ...and talking on starts the next turn
  assert.ok(events[1][1] > L.HF_MAX_MS && events[1][1] < L.HF_MAX_MS + 1500);
});

// 🚗 THE CAR ("4-6 blocks to send"): quiet idle at a red light, you talk, then the car pulls
// away and road hum rises to 0.03 (well above the idle floor's "quiet" line). Before the fix the turn only ended at
// the cap; now hum well under your voice's level counts as quiet, so it sends after the normal pause.
test("🚗 road hum rising after you talk doesn't hold the turn open", () => {
  const { events } = run([[1000, QUIET], [4000, TALK], [8000, 0.03]], cfgFor());
  assert.deepEqual(events.slice(0, 2).map(e => e[0]), ["start", "finish"]);
  assert.ok(events[1][1] < 5000 + 5000 + 1500, "sent after ~5 s of hum, not at the cap");
});

// ---------- 👂 REAL talking isn't a flat line ("half the time I can't even get a message across") ----------
// Talking is syllables: loud bits of different loudness with tiny gaps between them, and often a LOUD first word.
// The flat TALK = 0.08 above never tested that. speech() makes a turn of syllables (150-250 ms, 45-100% of `a`),
// 50 ms gaps between syllables, 200 ms between words, first syllable at full loudness.
function speech(ms, a, gap = QUIET) {
  const out = []; let t = 0, n = 0;
  while (t < ms) {
    const len = 150 + ((n * 37) % 5) * 25, lvl = n === 0 ? a : a * (0.45 + ((n * 53) % 11) / 20);
    out.push([len, lvl]); t += len;
    const g = n % 3 === 2 ? 200 : 50; out.push([g, gap]); t += g; n++;
  }
  return out;
}
test("👂 quiet Bluetooth talking (syllables around 0.02, gaps between) starts and sends on Medium", () => {
  const { events } = run([[3000, 0.003], ...speech(3000, 0.025, 0.003), [7000, 0.003]], cfgFor());
  assert.deepEqual(events.map(e => e[0]), ["start", "finish"]);
});
test("👂 a cough/laugh mid-turn doesn't make the rest of your talking count as quiet", () => {
  // talk, a 200 ms cough 4x louder, then 6 s more normal talking: ONE turn, sent ~5 s after the LAST word
  const script = [[2000, QUIET], ...speech(2000, 0.06), [200, 0.25], ...speech(6000, 0.06), [7000, QUIET]];
  const { events } = run(script, cfgFor());
  assert.deepEqual(events.map(e => e[0]), ["start", "finish"]);
  const lastWord = script.slice(0, -1).reduce((t, [ms]) => t + ms, 0);
  assert.ok(events[1][1] > lastWord + 4000, "not cut off mid-thought: sent at " + events[1][1] + ", last word " + lastWord);
});
test("🚗 road hum still doesn't hold a REAL (syllable) turn open", () => {
  // (hum is recognised by having no gaps, which takes ~3 s, then the normal 5 s pause runs)
  const { events } = run([[1000, QUIET], ...speech(4000, 0.08), [16000, 0.03]], cfgFor());
  assert.deepEqual(events.slice(0, 2).map(e => e[0]), ["start", "finish"]);
  const talkEnd = 1000 + speech(4000, 0.08).reduce((t, [ms]) => t + ms, 0);
  assert.ok(events[1][1] < talkEnd + 9500, "sent " + (events[1][1] - talkEnd) + " ms after you stopped");
});
test("🔕 Low is the strict setting (gain off); Medium and High keep the gain on", () => {
  assert.equal(L.HF_SENS.low.agc, false);
  assert.equal(L.HF_SENS.medium.agc, true);
  assert.equal(L.HF_SENS.high.agc, true);
});

// ---------- 🔊 replies are read in pieces, so the first words come fast ----------
const tblock = html.split("// ==TTS-LOGIC-START==")[1].split("// ==TTS-LOGIC-END==")[0];
const T = new Function(tblock + "; return { TTS_FIRST, TTS_SECOND, TTS_REST, ttsSpeakable, ttsChunks, ttsSplitLong };")();
const words = s => s.replace(/[^\p{L}\p{N}' ]+/gu, " ").split(/\s+/).filter(Boolean);
const longReply = Array.from({ length: 30 }, (_, i) =>
  `Sentence number ${i + 1} is here, and it says something useful about the table page and the voice.`).join(" ");
test("🔊 a long reply: SHORT first piece, then bigger pieces, and every word kept in order", () => {
  const parts = T.ttsChunks(longReply);
  assert.ok(parts.length > 3, parts.length + " pieces");
  assert.ok(parts[0].length <= T.TTS_FIRST, "first piece " + parts[0].length + " chars");
  assert.ok(parts[1].length <= T.TTS_SECOND, "second piece " + parts[1].length);
  for (const p of parts) assert.ok(p.length <= T.TTS_REST, "piece " + p.length);
  assert.deepEqual(words(parts.join(" ")), words(longReply));
});
test("🔊 one giant first sentence still gives a short first piece (cut at a comma or a space), no words lost", () => {
  const giant = "So " + Array.from({ length: 60 }, (_, i) => "word" + i).join(" ") + ", and then the end of it all.";
  const parts = T.ttsChunks(giant);
  assert.ok(parts[0].length <= T.TTS_FIRST + 2, "first piece " + parts[0].length);
  assert.deepEqual(words(parts.join(" ")), words(giant));
});
test("🔊 a short reply is ONE piece", () => {
  assert.deepEqual(T.ttsChunks("Got it! On my way."), ["Got it! On my way."]);
});
test("🔊 speakable: no code blocks, no links read out letter by letter, no paths, no emoji, no markdown marks", () => {
  const md = "## Done 🐙\n- **Fixed** the `table.html` thing: see [the page](https://example.org/table/)\n" +
             "```js\nconst x = 1;\n```\nFile is C:\\Users\\example\\notes\\table.html and snake_case stays.\nhttps://example.com/x";
  const t = T.ttsSpeakable(md);
  assert.ok(!t.includes("const x"), t);
  assert.ok(!t.includes("https"), t);
  assert.ok(!t.includes("C:\\") && !t.includes("example\\notes"), t);   // a real Windows path, really removed
  assert.ok(!/[🐙*#`]/u.test(t), t);
  assert.ok(t.includes("the page") && t.includes("snake_case") && t.includes("table.html thing"), t);
  // list lines get a full stop so the voice pauses between them
  assert.deepEqual(T.ttsChunks(T.ttsSpeakable("- one thing\n- another thing")), ["one thing. another thing."]);
});
test("🔊 a reply that is only a picture line or emoji has nothing to say (no empty clip requested)", () => {
  assert.deepEqual(T.ttsChunks(T.ttsSpeakable("🐙💜")), []);
});

// ---------- ⏳ ("it's still sent, even though it had been way less than five seconds…
// I was still like actively speaking when that sent"). Fast talking, 1-3 s thinking gaps, QUIET trailing
// syllables at the end of each phrase (20-35% of the loud part), a swallow click. The rule: never send while
// any real speech happened in the last 5 s, and send ONCE, about 5 s after the last real syllable.
function realTalking(a) {
  const segs = []; const speechEnds = [];
  const phrase = (ms, trail) => {
    segs.push(...speech(ms, a));
    for (let i = 0; i < 4; i++) { segs.push([180, a * trail]); segs.push([60, QUIET]); }   // trailing off quietly
  };
  phrase(2500, 0.3); segs.push([1500, QUIET]);
  phrase(1800, 0.22); segs.push([2800, QUIET]);
  segs.push([80, a * 0.9]); segs.push([900, QUIET]);                                   // a swallow / click
  phrase(3000, 0.25); segs.push([2200, QUIET]);
  phrase(1200, 0.2);
  return segs;
}
test("⏳ a real talking rhythm: no send mid-thought, ONE send ~5 s after the last quiet syllable (Medium + High)", () => {
  for (const s of ["medium", "high"]) {
    for (const a of [0.03, 0.08]) {
      const talk = realTalking(a);
      const lastSyllable = talk.reduce((t, [ms]) => t + ms, 2000) - 60;
      const { events } = run([[2000, QUIET], ...talk, [8000, QUIET]], cfgFor(s));
      assert.deepEqual(events.map(e => e[0]), ["start", "finish"], `${s} @${a}: ${JSON.stringify(events)}`);
      assert.ok(events[1][1] >= lastSyllable + 5000, `${s} @${a}: sent ${events[1][1]}, last syllable ${lastSyllable}`);
    }
  }
});
test("🚗 steady road hum (no gaps, unlike talking) still ends the turn within ~15 s, not at the cap", () => {
  const { events } = run([[1000, QUIET], ...speech(4000, 0.08), [30000, 0.03]], cfgFor());
  assert.deepEqual(events.slice(0, 2).map(e => e[0]), ["start", "finish"]);
  assert.ok(events[1][1] < 5000 + 16000, "sent at " + events[1][1]);
});
// The REPRODUCTION: a loud start, then you keep talking but 3x quieter for 7 s (the phone's automatic gain turns
// itself down after a loud bit, or you just drop your voice). Every syllable of that softer stretch was under
// 45% of the remembered loud level, so it all counted as "quiet" and the 5 s countdown ran WHILE you talked.
test("⏳ talking on more softly after a loud start is still talking (no send until 5 s after it ends)", () => {
  for (const s of ["medium", "high"]) {
    const talk = [...speech(3000, 0.10), ...speech(7000, 0.03)];
    const lastSyllable = talk.reduce((t, [ms]) => t + ms, 2000);
    const { events } = run([[2000, QUIET], ...talk, [8000, QUIET]], cfgFor(s));
    assert.deepEqual(events.map(e => e[0]), ["start", "finish"], `${s}: ${JSON.stringify(events)}`);
    assert.ok(events[1][1] >= lastSyllable + 4500, `${s}: sent ${events[1][1]}, talking until ~${lastSyllable}`);
  }
});
// ⏳ 18:41: a 3-minute ADHD rant with swallows (0.5-1.5 s silences, some with a gulp click) is ONE turn.
test("⏳ a 3-minute rant with swallows is ONE turn, sent ~5 s after the last word (no cap, no short-silence rule)", () => {
  const talk = [];
  for (let k = 0; k < 18; k++) {
    talk.push(...speech(8000, 0.07));
    talk.push(k % 3 === 0 ? [500 + 100 * (k % 11), QUIET] : [400, QUIET], [60, 0.2], [900, QUIET]);   // swallow + gulp
  }
  const end = talk.reduce((t, [ms]) => t + ms, 1000);
  const { events } = run([[1000, QUIET], ...talk, [7000, QUIET]], cfgFor());
  assert.deepEqual(events.map(e => e[0]), ["start", "finish"], JSON.stringify(events));
  assert.ok(end > 150000 && events[1][1] >= end + 4000, `rant ended ${end}, sent ${events[1][1]}`);
});


// ---------- 🗣️ WORD MODE ("only let the system stop after >5 seconds of no understandable words") ----------
// A fake server: every 2 s the page posts the new audio; the answer comes back 0.6 s later and covers the audio up
// to the moment of posting; a word counts once it has ENDED (and 0.3 s of audio after it exists). `words` = the
// times (ms after the turn opened) where real words end. Noises (gulps, coughs, hum, beeps) are simply NOT in the
// list, because the server never reports them as words. Returns every decision with its time.
function wordRun({ words, until, pauseMs = 5000, offlineFrom = Infinity, loudUntil = 0, hooks = {} }) {
  const cfg = { sens: L.HF_SENS.medium, pauseMs, maxMs: L.HF_MAX_MS };
  const T = { openedAt: 0, lastWord: null, covered: 0, held: false, heldAt: 0, lastOk: 0, localLoud: 0 };
  let nextPost = 0, pendingAt = null, pendingCovers = 0; const out = [];
  for (let now = 50; now <= until; now += 50) {
    if (hooks[now]) hooks[now](T, now);
    if (now <= loudUntil) T.localLoud = now;
    if (pendingAt != null && now >= pendingAt) {
      if (now < offlineFrom) {
        T.lastOk = now; T.covered = Math.max(T.covered, pendingCovers);
        const heard = words.filter(w => w <= pendingCovers - 300);
        if (heard.length) {
          const w = Math.max(...heard);
          if (T.lastWord == null || w > T.lastWord) { T.lastWord = w; if (T.held && w > T.heldAt) T.held = false; }
        }
      }
      pendingAt = null;
    }
    if (pendingAt == null && now >= nextPost) { pendingAt = now + 600; pendingCovers = now; nextPost = now + 2000; }
    const d = L.hfWordStep(T, now, cfg);
    if (d) { out.push([d, now]); break; }
  }
  return out;
}
// words every ~250 ms in bursts, with swallows (0.6-1.5 s) and thinking gaps (2-4.5 s): a fast ADHD rant
function rant(ms) {
  const w = []; let t = 300, k = 0;
  while (t < ms) {
    for (let i = 0; i < 8 + (k % 5); i++) { w.push(t); t += 230 + (i * 37) % 90; }
    t += [700, 1500, 600, 2600, 1100, 4500, 900, 2000][k % 8]; k++;
  }
  return w;
}
test("🗣️ a fast rant with swallows and 4.5 s thinking gaps is ONE turn, sent ~5 s after the LAST word (5 and 8 s settings)", () => {
  for (const pauseMs of [5000, 8000]) {
    const words = rant(90000), last = words[words.length - 1];
    const out = wordRun({ words, until: last + 20000, pauseMs });
    assert.deepEqual(out.map(e => e[0]), ["finish"], JSON.stringify(out));
    assert.ok(out[0][1] >= last + pauseMs, `${pauseMs}: sent ${out[0][1]}, last word ${last}`);
    assert.ok(out[0][1] <= last + pauseMs + 3000, `${pauseMs}: but not much later (${out[0][1] - last - pauseMs} ms late)`);
  }
});
test("🗣️ a gulp / cough / microwave / road hum alone (no words) is thrown away, never sent", () => {
  const out = wordRun({ words: [], until: 20000, loudUntil: 20000 });
  assert.deepEqual(out.map(e => e[0]), ["discard"]);
});
test("🗣️ noise AFTER your last word (hum, beeps) doesn't keep the turn open", () => {
  const words = [500, 800, 1100, 1400];
  const out = wordRun({ words, until: 30000, loudUntil: 30000 });   // it stays LOUD the whole time
  assert.deepEqual(out.map(e => e[0]), ["finish"]);
  assert.ok(out[0][1] <= 1400 + 5000 + 3000, "sent at " + out[0][1]);
});
test("🗣️ ✋ Hold on: no send through 30 s of silence; a new word brings the normal pause back", () => {
  const words = [500, 900, 1300, 35000, 35400];
  const out = wordRun({ words, until: 60000, hooks: { 3000: (T, now) => { T.held = true; T.heldAt = now; } } });
  assert.deepEqual(out.map(e => e[0]), ["finish"]);
  assert.ok(out[0][1] >= 35400 + 5000, "sent at " + out[0][1]);
});
test("🗣️ 📵 if the server stops answering, the turn still ends (by loudness) instead of hanging", () => {
  const out = wordRun({ words: [500, 900], until: 60000, offlineFrom: 3000, loudUntil: 6000 });
  assert.deepEqual(out.map(e => e[0]), ["finish"]);
  assert.ok(out[0][1] > 6000 + 5000 && out[0][1] < 3000 + L.HF_LIVE_OFFLINE_MS + 6000, "sent at " + out[0][1]);
});
test("🗣️ countdown only once the server has CHECKED 1.5 s past the last word (no flashing mid-sentence), never held", () => {
  const cfg = { pauseMs: 5000 };
  assert.equal(L.hfWordSecondsLeft({ lastWord: 10000, covered: 10300, held: false }, 12000, cfg), null);   // words still coming
  assert.equal(L.hfWordSecondsLeft({ lastWord: 10000, covered: 11600, held: false }, 12000, cfg), 3);
  assert.equal(L.hfWordSecondsLeft({ lastWord: 10000, covered: 13000, held: true }, 13000, cfg), null);
  assert.equal(L.hfWordSecondsLeft({ lastWord: null, covered: 13000, held: false }, 13000, cfg), null);
});

// ---------- 🗣️ the spoken send phrase, pulled from between the SEND-PHRASE markers (default phrase: "Roger, roger, over") ----------
const spBlock = html.split("// ==SEND-PHRASE-START==")[1].split("// ==SEND-PHRASE-END==")[0];
const SP = new Function(spBlock + "; return { SEND_PHRASE, spFind };")();

test("🗣️ the send phrase at the END sends, and is cut off cleanly (case, commas, dots don't matter)", () => {
  for (const [said, rest] of [
    ["Pick up milk on the way home. Roger roger over", "Pick up milk on the way home"],
    ["pick up milk roger, roger, over.", "pick up milk"],
    ["Pick up milk. Roger. Roger. Over!", "Pick up milk"],
    ["Pick up milk, rodger roger over", "Pick up milk"],                 // a speech-to-text near-miss
    ["Pick up milk. Rogers, roger, over.", "Pick up milk"],
    ["Roger, roger, over.", ""],                                         // the phrase alone
  ]) assert.equal(SP.spFind(said)?.rest, rest, said);
});
test("🗣️ ordinary talk never sends early (phrase not at the end, or only part of it)", () => {
  for (const said of [
    "Roger roger over, and also pick up milk",
    "I was telling Roger about it",
    "roger over",
    "the roger is over",
    "",
    "Over and out",
  ]) assert.equal(SP.spFind(said), null, said);
});
