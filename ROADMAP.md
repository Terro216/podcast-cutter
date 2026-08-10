# Roadmap — semantic search, shareable clips, and surviving a crowd

`overview.md` records what exists. This file records **where the project is
going next** and why, including the measurements the decisions rest on.

The occasion is a company pet-project contest, which is a deadline rather than
a design input — but its scoring does say plainly which parts of the project
are underweight, so §1 keeps that framing. Everything after it is engineering
that stands on its own.

---

## 1. Why this phase exists

The contest scores 100 points across six axes. Judged honestly, the project
today lands around 69:

| Axis | Points | Now | Why |
| --- | --- | --- | --- |
| Working result | 20 | ~20 | Live bot, deployed, uptime |
| Engineering quality | 20 | ~17 | Strong; no CI, no public repo |
| Difficulty vs resources | 10 | ~8 | Real, but not *shown* |
| Clarity of demo | 10 | ~2 | No video, no diagram, no script |
| Idea and originality | 20 | ~10 | **The gap.** "A bot that cuts podcasts" is a utility |
| Use, emotion, value | 20 | ~12 | Useful, but nothing makes anyone say *oh* |

The engineering is already at finalist level. The idea is not. So this phase
buys originality and emotion, and only then hardens what a crowd would break.

The single change that moves originality, emotion and the AI framing at once:
**stop requiring the user to know the timestamp.**

---

## 2. The core idea: find the moment by meaning

Today the user must already know *when* the thing was said. That is the ceiling
of the current concept. The target interaction:

> «найди, где говорят про блокировки» → three candidate moments with surrounding
> context → tap → the clip editor opens on that timestamp, already positioned.

This turns a utility into the thing the contest actually asks for — *«путь от
"а что если?" к "смотри, оно работает"»* — and it puts the project under their
AI Skills specification, which demands a stated `[INPUT] [PROCESS] [EVALS]
[OUTPUT]` workflow. **`[EVALS]` is where nearly every AI submission is thin**,
and it happens to be this project's strength: the test culture is already here.

### 2.1 No shortcut via feed transcripts

Checked before designing anything: the Podcast Index `transcriptUrl` field was
empty on 100 of 100 recent episodes, and on every checked episode of a RU feed
(«Запуск завтра»). Published transcripts are not a thing we can rely on.
Chapters likewise (`chaptersUrl` empty on the same sample).

**We have to transcribe ourselves.** This is a fact worth stating in the
application: a measured reason for the architecture, not a guess.

### 2.2 Language coverage is fine

Podcast Index carries RU feeds — «Запуск завтра» (1 result, `language=ru`),
«Радио-Т» (12), and 60 hits for the bare word «подкаст», mostly `ru`. The demo
will survive a judge typing the name of a podcast they actually listen to.

---

## 3. Choosing a local speech model

Use the same sample and decoding options to compare recognition quality,
memory use and processing time. Measure how long a first listen takes and
whether time-based clip requests remain responsive during transcription.

## 4. Recognition backends

Keep recognition behind one interface so the same evaluation queries work
with a local model and an optional cloud provider. Compare placement accuracy,
latency, data handling and cost before enabling external recognition.

## 5. Evals

Built **before** tuning, or the tuning is blind.

**Baskets:** 25–30 queries per language, RU and EN, across 3–4 podcasts each,
deliberately spanning recording conditions — studio, remote/Skype, noisy field.

**Three query classes:**

1. **Literal quote** — «где говорят про фолдинг белков». Tests ASR.
2. **Meaning, no shared words** — «где спорят, заменит ли ИИ учёных». Tests
   embeddings.
3. **Negatives** — things not present in the episode. The bot must answer
   *not found* rather than return its best bad guess.

Class 3 is the standard hole in semantic search and the most likely question
from a judge. It is not optional.

**Metrics:**

- `hit@1` / `hit@3`, a hit being a returned start within **±15 s** of the
  reference timestamp;
- WER on five hand-corrected segments per language, purely to compare backends;
- an LLM judge for "does this moment actually answer the query", which no
  formula captures well.

Use a larger model to draft a reference transcript. Verify the regions
around each expected answer by ear.

