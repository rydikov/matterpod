"""Local corpus evaluation. Reports contain no transcripts unless requested."""

import argparse
import json
import platform
import resource
import sys
import time
import unicodedata
from pathlib import Path

import numpy as np

from .audio import decode_wav
from .backends import GigaAMRecognizer
from .config import load_config
from .models import assets_for, verify_models


def normalize(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    text = "".join(" " if unicodedata.category(c).startswith("P") else c for c in text)
    return " ".join(text.split())


def edit_distance(reference, hypothesis):
    previous = list(range(len(hypothesis) + 1))
    for i, expected in enumerate(reference, 1):
        row = [i]
        for j, actual in enumerate(hypothesis, 1):
            row.append(min(row[-1] + 1, previous[j] + 1, previous[j - 1] + (expected != actual)))
        previous = row
    return previous[-1]


def score(reference, hypothesis):
    reference, hypothesis = normalize(reference), normalize(hypothesis)
    return {
        "word_errors": edit_distance(reference.split(), hypothesis.split()),
        "reference_words": len(reference.split()),
        "character_errors": edit_distance(reference, hypothesis),
        "reference_characters": len(reference),
    }


def summarize(rows):
    durations = [row["inference_duration_ms"] for row in rows]
    audio_ms = sum(row["audio_duration_ms"] for row in rows)
    return {
        "samples": len(rows),
        "wer": sum(r["word_errors"] for r in rows) / max(1, sum(r["reference_words"] for r in rows)),
        "cer": sum(r["character_errors"] for r in rows) / max(1, sum(r["reference_characters"] for r in rows)),
        "rtf": sum(durations) / audio_ms if audio_ms else 0,
        "mean_inference_ms": float(np.mean(durations)) if durations else 0,
        "p95_inference_ms": float(np.percentile(durations, 95)) if durations else 0,
    }


def evaluate(manifest_path, config, recognizer, include_transcripts=False):
    entries = [json.loads(line) for line in manifest_path.read_text().splitlines() if line.strip()]
    if not entries:
        raise ValueError("Benchmark manifest is empty")
    rows = []
    warmup_ms = 0
    for index, entry in enumerate(entries):
        path = manifest_path.parent / entry["audio"]
        audio = decode_wav(path, config.api.transcribe_max_seconds)
        if index == 0:
            start = time.perf_counter()
            recognizer.recognize(audio)
            warmup_ms = (time.perf_counter() - start) * 1000
        result = recognizer.recognize(audio)
        row = {"index": index, **score(entry["reference"], result.text),
               "audio_duration_ms": result.audio_duration_ms,
               "inference_duration_ms": result.inference_duration_ms, "rtf": result.rtf}
        if include_transcripts:
            row.update(reference=entry["reference"], hypothesis=result.text)
        rows.append(row)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "model": config.asr.model, "backend": "onnx", "device": "cpu",
        "platform": platform.platform(), "architecture": platform.machine(),
        "threads": config.asr.threads,
        "quantization": config.asr.quantization,
        "normalization": "NFKC, casefold, ё→е, punctuation→space, collapse whitespace; CER includes spaces",
        "warmup_ms": warmup_ms, "peak_ram_bytes": peak if sys.platform == "darwin" else peak * 1024,
        **summarize(rows), "results": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--config")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--include-transcripts", action="store_true")
    args = parser.parse_args()
    config = load_config(args.config)
    verify_models(config.models_dir, assets_for(gigaedge=False))
    report = evaluate(args.manifest, config, GigaAMRecognizer(config), args.include_transcripts)
    data = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(data)
    else:
        print(data, end="")


if __name__ == "__main__":
    main()
