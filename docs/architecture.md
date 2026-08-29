# Podcast Cutter architecture

The bot accepts commands and button presses, finds episodes with Podcast
Index and produces clips from publisher audio. Speech search and subtitles
share a transcript index.

```mermaid
flowchart LR
    user["Telegram user"] <--> tg["Telegram Bot API"]

    subgraph app["Podcast Cutter"]
        bot["Python Telegram bot<br/>routers · screens · limits"]
        directory["Podcast Index client<br/>search · metadata · 5 min cache"]
        guard["Source guard<br/>scheme · DNS/IP · redirects · duration"]
        cutter["ffprobe + ffmpeg<br/>range cut · download fallback"]
        renderer["512×512 renderer<br/>skins · subtitles · attribution"]
        queue["Durable first-listen queue<br/>one episode at a time"]
        indexer["Indexer<br/>hash · Whisper · quarantine · windows"]
        search["Hybrid retrieval<br/>FTS5 RU lemmas + multilingual E5"]
        db[("SQLCipher SQLite<br/>users · recents · events<br/>jobs · transcripts · vectors")]
        assets[("Mounted assets<br/>models · four loop videos")]
        backup["Authenticated SQLCipher export<br/>restic + rclone"]
    end

    pi["Podcast Index API"]
    media["Podcast publisher / CDN"]
    archive["Encrypted backup repository"]

    tg <-->|"updates and replies"| bot
    bot --> directory --> pi

    bot -->|"timestamp cut"| guard
    bot -->|"search by speech / subtitles"| queue
    queue <--> db
    queue --> indexer --> guard
    indexer --> search
    search <--> db
    db -->|"three moments"| bot

    guard -->|"fetch audio"| media
    guard --> cutter
    cutter -->|"audio / voice"| bot
    cutter --> renderer -->|"circle / square video"| bot
    db -->|"stored subtitle timings"| renderer
    assets --> indexer
    assets --> renderer

    db --> backup --> archive
```

## Request handling

1. **Find an episode.** Telegram input goes through the screen/router layer to
   Podcast Index. Directory metadata is cached only when the response permits
   it.
2. **Cut a known moment.** The source is validated, probed and cut by HTTP
   range where possible. A verified local-download/re-encode path catches
   hostile sources and codecs.
3. **Find a moment by speech.** The durable queue fetches and hashes the real
   episode bytes, Whisper produces timed utterances, suspicious spans are
   quarantined, and lexical plus semantic retrieval returns three moments.
4. **Make it shareable.** The same audio can leave as audio, a voice message,
   a round video note or a square video. Video rendering adds the selected
   skin, optional subtitles, source context and `@podcast_cutter_bot`.
5. **Resume work.** SQLCipher stores the transcription queue and user data.
   The optional backup job exports a consistent database snapshot.

## Boundaries that are deliberate

- Audio is temporary; transcripts and their search index are durable. Loop
  videos and model weights are replaceable mounted assets, not database rows.
- A queue item is an episode, not a person: ten people waiting for the same
  episode share one transcription.
- Session screens are intentionally in memory. After a restart the expensive
  transcription resumes and the user receives a deep link back to the episode;
  a stale interaction screen is not reconstructed.
- The bot can record that a tagged visitor made a successful cut, but Telegram
  does not tell bots whether the resulting file was forwarded. “Shared” must
  therefore be learned from user feedback, not claimed as an analytics event.

## Self-hosting

See the [setup guide](../README.md#running) and the [backup guide](backup-policy.md).