**Wiring:** basket as YAML in the repo, executed by pytest. Evals then live in
CI and count as engineering quality, not as a slide.

---

## 6. Shareable clips: the video note

Emotion, cheaply, and every note posted in someone else's chat advertises the
bot.

**Telegram constraints that drive the design:** a video note is a square MPEG4
**of at most one minute**, and **cannot be sent by URL** — upload only. So
server-side rendering is mandatory, and clips longer than 60 s cannot be notes;
they need an ordinary square video or an offer to trim.

**Skins** are overlays on the visualiser: `drawbox` for the frame, a PNG skin,
`drawtext` in the right face. Four presets on a button — Winamp, WMP-ish,
oscilloscope, plain cover art. Subtitles come from the same transcript, which
ties the two headline features into one story and one very good demo shot.

Rendering is an encode, not a stream copy: it belongs in the queue (§7).

---

## 7. Queues and not falling over

Today: a global semaphore of 2 cuts, one job per user, and PTB's
`AIORateLimiter` — which bounds **outgoing** Telegram calls, not the incoming
flood. Handing out `src_`-tagged links across podcast chats will find every one
of these:

- **A separate pool for transcription.** Cutting takes seconds, transcription
  minutes. Sharing one semaphore lets a single transcription stall all cutting.
- **Deduplicate by episode.** Ten people from one chat asking for the same
  popular episode must produce one job and ten waiters.
- **Queue in SQLite, not memory.** Transcription is expensive; losing it on a
  restart is painful. The table and a schema we control already exist.
- **Visible position and ETA**, or people press the button again and multiply
  the load.
- **A cap on queue length**, refusing politely instead of growing memory
  quietly.
- **A per-user token bucket on input**: N searches/min, M cuts/hour, K
  transcriptions/day. Search hits Podcast Index, where the risk is not our load
  but our key getting banned.
- **A ceiling on source duration and size.** `MAX_CUT_SECONDS` bounds the
  *clip*, not the *source*: an 8-hour episode is still downloaded whole on the
  fallback path, and with ASR attached that is hours of work.
- **Limits must apply to inline mode**, which needs no `/start` and is
  therefore the way around everything above.
- **A kill switch** — one variable that disables transcription under load while
  cutting stays alive.

Cache size is a non-issue: ~50 KB of text and ~0.8 MB of embeddings per
episode. Add LRU eviction anyway.

---

## 8. Backups

Keep an encrypted copy of durable data, verify restores in isolation and
protect recovery credentials separately. Audio downloads and model weights
are replaceable.

## 9. Cheap points, deliberately not skipped

- **CI** (pytest + ruff) — absent today, and it is worth real points.
- **Public repository.** The contest offers open-source and Habr support, which
  only applies to something public.
- **Real users before submission.** `?start=src_<tag>` and per-source stats
  already exist; seed tags across podcast chats a few weeks ahead so "value" is
  a number rather than a claim.
- **Search caching.** Identical searches each hit the API today; on stage that
  is latency in front of an audience.
- **Cancel should kill the ffmpeg job**, not just leave the screen. Small, and
  exactly the kind of thing a judge pokes.

Explicitly dropped: **the Mini App.** A waveform in a web view costs a frontend
and HTTPS hosting and scores less than transcript search.

---

## 10. The demo

Show how to find a phrase, check the selected moment, adjust the cut and
choose a delivery format. Include a search with no matching moment.

## 11. Order of work

0. ~~Scheme validation, `-protocol_whitelist`, redirect checking and a source
   duration ceiling.~~ **Done** — see §14.
1. Transcription on `base`, cache in SQLite, FTS5 — minimal working search.
   **In progress** — §15.
2. RU/EN baskets and the pytest runner. **Before** tuning.
3. Embeddings on top, negatives, LLM judge.
4. SpeechKit as the second backend, and the comparison table.
5. Queues, limits, source ceiling, backups.
6. Video notes with presets and subtitles.
7. CI, public repo, `src_` links seeded.

The video note is tempting to pull forward — it is fast and it is the wow. But
doing it before the baskets risks showing up with a meme instead of an AI
project. The measurements say the foundation is a couple of evenings, so the
order holds.

---

