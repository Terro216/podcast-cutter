"""Generate local transcript fixtures for retrieval tests.

    basket=evals/baskets/ru.yaml
    python scripts/make_fixtures.py "$basket" --variant asr --model base
    python scripts/make_fixtures.py "$basket" --variant reference --model large-v3

Choose the reference model with --model and use identical audio for each variant.
Keep transcripts out of source control.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from podcast_cutter.asr import LocalWhisper  # noqa: E402
from podcast_cutter.config import Settings  # noqa: E402
from podcast_cutter.evals import (  # noqa: E402
    EpisodeRef,
    dump_utterances,
    load_basket,
    load_meta,
)
from podcast_cutter.indexer import (  # noqa: E402
    _decode_for_asr,
    _download_with_fallback,
    _resolve_url,
)
from podcast_cutter.proxy import MediaProxy  # noqa: E402
from podcast_cutter.text import format_duration  # noqa: E402
from podcast_cutter.urls import ensure_safe_source  # noqa: E402


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _audio_of_other_variants(
    fixtures: Path, episode: EpisodeRef, variant: str
) -> tuple[str, str] | None:
    """``(variant, audio_sha256)`` of some already-written sibling fixture."""
    for other, name in episode.transcripts.items():
        if other == variant or not name:
            continue
        path = fixtures / name
        if path.exists():
            digest = load_meta(path).get("audio_sha256")
            if digest:
                return other, digest
    return None


async def _audio_for(
    episode: EpisodeRef, settings: Settings, proxy: MediaProxy, work: Path
) -> Path:
    """The episode as 16 kHz mono PCM, fetched once and kept.

    Kept rather than cleaned up on purpose: the two variants of one episode
    must be transcribed from *the same bytes*, or the comparison quietly
    includes whatever advertisement the feed inserted between the two runs —
    which is the failure `TranscriptKey` exists to make impossible in
    production and would be just as wrong here.
    """
    decoded = work / f"{episode.slug}.wav"
    if decoded.exists():
        return decoded

    source = work / f"{episode.slug}.bin"
    await ensure_safe_source(episode.audio_url)
    resolved, route = await _resolve_url(
        episode.audio_url, settings.probe_timeout, proxy
    )
    await ensure_safe_source(resolved)
    print(f"   fetching via {route}", flush=True)
    await _download_with_fallback(resolved, source, settings, proxy, route)
    await _decode_for_asr(source, decoded, settings.ffmpeg_timeout)
    source.unlink(missing_ok=True)
    return decoded


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baskets", nargs="+", type=Path)
    parser.add_argument("--variant", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument(
        "--compute",
        default="int8",
        help="CTranslate2 compute type. Defaults to int8.",
    )
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "evals" / "fixtures",
    )
    parser.add_argument("--work", type=Path, default=Path("/tmp/basket-fixtures"))
    args = parser.parse_args(argv)

    args.work.mkdir(parents=True, exist_ok=True)
    # No MEDIA_PROXY: this runs in a bench container outside the compose
    # network, where the proxy's hostname does not resolve. Every episode in
    # the baskets was checked to answer directly before it was chosen, so the
    # detour has nothing to add and a dead one would only add latency.
    settings = Settings(bot_token="x", api_key="x", api_secret="x", data_dir=args.work)
    proxy = MediaProxy(settings)
    recognizer = LocalWhisper(
        model=args.model,
        download_root=settings.asr_model_dir,
        compute_type=args.compute,
        cpu_threads=args.threads,
    )

    todo: list[tuple[EpisodeRef, Path]] = []
    for path in args.baskets:
        basket = load_basket(path)
        for episode in basket.episodes.values():
            name = episode.transcripts.get(args.variant)
            if name is None:
                print(f"!! {episode.slug}: no {args.variant!r} fixture named")
                continue
            todo.append((episode, args.fixtures / name))

    # Report the workload before starting a long run.
    hours = sum(episode.duration_s or 0 for episode, _ in todo) / 3600
    print(
        f"{len(todo)} episodes, {hours:.1f} h of audio, "
        f"variant={args.variant} model={args.model}\n"
    )

    for index, (episode, target) in enumerate(todo, start=1):
        head = f"[{index}/{len(todo)}] {episode.slug}"
        if target.exists():
            print(f"{head}: already done, skipping")
            continue

        print(f"{head}: {episode.title[:60]}")
        decoded = await _audio_for(episode, settings, proxy, args.work)
        digest = await asyncio.to_thread(_sha256, decoded)

        # The two variants have to be transcribed from the same bytes or the
        # gap between them is partly a gap between two different recordings.
        # Feeds insert advertisements dynamically — the reason production keys
        # a transcript on `source_sha256` at all — and a reference pass run on
        # another machine, days later, is exactly when that bites. Re-fetching
        # these eight was byte-identical when checked, which is a fact about
        # one afternoon and not a property of podcast hosting.
        sibling = _audio_of_other_variants(args.fixtures, episode, args.variant)
        if sibling is not None and sibling[1] != digest:
            other, expected = sibling
            raise SystemExit(
                f"\n{episode.slug}: the audio no longer matches the {other!r} "
                f"fixture.\n  {other}: {expected[:16]}…\n  now:"
                f"       {digest[:16]}…\n"
                f"The feed is serving different bytes, so timestamps taken "
                f"against one would not fit the other. Delete the {other!r} "
                f"fixture and rebuild both variants from this audio."
            )

        started = time.monotonic()
        utterances, language = await recognizer.transcribe(decoded)
        elapsed = time.monotonic() - started
        spoken = max((u.end for u in utterances), default=0.0)

        dump_utterances(
            utterances,
            target,
            {
                "episode_id": episode.slug,
                "audio_url": episode.audio_url,
                # Of the decoded PCM, not of the download: that is what the
                # recogniser actually read, and it is comparable across hosts
                # where a container's ffmpeg build is the same.
                "audio_sha256": digest,
                "backend": recognizer.backend,
                "model": args.model,
                "language": language,
                "seconds": round(spoken, 1),
                "recognised_in_s": round(elapsed, 1),
            },
        )
        rtf = elapsed / spoken if spoken else 0.0
        print(
            f"   {format_duration(int(spoken))} in {elapsed / 60:.1f} min "
            f"(RTF {rtf:.2f}), {len(utterances)} utterances, lang={language}",
            flush=True,
        )

    print(f"\nFixtures in {args.fixtures}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
