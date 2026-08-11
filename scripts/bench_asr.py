"""Benchmark local recognition on a fixed audio sample.

    python scripts/bench_asr.py --sample speech.wav --models base,large-v3 --threads 8
    python scripts/bench_asr.py --sample speech.wav --models base --threads 1,2,4,8

Use the same decoding settings and a warm-up run for comparable results.
"""

from __future__ import annotations

import argparse
import time
import wave
from pathlib import Path


def _audio_seconds(path: Path) -> float:
    """Length of the sample, from the WAV header.

    The sample is PCM by construction — this script's whole input contract is
    what the recogniser wants — so the header is authoritative and this needs
    neither ffprobe nor a subprocess.
    """
    with wave.open(str(path), "rb") as handle:
        return handle.getnframes() / float(handle.getframerate())


def _run_once(model_name: str, sample: Path, threads: int, compute: str) -> dict:
    from faster_whisper import WhisperModel

    loading = time.monotonic()
    model = WhisperModel(
        model_name,
        device="cpu",
        compute_type=compute,
        cpu_threads=threads,
    )
    load_s = time.monotonic() - loading

    started = time.monotonic()
    segments, info = model.transcribe(
        str(sample),
        beam_size=1,
        vad_filter=True,
        word_timestamps=True,
        condition_on_previous_text=False,
        temperature=0.0,
    )
    # `segments` is a generator and nothing is decoded until it is consumed;
    # timing the call alone would time building an iterator.
    text = " ".join(segment.text.strip() for segment in segments)
    decode_s = time.monotonic() - started

    return {
        "load_s": load_s,
        "decode_s": decode_s,
        "language": getattr(info, "language", None),
        "text": text,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", required=True, type=Path)
    parser.add_argument("--models", default="base")
    parser.add_argument("--threads", default="8")
    parser.add_argument("--compute", default="int8")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument(
        "--transcript-dir",
        type=Path,
        help="Write each run's text here, so quality is compared by eye too.",
    )
    args = parser.parse_args()

    seconds = _audio_seconds(args.sample)

    try:
        import ctranslate2

        print(
            f"ctranslate2 {ctranslate2.__version__}, cpu compute types: "
            f"{sorted(ctranslate2.get_supported_compute_types('cpu'))}"
        )
    except Exception as exc:  # pragma: no cover - diagnostics only
        print(f"ctranslate2 not introspectable: {exc}")

    print(f"sample {args.sample} — {seconds:.1f}s of audio\n")
    print(f"{'model':<12} {'thr':>4} {'load':>7} {'decode':>9} {'RTF':>7}  lang")

    for model_name in args.models.split(","):
        for threads in (int(value) for value in args.threads.split(",")):
            for attempt in range(args.repeat):
                result = _run_once(
                    model_name.strip(), args.sample, threads, args.compute
                )
                rtf = result["decode_s"] / seconds
                print(
                    f"{model_name:<12} {threads:>4} "
                    f"{result['load_s']:>6.1f}s {result['decode_s']:>8.1f}s "
                    f"{rtf:>7.3f}  {result['language']}",
                    flush=True,
                )
                if args.transcript_dir and attempt == 0:
                    args.transcript_dir.mkdir(parents=True, exist_ok=True)
                    target = args.transcript_dir / f"{model_name}-{threads}.txt"
                    target.write_text(result["text"], encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