## 12. Answered by research (8 Aug 2026)

A research pass was run against current sources. Verdicts:

| Question | Verdict |
| --- | --- |
| Embedding model | `multilingual-e5-small`, CTranslate2 int8. `base` buys ~1.9 MRR points for 2.4× the parameters |
| FTS5 and Russian | No stemmer built in; `porter` is English, `trigram` is substring search. Lemmatise at index time with `pymorphy3` (alive, MIT — but its dictionaries date to 2022) |
| `sqlite-vec` | Still pre-v1, ANN alpha. Exact NumPy over a few hundred vectors is right |
| SpeechKit | No recurring free tier. Direct `content` upload works; word timings exist; "10 s per minute" is guidance, not an SLA |
| Whisper hallucination | Real and unsolved. VAD reduces, does not remove. Quarantine on metadata, do not trust thresholds to reject |
| Copyright | No safe number of seconds. A public RSS link grants nothing. See §13.4 |

## 13. What the research changed

Not everything in the report survived checking, so this section separates what
was adopted from what was rejected and why.

### 13.1 Measuring recognition performance

Benchmark recognition after model warm-up. Vary one setting at a time,
keeping the input, decoding settings and other workloads comparable.

### 13.2 Adopted, in priority order

1. **Enclosure URLs are third-party input and were only half-checked.** Two
   claims made while triaging this turned out to be overstated, and the
   accurate version is narrower:
   - `Episode.from_api` (`api.py:77`) *did* already require `http://` or
     `https://`, so `file:///…` could never arrive as an episode.
   - ffmpeg 8.1.2 already refuses a playlist naming `file:///etc/passwd`
     (`not in allowed_segment_extensions`), covered by integration tests.

   What was genuinely missing: nothing checked *where* a hostname pointed, and
   nothing checked the redirect chain, so a feed naming a host that resolves to
   `169.254.169.254` — or an ordinary CDN host that redirects there — had this
   server fetch from its own network. Fixed in §14.
2. **Bind the index to the audio, not to the episode.** Dynamic ad insertion
   means the same GUID can serve different bytes next month, and old timestamps
   then cut an ad. Store `source_sha256`, the post-redirect URL, ETag,
   Last-Modified, duration, and the ASR/chunker versions. Hash mismatch
   invalidates the transcript. Cheap now, expensive later.
3. **Sequential `transcribe`, never the batched pipeline.** In faster-whisper
   1.2.1 `compression_ratio_threshold`, `log_prob_threshold`,
   `no_speech_threshold`, `condition_on_previous_text` and
   `hallucination_silence_threshold` are unused or overridden under batching —
   exactly the parameters we would be relying on.
4. **Cluster overlapping windows before taking the top three**, or 30 s windows
   at 15 s stride return one moment three times and the feature looks broken.
5. **Hybrid lexical + dense from the first version.** Names, library
   identifiers, law numbers and exact quotes are the main query type here, and
   dense retrieval is weakest exactly there. FTS5 is already in SQLite and RRF
   needs no score calibration.
6. **Quarantine, don't reject.** Keep `avg_logprob`, `no_speech_prob`,
   `compression_ratio` and repetition signals per segment; one signal demotes,
   two independent signals drop from the index. The thresholds are fallback
   triggers, not guarantees.
7. Windows of ~30 s at 15 s stride, snapped to speech boundaries, with word
   timings kept so the clip is built from the matched words plus ~2 s of
   context rather than from the whole index window.

### 13.3 Rejected or unverified

- **`VibeVoice-ASR-BitNet`** — cited to `microsoft/VibeVoice`, which is a
  speech *synthesis* project. Looks like a conflation. Dropped.
- **`Harrier OSS v1`** — could not confirm the model exists. Irrelevant to us
  either way.
- The paragraph on EmbeddingGemma / Nomic v2 / GTE / BitEmbed cites a
  Qwen3-Embedding page that does not support it. Treat that whole comparison as
  unsourced.
- **OpenVINO 2026.0 requiring AVX2** — plausible, but the citation points at
  2025 release notes. Moot: we are not using OpenVINO.
- **GigaAM Multilingual** — plausible and genuinely interesting for Russian,
  but unverified, and a second runtime for one language means two
  normalisations, two timestamp behaviours and two sets of thresholds. Not now.
- **"ffmpeg with no network access"** — incompatible with this project. Cutting
  by HTTP range request straight from the CDN is the core trick and the best
  thirty seconds of the demo. The answer is a validated URL and a protocol
  whitelist, not an offline ffmpeg. The report did not notice the conflict.

### 13.4 Copyright: the risk is real, the prescription is not

The legal reading is sound — Article 1274 citation requires a justified
purpose, a justified extent, and named author and source; a public RSS URL
grants no licence; there is no safe number of seconds.

The recommendation — index nothing without publisher opt-in — is
disproportionate for a non-commercial personal project, and taken literally it
means an empty catalogue and nothing to demo. The proportionate stack is the
one the same report lists as risk-reducing, minus the opt-in gate:

- **Short clips by default.** `MAX_CUT_SECONDS` is currently **900** — a
  fifteen-minute extract is not a citation by any reading. This is the most
  exposed thing in the project and it predates this phase. Default to 30–60 s,
  with the ceiling reserved for the user's own explicit range.
- Attribution in the same message: show, episode, publisher, timestamps, and a
  link to the full episode.
- No permanent audio storage — already true.
- No walking an episode end to end in consecutive clips, and no way to pull the
  source audio through the bot.
- A complaint command and an immediate feed/episode denylist, with no
  requirement to prove infringement first.

Publisher opt-in remains the right answer *if* this ever stops being a pet
project.

### 13.5 Scaled down deliberately

The report specifies a 200-query basket with two annotators and an
eleven-field version matrix. For a deadline-bound pet project: **60–80 queries**
(30 RU and 30 EN positive, 10 + 10 null) is enough for the metric not to be
noise, one annotator with `large-v3` assistance is enough, and five version
fields — ASR model, chunker, embedding model, normaliser, `source_sha256` —
carry the reindex decisions that matter.

Worth keeping in full: running the baskets **twice**, once on a hand-corrected
transcript and once on ASR output. The gap between them is the price of `base`,
and without it you cannot tell whether to change the model or the retriever.

---

## 14. Done: bounding what an episode URL may reach

Step 0 of §11, shipped. **558 tests pass** (up from 448); ruff clean.

**New module `urls.py`.** `ensure_safe_source` refuses anything but `http`/
`https`, and refuses a hostname resolving into private, loopback, link-local
(cloud metadata), reserved or multicast space — checking *every* address a name
returns, since answering with one public and one private address is a real
technique. `redirect_guard` is an httpx response hook applying the same test to
each hop; it was verified that httpx fires response hooks on intermediate
redirects, so raising there stops the chain before the next request is made.

An unresolvable name is **allowed through** deliberately. The fetch that
follows fails a moment later with a message that names the real problem, while
refusing here would turn a DNS hiccup into a permanent, undiagnosable "unsafe"
verdict for a legitimate episode.

**`-protocol_whitelist` on every ffmpeg and ffprobe input:** remote inputs get
`http,https,tcp,tls,crypto` (no `file`), local ones get `file`. The whitelist placed before `-i` constrains the input without
preventing the output being written through the file protocol, and it does
block a nested `file:` open (`Protocol 'file' not on whitelist`).

**`MAX_SOURCE_SECONDS`** (default 6 h) refuses an over-long episode after the
probe, on both the remote and the local path — the remote probe returns nothing
for some hosts, so the local check is a first look, not a repeat. Startup
refuses a ceiling below `MAX_CUT_SECONDS`, which would make every servable
episode unopenable.

**`UnsafeSourceError`**, code `unsafe_source`, keeps the journal's failure
taxonomy meaningful: a refusal is not a failed cut, it is a cut never
attempted, and `/stats` will show whether this ever fires in the wild.

**`allow_private_sources`** exists because the integration tests serve real
audio over a real HTTP server on `127.0.0.1`, which is what makes them worth
having. Off in production, asserted by a test.

One behaviour changed for the better: `file:///etc/passwd` used to be caught
inside the downloader, *after* a probe and a streaming cut had been attempted
against it. It is now refused before anything opens it.

### Not done here

`MAX_CUT_SECONDS` is still 900. Shortening the default clip is §13.4's call and
a product decision, not a security fix, so it is deliberately left for the step
that also adds attribution to the message.

---

## 15. In progress: transcription and lexical search

Step 1 of §11. The engine exists and is tested; it is not yet reachable from a
chat, which is the next piece.

**`transcripts.py`** holds everything that happens to recognised speech before
it becomes an answer, deliberately apart from any recogniser so it runs in
milliseconds without a model:

- *Quarantine.* Whisper invents text on silence and music, and an invention is
  indistinguishable from speech to an index — it becomes a confident wrong
  answer. Signals are collected (repetition, a decoding loop, low confidence
  agreeing with high no-speech probability, more words than the span can hold);
  one demotes, two independent ones exclude. Nothing is deleted: every metric
  stays on the row, because a quarantine decision has to be reviewable.
- *Windowing.* 30 s windows at a 15 s stride, so a phrase spanning two
  utterances lands whole inside some window.
- *Clustering.* At 50% overlap, neighbours say nearly the same thing, so hits
  are collapsed before the answer is cut to three — otherwise the top three are
  one moment shown three times while the retriever is working perfectly.
- *Placement.* `locate_phrase` finds the matched word's own timestamp and pads
  back 2 s, because word timings are not editing-grade.

**Schema v2** adds `transcripts`, `utterances`, `windows` and an
external-content FTS5 index with the triggers that keep it in step. A
transcript's identity is `(source_sha256, backend, model, chunker_version)` —
the bytes, not the episode id, for the dynamic-ad reason in §13.2. Everything
is written in one transaction: a transcript row without windows is an episode
that looks searchable and answers nothing, which is exactly what a crash
between two commits would leave.

**`asr.py`** is a one-method interface with faster-whisper behind it, so the
SpeechKit backend and the evaluation baskets both plug in without the pipeline
knowing. Sequential decoding and `temperature=0.0`, for the reasons in §13.2.

**`indexer.py`** is the pipeline: guarded fetch → hash → decode to 16 kHz mono
→ recognise → judge → window → store, then search. Concurrent askers for one
episode share a single job, so a crowd from one chat is one transcription and
many waiters. `ASR_ENABLED` is the kill switch.

**Tests: 635 passing**, of which about 90 are new. The recogniser is faked
throughout — what a fake cannot answer is whether a person's phrasing finds the
moment somebody actually said, and that question belongs to the baskets.
`scripts/check_transcribe.py` runs the real thing against a real episode.

### Wired into the bot

Two screens: one asking what to look for, one showing what was found. The
clip editor grew a `🔎 Find a moment by what was said` button, hidden entirely
when `ASR_ENABLED` is off, and a found moment opens that same editor at its
timestamp — so everything already built for adjusting and cutting applies
without a second path through the code.

Decisions that were not obvious:

- **The waiting screen tells the truth about which case it is in.** A first
  search costs minutes and every later one is instant, so the screen checks
  before promising, and the progress message names the stage rather than
  repeating "still working". A user not told that the first search is slow
  assumes the bot has hung, and taps again.
- **A moment button carries its timestamp, not a list index.** Buttons outlive
  sessions; an index into a list that no longer exists is a wrong answer, where
  a timestamp is still correct on a message scrolled past days ago.
- **An empty answer is a screen, not an error.** It says the words may not have
  been spoken *or* may have been misheard, and it still offers a way on. It is
  also journalled as `empty` rather than `ok`, or the panel could not tell a
  working search from a useless one.
- **No recogniser is not a stopped bot.** If the library is missing or fails to
  load, the indexer is simply absent and everything that worked before still
  works.

Set `HF_HOME` to a persistent directory to reuse model downloads.

### Still to do in this step

- English morphology. `unicode61` finds `protein` but does not connect it to
  `proteins`, and pymorphy3 is a Russian dictionary. FTS5 has `porter`, but a
  tokenizer is per table, so this is another column or another table. Left
  until the baskets say how much it actually costs.
- Deploy, which means a much larger image: faster-whisper pulls ctranslate2,
  onnxruntime, av, tokenizers and numpy.
