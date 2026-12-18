#!/usr/bin/env python3
"""
Cinematix Pipeline v4.0
=======================
Automated documentary rough-cut generator.

  (.mp3/.m4a/.wav/.flac + optional script.txt)  OR  (script.txt only)
       -> Whisper (word-level timestamps) or Script Reading-Pace Estimator
       -> Director LLM (Ollama: context-aware queries + optional split points)
       -> Pexels / Pixabay / Coverr (candidate stock clips)
       -> LLaVA Vision (Ollama: visual relevance scoring)
       -> FFmpeg (trim/loop, scale, assemble, optional audio mux)
       -> rough_cut.mp4 + timeline.edl + segments.json

Usage:
    python pipeline_v4.0.py voiceover.mp3 --script script.txt
    python pipeline_v4.0.py --script script.txt
    python pipeline_v4.0.py script.txt --wpm 150
    python pipeline_v4.0.py voiceover.mp3 --script script.txt --model small
    python pipeline_v4.0.py voiceover.mp3 --no-vision
    python pipeline_v4.0.py voiceover.mp3 --yake-fallback
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import requests

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional if user exports env vars directly
    load_dotenv = None

# Ensure Unicode symbols print cleanly on Windows consoles (cp1252)
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

PROJECT_ROOT = Path(__file__).parent.resolve()
ENV_FILE = PROJECT_ROOT / ".env"

if load_dotenv is not None and ENV_FILE.exists():
    load_dotenv(ENV_FILE, override=False)


# ══════════════════════════════════════════════════════════════
#  EXCEPTIONS
# ══════════════════════════════════════════════════════════════

class PipelineError(RuntimeError):
    """Base error raised for actionable Cinematix pipeline failures."""


class PipelineCancelledError(PipelineError):
    """Raised when the user cancels a running pipeline."""


class ConfigurationError(PipelineError):
    """Raised when required configuration, paths, or API keys are missing/invalid."""


class DependencyError(PipelineError):
    """Raised when required external binaries or Python packages are missing."""


class DirectorError(PipelineError):
    """Raised when the Director LLM is unavailable or returns invalid output."""


class VisionScoringError(PipelineError):
    """Raised when LLaVA visual scoring fails or cannot be reached."""


class StockSearchError(PipelineError):
    """Raised when stock footage search encounters auth, rate-limit, or network errors."""


class MediaProcessingError(PipelineError):
    """Raised when FFmpeg/FFprobe fails during probing, trimming, or assembly."""


# ══════════════════════════════════════════════════════════════
#  CONFIGURATION
# ══════════════════════════════════════════════════════════════

def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


PEXELS_API_KEY: str = _env("PEXELS_API_KEY")
PIXABAY_API_KEY: str = _env("PIXABAY_API_KEY")

OUTPUT_WIDTH: int = int(_env("OUTPUT_WIDTH", "1920") or 1920)
OUTPUT_HEIGHT: int = int(_env("OUTPUT_HEIGHT", "1080") or 1080)
OUTPUT_FPS: int = int(_env("OUTPUT_FPS", "24") or 24)

DEFAULT_OUTPUT_DIR = Path("./output")

SEGMENT_MIN_SEC: float = 3.5
SPLIT_THRESHOLD: float = 6.0
DEFAULT_TEXT_WPM: float = 150.0
MAX_SCRIPT_WORDS_PER_CHUNK: int = 24

OLLAMA_HOST: str = _env("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
DIRECTOR_MODEL: str = _env("DIRECTOR_MODEL", "qwen2.5:14b")
VISION_MODEL: str = _env("VISION_MODEL", "llava")
DIRECTOR_BATCH_SIZE: int = 20

CANDIDATES_PER_SOURCE: int = 3
PEXELS_DELAY_SEC: float = 0.4
PIXABAY_DELAY_SEC: float = 0.3
COVERR_DELAY_SEC: float = 0.3

FRAMES_PER_CLIP: int = 3
VISION_TIMEOUT: int = 60
MIN_SCORE_TO_USE: int = 4


def reload_config() -> None:
    """Reload configuration values from .env and process environment."""
    global PEXELS_API_KEY, PIXABAY_API_KEY, OUTPUT_WIDTH, OUTPUT_HEIGHT, OUTPUT_FPS
    global OLLAMA_HOST, DIRECTOR_MODEL, VISION_MODEL

    if load_dotenv is not None and ENV_FILE.exists():
        load_dotenv(ENV_FILE, override=True)

    PEXELS_API_KEY = _env("PEXELS_API_KEY")
    PIXABAY_API_KEY = _env("PIXABAY_API_KEY")
    OUTPUT_WIDTH = int(_env("OUTPUT_WIDTH", "1920") or 1920)
    OUTPUT_HEIGHT = int(_env("OUTPUT_HEIGHT", "1080") or 1080)
    OUTPUT_FPS = int(_env("OUTPUT_FPS", "24") or 24)
    OLLAMA_HOST = _env("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    DIRECTOR_MODEL = _env("DIRECTOR_MODEL", "qwen2.5:14b")
    VISION_MODEL = _env("VISION_MODEL", "llava")


def _is_placeholder_key(key: str, placeholder: str) -> bool:
    return not key or key == placeholder


# ══════════════════════════════════════════════════════════════
#  UTILITIES & HEALTH CHECKS
# ══════════════════════════════════════════════════════════════

def url_hash(url: str) -> str:
    return hashlib.md5(url.encode("utf-8")).hexdigest()[:10]


def _check_cancelled(cancel_event: Optional[threading.Event]) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise PipelineCancelledError("Pipeline cancelled by user.")


def _run_subprocess(
    cmd: list[str],
    cancel_event: Optional[threading.Event] = None,
    timeout: Optional[float] = None,
) -> subprocess.CompletedProcess:
    """Run a subprocess with cooperative cancellation support without pipe deadlocks."""
    _check_cancelled(cancel_event)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    start = time.monotonic()
    while True:
        try:
            out, err = proc.communicate(timeout=0.1)
            return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            pass

        if cancel_event is not None and cancel_event.is_set():
            proc.terminate()
            try:
                proc.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
            raise PipelineCancelledError("Pipeline cancelled by user.")
        if timeout is not None and (time.monotonic() - start) > timeout:
            proc.kill()
            proc.communicate()
            raise MediaProcessingError(f"Command timed out after {timeout}s: {' '.join(cmd[:4])}")


def _query_ollama_tags(timeout: float = 3.0) -> tuple[bool, list[str], Optional[str]]:
    """Return (reachable, model_names, error_message)."""
    try:
        r = requests.get(f"{OLLAMA_HOST}/api/tags", timeout=timeout)
        if r.status_code != 200:
            return False, [], f"Ollama returned HTTP {r.status_code} from {OLLAMA_HOST}/api/tags"
        models = [m.get("name", "") for m in r.json().get("models", []) if m.get("name")]
        return True, models, None
    except requests.RequestException as exc:
        return False, [], f"Cannot reach Ollama at {OLLAMA_HOST}: {exc}"


def _model_in_tags(model_prefix: str, models: list[str]) -> bool:
    base = model_prefix.split(":")[0]
    return any(m == model_prefix or m.startswith(f"{base}:") or base == m for m in models)


def check_environment() -> dict:
    """Inspect local dependencies and configured API keys without exposing secrets."""
    reload_config()
    reachable, models, ollama_err = _query_ollama_tags()
    return {
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "ffprobe": shutil.which("ffprobe") is not None,
        "has_pexels_key": not _is_placeholder_key(PEXELS_API_KEY, "YOUR_PEXELS_API_KEY_HERE"),
        "has_pixabay_key": not _is_placeholder_key(PIXABAY_API_KEY, "YOUR_PIXABAY_API_KEY_HERE"),
        "ollama_host": OLLAMA_HOST,
        "ollama_reachable": reachable,
        "ollama_error": ollama_err,
        "ollama_models": models,
        "director_model": DIRECTOR_MODEL,
        "director_ready": reachable and _model_in_tags(DIRECTOR_MODEL, models),
        "vision_model": VISION_MODEL,
        "vision_ready": reachable and _model_in_tags(VISION_MODEL, models),
    }


def _require_ollama_model(model_name: str, purpose: str, flag_hint: str) -> None:
    reachable, models, err = _query_ollama_tags(timeout=5.0)
    if not reachable:
        msg = f"{purpose} requires Ollama ({err}). Start Ollama or {flag_hint}."
        if purpose == "Director":
            raise DirectorError(msg)
        raise VisionScoringError(msg)
    if not _model_in_tags(model_name, models):
        msg = (
            f"{purpose} model '{model_name}' is not installed in Ollama. "
            f"Run: ollama pull {model_name} (or {flag_hint})."
        )
        if purpose == "Director":
            raise DirectorError(msg)
        raise VisionScoringError(msg)


# ══════════════════════════════════════════════════════════════
#  STEP 1 — TRANSCRIPTION  (Whisper)
# ══════════════════════════════════════════════════════════════

def transcribe_audio(
    audio_path: str,
    model_size: str = "base",
    use_gpu: bool = True,
    language: Optional[str] = "en",
    log: Callable[[str, str], None] = lambda m, lvl="info": print(m),
) -> list[dict]:
    """
    Transcribe voiceover using Whisper with word-level timestamps.
    Fails explicitly on missing packages or CUDA/device errors instead of silently switching.
    """
    try:
        import torch
        import whisper
    except ImportError as exc:
        raise DependencyError(
            f"Whisper/PyTorch is not installed ({exc}). Run: pip install -r requirements.txt"
        ) from exc

    if use_gpu and not torch.cuda.is_available():
        raise ConfigurationError(
            "GPU transcription requested, but CUDA is not available in PyTorch. "
            "Pass --no-gpu (or uncheck GPU) to run on CPU, or install CUDA-enabled PyTorch."
        )

    device = "cuda" if use_gpu else "cpu"
    log(f"  Loading Whisper '{model_size}' on {device}...", "info")
    try:
        model = whisper.load_model(model_size, device=device)
    except Exception as exc:
        hint = " Try --no-gpu or a smaller model (--model tiny)." if use_gpu else ""
        raise DependencyError(
            f"Failed to load Whisper model '{model_size}' on {device}: {exc}.{hint}"
        ) from exc

    norm_lang = None if not language or language.lower() == "auto" else language
    try:
        transcribe_kwargs = {"word_timestamps": True, "verbose": False}
        if norm_lang:
            transcribe_kwargs["language"] = norm_lang
        result = model.transcribe(audio_path, **transcribe_kwargs)
    except Exception as exc:
        raise MediaProcessingError(f"Whisper transcription failed for '{audio_path}': {exc}") from exc

    segments = []
    for seg in result.get("segments", []):
        words = [
            {
                "word": w["word"].strip(),
                "start": round(float(w["start"]), 3),
                "end": round(float(w["end"]), 3),
            }
            for w in seg.get("words", [])
        ]
        start = round(float(seg["start"]), 3)
        end = round(float(seg["end"]), 3)
        segments.append({
            "text": seg["text"].strip(),
            "start": start,
            "end": end,
            "duration": round(max(0.1, end - start), 3),
            "words": words,
        })

    if not segments:
        raise MediaProcessingError(f"Whisper produced 0 segments for '{audio_path}'. Check that the audio contains speech.")

    log(f"  → {len(segments)} raw Whisper segments", "info")
    return segments


def merge_short_segments(
    segments: list[dict],
    min_sec: float = SEGMENT_MIN_SEC,
    log: Callable[[str, str], None] = lambda m, lvl="info": print(m),
) -> list[dict]:
    """Merge segments shorter than min_sec into their following neighbour."""
    merged, i = [], 0
    while i < len(segments):
        seg = segments[i].copy()
        seg["words"] = list(seg.get("words", []))
        while seg["duration"] < min_sec and i + 1 < len(segments):
            i += 1
            nxt = segments[i]
            seg["text"] = (seg["text"] + " " + nxt["text"]).strip()
            seg["end"] = nxt["end"]
            seg["duration"] = round(max(0.1, seg["end"] - seg["start"]), 3)
            seg["words"].extend(nxt.get("words", []))
        merged.append(seg)
        i += 1
    log(f"  → {len(merged)} segments after merging short pauses", "info")
    return merged


# ══════════════════════════════════════════════════════════════
#  STEP 1B — SCRIPT-ONLY SEGMENTATION  (No audio / silent mode)
# ══════════════════════════════════════════════════════════════

_SCRIPT_ABBREVIATIONS = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs",
    "etc", "eg", "ie", "approx", "vol", "fig", "no",
}
_TRAILING_CLOSERS = "\"'”’)]}"
_CLAUSE_ENDINGS = (",", ";", ":", "—", "–", "-")


def _split_long_tokens(tokens: list[str], max_words: int = MAX_SCRIPT_WORDS_PER_CHUNK) -> list[str]:
    """Split oversized token sequences at clause boundaries or balanced word counts."""
    if len(tokens) <= max_words:
        return [" ".join(tokens)]

    chunks: list[str] = []
    remaining = list(tokens)
    while len(remaining) > max_words:
        n_parts = math.ceil(len(remaining) / max_words)
        target = math.ceil(len(remaining) / n_parts)
        low = max(4, target // 2)
        high = min(len(remaining) - 4, max_words)

        split_at: Optional[int] = None
        best_dist = len(remaining)
        for idx in range(low, high + 1):
            stripped = remaining[idx - 1].rstrip(_TRAILING_CLOSERS)
            if stripped.endswith(_CLAUSE_ENDINGS):
                dist = abs(idx - target)
                if dist < best_dist:
                    best_dist = dist
                    split_at = idx

        cut = split_at if split_at is not None else target
        chunks.append(" ".join(remaining[:cut]))
        remaining = remaining[cut:]

    if remaining:
        chunks.append(" ".join(remaining))
    return chunks


def _split_script_sentences(script_text: str, max_words: int = MAX_SCRIPT_WORDS_PER_CHUNK) -> list[str]:
    """Split a plain-text script into sentences/clauses suitable for visual segments."""
    normalized = script_text.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = [ln.strip() for ln in normalized.split("\n") if ln.strip()]
    raw_chunks: list[str] = []

    for para in paragraphs:
        tokens = para.split()
        buf: list[str] = []
        for tok in tokens:
            buf.append(tok)
            core = tok.rstrip(_TRAILING_CLOSERS)
            if not core or core[-1] not in ".!?":
                continue
            stem = core.rstrip(".!?").lower()
            is_abbrev = stem in _SCRIPT_ABBREVIATIONS or bool(re.fullmatch(r"(?:[a-z]\.)+[a-z]?", core.lower()))
            if is_abbrev:
                continue
            raw_chunks.extend(_split_long_tokens(buf, max_words=max_words))
            buf = []
        if buf:
            raw_chunks.extend(_split_long_tokens(buf, max_words=max_words))

    return raw_chunks


def _recompute_segment_timings(segments: list[dict]) -> list[dict]:
    """Ensure contiguous segment bounds and matching synthetic word timestamps."""
    cursor = 0.0
    timed: list[dict] = []
    for seg in segments:
        s = seg.copy()
        dur = round(max(0.1, float(s["duration"])), 3)
        tokens = [
            w["word"] if isinstance(w, dict) else str(w)
            for w in s.get("words", [])
        ] or s["text"].split()

        start = round(cursor, 3)
        end = round(start + dur, 3)
        s["start"] = start
        s["end"] = end
        s["duration"] = round(end - start, 3)

        if tokens:
            word_step = s["duration"] / len(tokens)
            words = []
            for j, tok in enumerate(tokens):
                w_start = round(start + j * word_step, 3)
                w_end = end if j == len(tokens) - 1 else round(start + (j + 1) * word_step, 3)
                words.append({"word": tok, "start": w_start, "end": w_end})
            s["words"] = words
        else:
            s["words"] = []

        cursor = end
        timed.append(s)
    return timed


def script_to_segments(
    script_text: str,
    wpm: float = DEFAULT_TEXT_WPM,
    min_sec: float = SEGMENT_MIN_SEC,
    log: Callable[[str, str], None] = lambda m, lvl="info": print(m),
) -> list[dict]:
    """
    Convert a .txt script into timed segments using reading-pace estimation (WPM).
    Produces the same segment/word schema as Whisper so Director splits work identically.
    """
    if wpm <= 0:
        raise ConfigurationError("Reading pace (--wpm) must be greater than 0.")
    if min_sec <= 0:
        raise ConfigurationError("Minimum segment duration (--min-segment) must be greater than 0.")

    chunks = _split_script_sentences(script_text)
    if not chunks:
        raise ConfigurationError("Script file contains no readable text segments.")

    sec_per_word = 60.0 / wpm
    raw_segments: list[dict] = []
    cursor = 0.0
    for chunk in chunks:
        tokens = chunk.split()
        if not tokens:
            continue
        dur = round(max(0.1, len(tokens) * sec_per_word), 3)
        start = round(cursor, 3)
        end = round(start + dur, 3)
        raw_segments.append({
            "text": chunk,
            "start": start,
            "end": end,
            "duration": round(end - start, 3),
            "words": [{"word": tok, "start": start, "end": end} for tok in tokens],
        })
        cursor = end

    if not raw_segments:
        raise ConfigurationError("Script file contains no readable text segments.")

    log(f"  → {len(raw_segments)} script clauses (~{wpm:.0f} WPM)", "info")
    merged = merge_short_segments(raw_segments, min_sec=min_sec, log=log)

    # Guarantee even a single-sentence or trailing short segment meets min_sec
    for seg in merged:
        if seg["duration"] < min_sec:
            seg["duration"] = round(min_sec, 3)

    timed = _recompute_segment_timings(merged)
    total_sec = sum(s["duration"] for s in timed)
    log(f"  → {len(timed)} timed segments ({total_sec:.1f}s estimated at {wpm:.0f} WPM)", "info")
    return timed


# ══════════════════════════════════════════════════════════════
#  STEP 2 — THE DIRECTOR  (Ollama LLM + explicit YAKE option)
# ══════════════════════════════════════════════════════════════

DIRECTOR_SYSTEM = """\
You are the cinematography director for a documentary film.

You will receive:
1. The complete documentary script (for full context)
2. A JSON list of timed narration segments to process

Your job: for each segment, decide what stock footage should appear on screen.

=== MANDATORY: EVERY SEGMENT GETS QUERIES ===
• Every single segment in the input MUST receive a non-empty "queries" array (or queries_part1 + queries_part2 when split).
• An empty array is NEVER acceptable.

=== QUERY RULES ===
• Write 3 search queries per segment, ordered: most specific → most generic
• Queries must be 3–6 words, visually concrete, no articles (a/the)
• Never repeat the same word twice within one query
• Use the FULL script context to resolve vague references:
    "the railway"  → e.g. "Indian Railways station 1990s"
    "the minister" → e.g. "Indian Railways minister press conference"
    "the system"   → e.g. "IRCTC website booking page screen"
• For abstract ideas, use visual metaphors:
    bureaucracy   → "government office workers files desks"
    failure       → "long queue frustrated passengers counters"
    protest       → "crowd gathering government building"
• Never use abstract words like "concept", "idea", "symbol" in queries

=== SPLIT RULES ===
• Segments marked eligible_for_split=true contain more than 6 seconds of speech
• If and ONLY IF the segment clearly describes two distinct visual scenes, you may split it
• To split: add "split_after_word" with the 0-based index of the last word in the first scene
• Also add queries_part1, visual_note_part1, queries_part2, visual_note_part2
• Do NOT split if it is one continuous visual idea, even if long

=== OUTPUT FORMAT ===
Return ONLY a valid JSON array with one object per segment in this batch,
preserving the exact "index" integers from the input. No explanation, no markdown fences.

Normal segment:
{
  "index": 0,
  "queries": ["specific query", "medium query", "generic fallback"],
  "visual_note": "one sentence: the ideal shot for this moment"
}

Split segment:
{
  "index": 3,
  "split_after_word": 7,
  "queries_part1": ["query1", "query2", "query3"],
  "visual_note_part1": "ideal shot for first half",
  "queries_part2": ["query1", "query2", "query3"],
  "visual_note_part2": "ideal shot for second half"
}
"""


def _parse_json_array(text: str) -> Optional[list]:
    """Extract the first JSON array from LLM output."""
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    try:
        data = json.loads(cleaned)
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        pass
    match = re.search(r"\[.*\]", cleaned, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group())
            if isinstance(data, list):
                return data
        except json.JSONDecodeError:
            pass
    return None


def _parse_json_array_partial(text: str) -> list[dict]:
    """Recover individual complete JSON objects from a truncated array response."""
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    objects: list[dict] = []
    depth = 0
    start = None
    in_str = False
    escape = False
    for i, ch in enumerate(cleaned):
        if escape:
            escape = False
            continue
        if ch == "\\" and in_str:
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start is not None:
                candidate = cleaned[start : i + 1]
                try:
                    obj = json.loads(candidate)
                    if isinstance(obj, dict) and "index" in obj:
                        objects.append(obj)
                except json.JSONDecodeError:
                    pass
                start = None
    return objects


def _resolve_batch_items(batch: list[dict], raw_items: list[dict]) -> dict[int, dict]:
    """
    Map returned Director objects to global segment indices safely.
    Handles models that accidentally re-number a batch 0..len(batch)-1 instead of
    preserving global indices (avoiding overwriting earlier batches).
    """
    expected_indices = [item["index"] for item in batch]
    expected_set = set(expected_indices)
    resolved: dict[int, dict] = {}

    if not raw_items:
        return resolved

    parsed_indices = [d.get("index") for d in raw_items if isinstance(d, dict)]
    all_local_renumbered = (
        expected_indices[0] != 0
        and len(raw_items) == len(batch)
        and parsed_indices == list(range(len(batch)))
    )
    if all_local_renumbered:
        for expected_idx, obj in zip(expected_indices, raw_items):
            fixed = dict(obj)
            fixed["index"] = expected_idx
            resolved[expected_idx] = fixed
        return resolved

    for pos, obj in enumerate(raw_items):
        if not isinstance(obj, dict):
            continue
        idx = obj.get("index")
        if isinstance(idx, bool):
            idx = None
        elif isinstance(idx, str) and idx.isdigit():
            idx = int(idx)
        if isinstance(idx, int) and idx in expected_set:
            resolved[idx] = obj
        elif len(raw_items) == len(batch) and pos < len(expected_indices):
            fixed = dict(obj)
            fixed["index"] = expected_indices[pos]
            resolved[expected_indices[pos]] = fixed

    return resolved


def _call_director_batch(
    full_script: str,
    batch: list[dict],
    cancel_event: Optional[threading.Event] = None,
) -> dict[int, dict]:
    """Run one streaming Ollama request for a batch of segments."""
    _check_cancelled(cancel_event)
    user_msg = (
        f"=== FULL DOCUMENTARY SCRIPT (context only) ===\n{full_script}\n\n"
        f"=== NARRATION SEGMENTS TO PROCESS (process ONLY these {len(batch)} segments) ===\n"
        f"{json.dumps(batch, indent=2)}"
    )

    try:
        r = requests.post(
            f"{OLLAMA_HOST}/api/generate",
            json={
                "model": DIRECTOR_MODEL,
                "system": DIRECTOR_SYSTEM,
                "prompt": user_msg,
                "stream": True,
                "options": {"temperature": 0.3, "num_predict": 4000, "num_ctx": 32768},
            },
            stream=True,
            timeout=(30, 240),
        )
    except requests.RequestException as exc:
        raise DirectorError(f"Director connection error talking to {OLLAMA_HOST}: {exc}") from exc

    if r.status_code != 200:
        body = ""
        try:
            body = r.text[:300]
        except Exception:
            pass
        raise DirectorError(f"Director HTTP {r.status_code} from Ollama: {body}")

    raw = ""
    try:
        for line in r.iter_lines():
            _check_cancelled(cancel_event)
            if not line:
                continue
            try:
                chunk = json.loads(line)
            except json.JSONDecodeError:
                continue
            if chunk.get("error"):
                raise DirectorError(f"Ollama Director error: {chunk['error']}")
            raw += chunk.get("response", "")
            if chunk.get("done"):
                break
    finally:
        r.close()

    parsed = _parse_json_array(raw)
    if not parsed:
        parsed = _parse_json_array_partial(raw)
    if not parsed:
        raise DirectorError(
            f"Director returned unparseable output for batch {batch[0]['index']}–{batch[-1]['index']}."
        )

    return _resolve_batch_items(batch, parsed)


def _dedupe_words_in_query(query: str) -> str:
    seen, words = set(), []
    for w in str(query).split():
        wl = w.lower()
        if wl not in seen:
            seen.add(wl)
            words.append(w)
    return " ".join(words)


def _clean_queries(queries: object) -> list[str]:
    if not isinstance(queries, list):
        return []
    cleaned = [_dedupe_words_in_query(q) for q in queries if isinstance(q, str) and q.strip()]
    seen, unique = set(), []
    for q in cleaned:
        if q not in seen:
            seen.add(q)
            unique.append(q)
    return unique[:3]


def _extract_keywords_yake(text: str, n: int = 4) -> list[str]:
    try:
        import yake
    except ImportError as exc:
        raise DependencyError(
            "YAKE fallback requested, but 'yake' is not installed. Run: pip install yake"
        ) from exc
    ext = yake.KeywordExtractor(lan="en", n=2, dedupLim=0.4, top=n)
    return [kw[0] for kw in ext.extract_keywords(text)]


def _build_yake_queries(text: str) -> list[str]:
    kws = _extract_keywords_yake(text)
    raw = []
    if len(kws) >= 2:
        raw.append(" ".join(kws[:2]))
    if len(kws) >= 3:
        raw.append(" ".join(kws[:3]))
    raw += kws
    cleaned = [_dedupe_words_in_query(q) for q in raw if q.strip()]
    seen, unique = set(), []
    for q in cleaned:
        if q and q not in seen:
            seen.add(q)
            unique.append(q)
    if not unique:
        # Fallback if YAKE returned empty on a very short utterance
        words = [w for w in re.findall(r"\b[a-zA-Z]{3,}\b", text)][:3]
        if words:
            unique = [" ".join(words)]
    return unique[:3]


def _yake_fallback(segments: list[dict]) -> list[dict]:
    enriched = []
    for seg in segments:
        s = seg.copy()
        s["queries"] = _build_yake_queries(seg["text"])
        s["visual_note"] = ""
        s["source"] = "yake"
        enriched.append(s)
    return enriched


def _apply_director_data(segments: list[dict], dir_data: list[dict]) -> list[dict]:
    """Merge Director output into segments, handling Whisper word-level splits safely."""
    result = []
    for seg, d in zip(segments, dir_data):
        split_idx = d.get("split_after_word")
        words = seg.get("words", [])
        src_tag = d.get("_source", "director")

        if (
            split_idx is not None
            and isinstance(split_idx, int)
            and not isinstance(split_idx, bool)
            and words
            and 0 < split_idx < len(words) - 1
        ):
            first_words = words[: split_idx + 1]
            second_words = words[split_idx + 1 :]
            dur1 = round(first_words[-1]["end"] - first_words[0]["start"], 3)
            dur2 = round(second_words[-1]["end"] - second_words[0]["start"], 3)

            q1 = _clean_queries(d.get("queries_part1"))
            q2 = _clean_queries(d.get("queries_part2"))
            if dur1 >= 1.5 and dur2 >= 1.5 and q1 and q2:
                result.append({
                    "text": " ".join(w["word"] for w in first_words),
                    "start": first_words[0]["start"],
                    "end": first_words[-1]["end"],
                    "duration": dur1,
                    "words": first_words,
                    "queries": q1,
                    "visual_note": str(d.get("visual_note_part1", "") or ""),
                    "source": "director_split_1",
                })
                result.append({
                    "text": " ".join(w["word"] for w in second_words),
                    "start": second_words[0]["start"],
                    "end": second_words[-1]["end"],
                    "duration": dur2,
                    "words": second_words,
                    "queries": q2,
                    "visual_note": str(d.get("visual_note_part2", "") or ""),
                    "source": "director_split_2",
                })
                continue

        s = seg.copy()
        s["queries"] = _clean_queries(d.get("queries"))
        s["visual_note"] = str(d.get("visual_note", "") or "")
        s["source"] = src_tag
        result.append(s)

    return result


def run_director(
    full_script: str,
    segments: list[dict],
    allow_split: bool = True,
    allow_yake_fallback: bool = False,
    cancel_event: Optional[threading.Event] = None,
    log: Callable[[str, str], None] = lambda m, lvl="info": print(m),
) -> list[dict]:
    """
    Run the Director LLM in batches.
    Fails explicitly with DirectorError unless allow_yake_fallback=True is passed.
    """
    try:
        _require_ollama_model(DIRECTOR_MODEL, "Director", "pass --yake-fallback")
    except DirectorError as exc:
        if not allow_yake_fallback:
            raise
        log(f"  ⚠ {exc}", "warn")
        log("  ⚠ Using explicit YAKE keyword fallback (--yake-fallback enabled)", "warn")
        return _yake_fallback(segments)

    log(f"  Running Director ({DIRECTOR_MODEL}) in batches of {DIRECTOR_BATCH_SIZE}...", "info")

    seg_payload = []
    for i, seg in enumerate(segments):
        item: dict = {"index": i, "text": seg["text"], "duration": round(seg["duration"], 1)}
        if allow_split and seg["duration"] > SPLIT_THRESHOLD and seg.get("words"):
            item["eligible_for_split"] = True
            item["words"] = [w["word"] for w in seg["words"]]
        seg_payload.append(item)

    all_results: dict[int, dict] = {}
    batches = [
        seg_payload[i : i + DIRECTOR_BATCH_SIZE]
        for i in range(0, len(seg_payload), DIRECTOR_BATCH_SIZE)
    ]

    for batch_num, batch in enumerate(batches, 1):
        _check_cancelled(cancel_event)
        log(
            f"    Batch {batch_num}/{len(batches)} (segments {batch[0]['index']}–{batch[-1]['index']})...",
            "info",
        )
        try:
            batch_resolved = _call_director_batch(full_script, batch, cancel_event=cancel_event)
            all_results.update(batch_resolved)
            got = sum(1 for item in batch if item["index"] in all_results)
            log(f"      → {got}/{len(batch)} segments resolved", "info")
        except DirectorError as exc:
            if not allow_yake_fallback:
                raise
            log(f"      ⚠ {exc} → YAKE fallback for this batch", "warn")

    dir_data: list[dict] = []
    missing_indices: list[int] = []
    for i, seg in enumerate(segments):
        item = all_results.get(i)
        has_queries = bool(
            item
            and (
                _clean_queries(item.get("queries"))
                or (_clean_queries(item.get("queries_part1")) and _clean_queries(item.get("queries_part2")))
            )
        )
        if item and has_queries:
            item_copy = dict(item)
            item_copy["_source"] = "director"
            dir_data.append(item_copy)
        else:
            missing_indices.append(i)
            if allow_yake_fallback:
                dir_data.append({
                    "index": i,
                    "queries": _build_yake_queries(seg["text"]),
                    "visual_note": "",
                    "_source": "yake",
                })

    if missing_indices:
        if not allow_yake_fallback:
            raise DirectorError(
                f"Director failed to return valid queries for {len(missing_indices)}/{len(segments)} "
                f"segment(s) (indices: {missing_indices[:10]}). Re-run or pass --yake-fallback."
            )
        log(
            f"  ⚠ {len(missing_indices)}/{len(segments)} segments used YAKE fallback",
            "warn",
        )
    else:
        log(f"  ✅ Director resolved all {len(segments)} segments", "ok")

    enriched = _apply_director_data(segments, dir_data)
    split_count = len(enriched) - len(segments)
    log(
        f"  ✅ {len(segments)} segments → {len(enriched)} "
        f"({'no splits' if split_count == 0 else f'{split_count} split(s)'})",
        "ok",
    )
    return enriched


# ══════════════════════════════════════════════════════════════
#  STEP 3 — MULTI-SOURCE STOCK SEARCH
# ══════════════════════════════════════════════════════════════

def detect_source(url: str) -> str:
    if "pexels.com" in url:
        return "Pexels"
    if "pixabay.com" in url:
        return "Pixabay"
    if "coverr.co" in url:
        return "Coverr"
    return "CDN"


def search_pexels(query: str, n: int = CANDIDATES_PER_SOURCE) -> list[str]:
    if _is_placeholder_key(PEXELS_API_KEY, "YOUR_PEXELS_API_KEY_HERE"):
        return []
    try:
        r = requests.get(
            "https://api.pexels.com/videos/search",
            headers={"Authorization": PEXELS_API_KEY},
            params={"query": query, "per_page": n, "orientation": "landscape", "size": "medium"},
            timeout=12,
        )
        time.sleep(PEXELS_DELAY_SEC)
    except requests.RequestException as exc:
        raise StockSearchError(f"Pexels network error for query '{query}': {exc}") from exc

    if r.status_code in (401, 403):
        raise StockSearchError(
            f"Pexels API authentication failed (HTTP {r.status_code}). Check PEXELS_API_KEY."
        )
    if r.status_code == 429:
        raise StockSearchError("Pexels API rate limit exceeded (HTTP 429).")
    if r.status_code != 200:
        raise StockSearchError(f"Pexels API returned HTTP {r.status_code}: {r.text[:200]}")

    urls = []
    for video in r.json().get("videos", []):
        files = sorted(video.get("video_files", []), key=lambda f: f.get("width", 0), reverse=True)
        for f in files:
            if f.get("width", 0) >= 1280:
                urls.append(f["link"])
                break
        else:
            if files:
                urls.append(files[0]["link"])
    return urls[:n]


def search_pixabay(query: str, n: int = CANDIDATES_PER_SOURCE) -> list[str]:
    if _is_placeholder_key(PIXABAY_API_KEY, "YOUR_PIXABAY_API_KEY_HERE"):
        return []
    try:
        r = requests.get(
            "https://pixabay.com/api/videos/",
            params={
                "key": PIXABAY_API_KEY,
                "q": query,
                "per_page": n,
                "video_type": "film",
                "safesearch": "true",
            },
            timeout=12,
        )
        time.sleep(PIXABAY_DELAY_SEC)
    except requests.RequestException as exc:
        raise StockSearchError(f"Pixabay network error for query '{query}': {exc}") from exc

    if r.status_code in (400, 401, 403):
        raise StockSearchError(
            f"Pixabay API error (HTTP {r.status_code}): {r.text[:200]}. Check PIXABAY_API_KEY."
        )
    if r.status_code == 429:
        raise StockSearchError("Pixabay API rate limit exceeded (HTTP 429).")
    if r.status_code != 200:
        raise StockSearchError(f"Pixabay API returned HTTP {r.status_code}: {r.text[:200]}")

    urls = []
    for hit in r.json().get("hits", []):
        vd = hit.get("videos", {})
        for size in ("large", "medium", "small"):
            if size in vd and vd[size].get("url"):
                urls.append(vd[size]["url"])
                break
    return urls[:n]


def search_coverr(
    query: str,
    n: int = CANDIDATES_PER_SOURCE,
    warn_once: Optional[Callable[[str], None]] = None,
) -> list[str]:
    """
    Coverr public endpoint (best-effort, no API key required).
    Since Coverr has no official public API SLA, failures are logged via warn_once
    instead of aborting when Pexels/Pixabay are active.
    """
    try:
        r = requests.get(
            "https://coverr.co/api/videos/search",
            params={"query": query, "page": 1},
            headers={"User-Agent": "Cinematix/4.0"},
            timeout=12,
        )
        time.sleep(COVERR_DELAY_SEC)
        if r.status_code != 200:
            if warn_once:
                warn_once(f"Coverr returned HTTP {r.status_code}; skipping Coverr for remaining searches.")
            return []
        data = r.json()
        hits = data.get("hits") or data.get("data") or data.get("videos") or []
        urls = []
        for hit in hits[:n]:
            url = (
                (hit.get("urls") or {}).get("mp4_download")
                or (hit.get("urls") or {}).get("mp4")
                or hit.get("mp4_url")
                or hit.get("url")
            )
            if url and str(url).startswith("http"):
                urls.append(url)
        return urls
    except (requests.RequestException, ValueError) as exc:
        if warn_once:
            warn_once(f"Coverr unavailable ({exc}); continuing with Pexels/Pixabay.")
        return []


def gather_candidates(
    queries: list[str],
    enable_coverr: bool = True,
    coverr_warn_once: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> list[str]:
    seen: set[str] = set()
    candidates: list[str] = []
    cap = CANDIDATES_PER_SOURCE * 3

    for query in queries:
        _check_cancelled(cancel_event)
        batch = search_pexels(query) + search_pixabay(query)
        if enable_coverr:
            batch += search_coverr(query, warn_once=coverr_warn_once)
        for url in batch:
            if url not in seen:
                seen.add(url)
                candidates.append(url)
        if len(candidates) >= cap:
            break
    return candidates


# ══════════════════════════════════════════════════════════════
#  STEP 4 — DOWNLOAD
# ══════════════════════════════════════════════════════════════

def download_clip(
    url: str,
    dest: Path,
    retries: int = 2,
    cancel_event: Optional[threading.Event] = None,
    log: Callable[[str, str], None] = lambda m, lvl="info": print(m),
) -> bool:
    if dest.exists() and dest.stat().st_size > 0:
        return True

    tmp = dest.with_suffix(".tmp")
    last_err: Optional[Exception] = None

    for attempt in range(retries + 1):
        _check_cancelled(cancel_event)
        try:
            with requests.get(url, stream=True, timeout=60) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        _check_cancelled(cancel_event)
                        if chunk:
                            f.write(chunk)
            if tmp.stat().st_size == 0:
                raise IOError("Downloaded file is empty (0 bytes)")
            tmp.replace(dest)
            return True
        except PipelineCancelledError:
            tmp.unlink(missing_ok=True)
            raise
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            last_err = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))

    log(f"      ⚠ Download failed ({detect_source(url)}): {last_err}", "warn")
    return False


# ══════════════════════════════════════════════════════════════
#  STEP 5 — VISUAL SCORING  (LLaVA)
# ══════════════════════════════════════════════════════════════

def probe_video_duration(
    video_path: Path,
    cancel_event: Optional[threading.Event] = None,
) -> float:
    """Return video duration in seconds via ffprobe; raise MediaProcessingError if unreadable."""
    res = _run_subprocess(
        [
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_streams", "-show_format", str(video_path),
        ],
        cancel_event=cancel_event,
    )
    if res.returncode != 0:
        raise MediaProcessingError(
            f"ffprobe failed on '{video_path.name}': {res.stderr.strip()}"
        )
    try:
        info = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise MediaProcessingError(
            f"ffprobe returned invalid JSON for '{video_path.name}': {exc}"
        ) from exc

    video_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    if not video_streams:
        raise MediaProcessingError(f"No video stream found in '{video_path.name}'.")

    for source in (video_streams[0], info.get("format", {})):
        raw_dur = source.get("duration")
        if raw_dur is not None:
            try:
                dur = float(raw_dur)
                if dur > 0:
                    return dur
            except (TypeError, ValueError):
                pass

    raise MediaProcessingError(f"Could not determine duration of '{video_path.name}'.")


def extract_keyframes(
    video_path: Path,
    uid: str,
    frames_dir: Path,
    n: int = FRAMES_PER_CLIP,
    cancel_event: Optional[threading.Event] = None,
) -> list[Path]:
    duration = probe_video_duration(video_path, cancel_event=cancel_event)
    frames: list[Path] = []

    for i in range(n):
        _check_cancelled(cancel_event)
        t = duration * (i + 1) / (n + 1)
        fp = frames_dir / f"f_{uid}_{i}.jpg"
        if not fp.exists() or fp.stat().st_size == 0:
            res = _run_subprocess(
                [
                    "ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(video_path),
                    "-frames:v", "1", "-q:v", "3", str(fp),
                ],
                cancel_event=cancel_event,
            )
            if res.returncode != 0 or not fp.exists():
                fp.unlink(missing_ok=True)
                raise MediaProcessingError(
                    f"Failed extracting keyframe {i} from '{video_path.name}': {res.stderr.strip()}"
                )
        frames.append(fp)
    return frames


def score_clip(
    frames: list[Path],
    segment_text: str,
    visual_note: str,
    cancel_event: Optional[threading.Event] = None,
) -> float:
    if not frames:
        raise VisionScoringError("No keyframes available to score.")

    context = segment_text + (f"\n\nIdeal shot: {visual_note}" if visual_note else "")
    scores: list[int] = []

    for fp in frames:
        _check_cancelled(cancel_event)
        b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
        prompt = (
            f'Documentary moment: "{context}"\n\n'
            f"Rate how well this video frame fits that moment (0–10).\n"
            f"Consider: subject, location, mood, era.\n"
            f"Reply with ONLY a single integer."
        )
        try:
            r = requests.post(
                f"{OLLAMA_HOST}/api/generate",
                json={
                    "model": VISION_MODEL,
                    "prompt": prompt,
                    "images": [b64],
                    "stream": False,
                    "options": {"temperature": 0.1, "num_predict": 5},
                },
                timeout=VISION_TIMEOUT,
            )
        except requests.RequestException as exc:
            raise VisionScoringError(
                f"Vision scoring request to {OLLAMA_HOST} failed: {exc}"
            ) from exc

        if r.status_code != 200:
            raise VisionScoringError(
                f"Vision model '{VISION_MODEL}' returned HTTP {r.status_code}: {r.text[:200]}"
            )

        resp_text = r.json().get("response", "")
        nums = re.findall(r"\b(10|[0-9])\b", resp_text)
        if not nums:
            raise VisionScoringError(
                f"Vision model '{VISION_MODEL}' returned non-numeric score: {resp_text!r}"
            )
        scores.append(int(nums[0]))

    return round(sum(scores) / len(scores), 2)


def pick_best_clip(
    candidate_urls: list[str],
    seg_text: str,
    visual_note: str,
    seg_idx: int,
    use_vision: bool,
    clips_dir: Path,
    frames_dir: Path,
    used_urls: Optional[set[str]] = None,
    cancel_event: Optional[threading.Event] = None,
    log: Callable[[str, str], None] = lambda m, lvl="info": print(m),
) -> tuple[Optional[Path], Optional[str]]:
    """
    Download and optionally score candidates.
    Deduplicates against used_urls across segments so B-roll does not repeat.
    Returns (clip_path, chosen_url).
    """
    pool = [u for u in candidate_urls if used_urls is None or u not in used_urls]
    if not pool and candidate_urls:
        log("      ⚠ All candidate URLs were already used in earlier segments; skipping repeats", "warn")
        return None, None

    scored: list[tuple[Path, str, float]] = []

    for url in pool:
        _check_cancelled(cancel_event)
        source = detect_source(url)
        uhash = url_hash(url)
        raw = clips_dir / f"raw_{uhash}.mp4"
        if not download_clip(url, raw, cancel_event=cancel_event, log=log):
            continue

        if not use_vision:
            return raw, url

        frames = extract_keyframes(
            raw, f"{seg_idx:04d}_{uhash}", frames_dir=frames_dir, cancel_event=cancel_event
        )
        score = score_clip(frames, seg_text, visual_note, cancel_event=cancel_event)
        scored.append((raw, url, score))
        flag = "✅" if score >= MIN_SCORE_TO_USE else "⚠"
        log(f"      {flag} [{source}] {score:.1f}/10", "info")

    if not scored:
        return None, None

    scored.sort(key=lambda x: -x[2])
    best_path, best_url, best_score = scored[0]
    if best_score < MIN_SCORE_TO_USE:
        log(f"      ✗ Best {best_score:.1f} < threshold {MIN_SCORE_TO_USE} → placeholder", "warn")
        return None, None

    log(f"      → Picked {best_score:.1f}  {best_path.name}", "ok")
    return best_path, best_url


# ══════════════════════════════════════════════════════════════
#  STEP 6 — TRIM + SCALE  (FFmpeg)
# ══════════════════════════════════════════════════════════════

def trim_and_scale(
    src: Path,
    dest: Path,
    duration: float,
    width: int = OUTPUT_WIDTH,
    height: int = OUTPUT_HEIGHT,
    fps: int = OUTPUT_FPS,
    cancel_event: Optional[threading.Event] = None,
) -> None:
    """
    Trim or loop src to exact Whisper duration and normalize resolution/FPS/pixel format.
    Raises MediaProcessingError on failure (never swallows FFmpeg errors).
    """
    src_duration = probe_video_duration(src, cancel_event=cancel_event)
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,"
        f"setsar=1,fps={fps},format=yuv420p"
    )
    cmd = ["ffmpeg", "-y"]
    if src_duration + 0.05 < duration:
        # Loop short stock footage so audio/video sync never drifts
        cmd += ["-stream_loop", "-1"]
    cmd += [
        "-i", str(src),
        "-t", f"{duration:.3f}",
        "-vf", vf,
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        "-pix_fmt", "yuv420p",
        "-an", "-movflags", "+faststart",
        str(dest),
    ]
    res = _run_subprocess(cmd, cancel_event=cancel_event)
    if res.returncode != 0 or not dest.exists():
        dest.unlink(missing_ok=True)
        raise MediaProcessingError(
            f"FFmpeg trim_and_scale failed for '{src.name}': {res.stderr.strip()[-500:]}"
        )


def black_placeholder(
    dest: Path,
    duration: float,
    width: int = OUTPUT_WIDTH,
    height: int = OUTPUT_HEIGHT,
    fps: int = OUTPUT_FPS,
    cancel_event: Optional[threading.Event] = None,
) -> None:
    cmd = [
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", f"color=black:size={width}x{height}:rate={fps}:duration={duration:.3f},setsar=1,format=yuv420p",
        "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
        str(dest),
    ]
    res = _run_subprocess(cmd, cancel_event=cancel_event)
    if res.returncode != 0 or not dest.exists():
        dest.unlink(missing_ok=True)
        raise MediaProcessingError(
            f"FFmpeg black_placeholder failed: {res.stderr.strip()[-500:]}"
        )


# ══════════════════════════════════════════════════════════════
#  STEP 7 — ASSEMBLE
# ══════════════════════════════════════════════════════════════

def _escape_concat_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''")


def assemble_video(
    audio_path: Optional[str],
    clips: list[Path],
    out: Path,
    output_dir: Path,
    cancel_event: Optional[threading.Event] = None,
) -> None:
    if not clips:
        raise MediaProcessingError("No clips provided to assemble_video.")

    concat_txt = output_dir / "concat_list.txt"
    vid = output_dir / "_vid.mp4"
    try:
        with open(concat_txt, "w", encoding="utf-8") as f:
            for p in clips:
                f.write(f"file '{_escape_concat_path(p)}'\n")

        concat_cmd = [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0",
            "-i", str(concat_txt), "-c", "copy",
        ]
        if not audio_path:
            concat_cmd += ["-an", "-movflags", "+faststart"]
        concat_cmd.append(str(vid))

        res1 = _run_subprocess(concat_cmd, cancel_event=cancel_event)
        if res1.returncode != 0:
            raise MediaProcessingError(f"FFmpeg concat failed: {res1.stderr.strip()[-500:]}")

        if audio_path:
            res2 = _run_subprocess(
                [
                    "ffmpeg", "-y", "-i", str(vid), "-i", audio_path,
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out),
                ],
                cancel_event=cancel_event,
            )
            if res2.returncode != 0:
                raise MediaProcessingError(f"FFmpeg audio mux failed: {res2.stderr.strip()[-500:]}")
        else:
            if not vid.exists() or vid.stat().st_size == 0:
                raise MediaProcessingError("FFmpeg concat produced an empty video file.")
            vid.replace(out)
    finally:
        vid.unlink(missing_ok=True)
        concat_txt.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════
#  STEP 8 — EXPORT EDL
# ══════════════════════════════════════════════════════════════

def _tc(s: float, fps: int = OUTPUT_FPS) -> str:
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    sec = int(s % 60)
    fr = min(int(round((s % 1) * fps)), fps - 1)
    return f"{h:02d}:{m:02d}:{sec:02d}:{fr:02d}"


def export_edl(segments: list[dict], path: Path, fps: int = OUTPUT_FPS) -> None:
    lines = ["TITLE: Cinematix_Rough_Cut", "FCM: NON-DROP FRAME", ""]
    cursor = 0.0
    for i, seg in enumerate(segments, 1):
        dur = seg["duration"]
        clip_path = seg.get("clip_path")
        name = Path(clip_path).name if clip_path else f"clip_{i-1:04d}.mp4"
        raw_note = (seg.get("visual_note") or seg["text"]).replace("\r", " ").replace("\n", " ")
        note = raw_note[:60]
        tag = f"{seg.get('source', '?')},placeholder" if seg.get("is_placeholder") else seg.get("source", "?")
        lines += [
            f"{i:03d}  AX       V     C        {_tc(0, fps)} {_tc(dur, fps)} {_tc(cursor, fps)} {_tc(cursor + dur, fps)}",
            f"* FROM CLIP NAME: {name}",
            f"* COMMENT: [{tag}] {note}",
            "",
        ]
        cursor += dur
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


# ══════════════════════════════════════════════════════════════
#  CACHE HELPERS
# ══════════════════════════════════════════════════════════════

def _segment_cache_key(seg: dict, width: int, height: int, fps: int, use_vision: bool) -> str:
    payload = {
        "text": seg.get("text", ""),
        "duration": seg.get("duration", 0),
        "queries": seg.get("queries", []),
        "width": width,
        "height": height,
        "fps": fps,
        "use_vision": use_vision,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _read_cache_meta(meta_path: Path) -> Optional[dict]:
    if not meta_path.exists():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


# ══════════════════════════════════════════════════════════════
#  MAIN ORCHESTRATOR
# ══════════════════════════════════════════════════════════════

def run_pipeline(
    audio_path: Optional[str] = None,
    script_path: Optional[str] = None,
    whisper_model: str = "base",
    language: Optional[str] = "en",
    use_gpu: bool = True,
    use_vision: bool = True,
    allow_split: bool = True,
    allow_yake_fallback: bool = False,
    output_dir: Optional[str] = None,
    wpm: float = DEFAULT_TEXT_WPM,
    min_segment_sec: float = SEGMENT_MIN_SEC,
    progress_callback: Optional[Callable[[str, str], None]] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> dict:
    """Run the full Cinematix pipeline and return a summary dictionary."""
    reload_config()

    out_dir = Path(output_dir) if output_dir else DEFAULT_OUTPUT_DIR
    clips_dir = out_dir / "clips_raw"
    trimmed_dir = out_dir / "clips_trimmed"
    frames_dir = out_dir / "frames"

    def _log(msg: str, level: str = "info") -> None:
        print(msg)
        if log_callback:
            log_callback(msg, level)

    def _progress(step: str, detail: str = "") -> None:
        if detail and step != "segment":
            _log(detail, "step" if step in ("transcribe", "director", "footage", "assemble", "edl", "manifest") else "info")
        if progress_callback:
            progress_callback(step, detail)

    _log("\n" + "═" * 64, "info")
    _log("  Cinematix Pipeline v4.0", "info")
    _log("═" * 64, "info")

    # ── Preflight checks (fail fast before heavy work) ─────────
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise DependencyError(
            "FFmpeg/FFprobe not found in PATH. Install FFmpeg (e.g. 'winget install ffmpeg') and restart."
        )

    if wpm <= 0:
        raise ConfigurationError("Reading pace (--wpm) must be greater than 0.")
    if min_segment_sec <= 0:
        raise ConfigurationError("Minimum segment duration (--min-segment) must be greater than 0.")

    audio_file: Optional[Path] = None
    if audio_path:
        audio_file = Path(audio_path)
        if not audio_file.exists() or not audio_file.is_file():
            raise ConfigurationError(f"Audio file not found: {audio_path}")

    script_file: Optional[Path] = None
    full_script = ""
    if script_path:
        script_file = Path(script_path)
        if not script_file.exists() or not script_file.is_file():
            raise ConfigurationError(f"Script file not found: {script_path}")
        try:
            full_script = script_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigurationError(f"Failed to read script file '{script_path}': {exc}") from exc

    if audio_file is None:
        if script_file is None:
            raise ConfigurationError(
                "No audio or script file provided. Pass an audio file or a --script .txt file."
            )
        if not full_script.strip():
            raise ConfigurationError(f"Script file is empty: {script_path}")

    has_pexels = not _is_placeholder_key(PEXELS_API_KEY, "YOUR_PEXELS_API_KEY_HERE")
    has_pixabay = not _is_placeholder_key(PIXABAY_API_KEY, "YOUR_PIXABAY_API_KEY_HERE")
    if not has_pexels and not has_pixabay:
        raise ConfigurationError(
            "No stock footage API keys configured. Set PEXELS_API_KEY and/or PIXABAY_API_KEY "
            "in .env or via Settings."
        )

    if use_vision:
        _require_ollama_model(VISION_MODEL, "Vision scoring", "pass --no-vision")

    if not allow_yake_fallback:
        _require_ollama_model(DIRECTOR_MODEL, "Director", "pass --yake-fallback")

    for d in (out_dir, clips_dir, trimmed_dir, frames_dir):
        d.mkdir(parents=True, exist_ok=True)

    # ── 1. Transcribe or Segment Script ────────────────────────
    _check_cancelled(cancel_event)
    if audio_file is not None:
        _progress("transcribe", "\n[1/6] 🎙  Transcribing voiceover (Whisper)...")
        segments = transcribe_audio(str(audio_file), whisper_model, use_gpu, language=language, log=_log)
        segments = merge_short_segments(segments, min_sec=min_segment_sec, log=_log)
    else:
        _progress("transcribe", "\n[1/6] 📝  Segmenting script (text-only mode, silent video)...")
        segments = script_to_segments(full_script, wpm=wpm, min_sec=min_segment_sec, log=_log)

    # ── 2. Director ────────────────────────────────────────────
    _check_cancelled(cancel_event)
    _progress("director", "\n[2/6] 🎬  Director — building visual brief...")
    if script_file is not None:
        _log(f"  Script: {script_path} ({len(full_script)} chars)", "info")
    else:
        full_script = " ".join(s["text"] for s in segments)
        _log("  No script provided — using Whisper transcript as context", "info")

    segments = run_director(
        full_script,
        segments,
        allow_split=allow_split,
        allow_yake_fallback=allow_yake_fallback,
        cancel_event=cancel_event,
        log=_log,
    )

    # ── 3–5. Per-segment footage search, scoring & trim ────────
    _check_cancelled(cancel_event)
    active_sources = [s for s, ok in [("Pexels", has_pexels), ("Pixabay", has_pixabay), ("Coverr", True)] if ok]
    _progress(
        "footage",
        f"\n[3/6] 🔍  Footage search + score  |  {' + '.join(active_sources)}  |  "
        f"Vision: {'LLaVA on' if use_vision else 'off'}",
    )
    _log(f"      {len(segments)} segments to process\n", "info")

    hits = misses = 0
    clip_seq: list[Path] = []
    used_urls: set[str] = set()
    coverr_state = {"enabled": True, "warned": False}

    def _warn_coverr(msg: str) -> None:
        if not coverr_state["warned"]:
            _log(f"      ⚠ {msg}", "warn")
            coverr_state["warned"] = True
        coverr_state["enabled"] = False

    for idx, seg in enumerate(segments):
        _check_cancelled(cancel_event)
        src_icon = {
            "director": "🎬",
            "director_split_1": "✂1",
            "director_split_2": "✂2",
            "yake": "📝",
        }.get(seg.get("source", ""), "?")
        preview = seg["text"][:52] + ("…" if len(seg["text"]) > 52 else "")
        _log(f'  [{idx+1:>3}/{len(segments)}] {src_icon} {seg["duration"]:.1f}s  "{preview}"', "info")
        if seg.get("visual_note"):
            _log(f"          → {seg['visual_note'][:70]}", "info")
        _log(f"          Q: {seg.get('queries', [])}", "info")

        trimmed = trimmed_dir / f"clip_{idx:04d}.mp4"
        meta_file = trimmed_dir / f"clip_{idx:04d}.meta.json"
        cache_key = _segment_cache_key(seg, OUTPUT_WIDTH, OUTPUT_HEIGHT, OUTPUT_FPS, use_vision)
        _progress("segment", f"{idx+1}:{len(segments)}")

        cached_meta = _read_cache_meta(meta_file)
        if trimmed.exists() and cached_meta and cached_meta.get("key") == cache_key:
            _log("          ✔ Cached", "ok")
            clip_seq.append(trimmed)
            seg["clip_path"] = str(trimmed)
            if cached_meta.get("url"):
                used_urls.add(cached_meta["url"])
                seg["source_url"] = cached_meta["url"]
            if cached_meta.get("is_placeholder"):
                seg["is_placeholder"] = True
                misses += 1
            else:
                hits += 1
            continue

        candidates = gather_candidates(
            seg.get("queries", []),
            enable_coverr=coverr_state["enabled"],
            coverr_warn_once=_warn_coverr,
            cancel_event=cancel_event,
        )
        _log(f"          {len(candidates)} candidates", "info")

        best_raw, chosen_url = (
            pick_best_clip(
                candidates,
                seg["text"],
                seg.get("visual_note", ""),
                idx,
                use_vision,
                clips_dir=clips_dir,
                frames_dir=frames_dir,
                used_urls=used_urls,
                cancel_event=cancel_event,
                log=_log,
            )
            if candidates
            else (None, None)
        )

        if best_raw and chosen_url:
            trim_and_scale(best_raw, trimmed, seg["duration"], cancel_event=cancel_event)
            clip_seq.append(trimmed)
            used_urls.add(chosen_url)
            seg["clip_path"] = str(trimmed)
            seg["source_url"] = chosen_url
            seg["is_placeholder"] = False
            meta_file.write_text(
                json.dumps({"key": cache_key, "url": chosen_url, "is_placeholder": False}),
                encoding="utf-8",
            )
            hits += 1
            _log(f"          ✅ {seg['duration']:.1f}s clip ready", "ok")
        else:
            black_placeholder(trimmed, seg["duration"], cancel_event=cancel_event)
            clip_seq.append(trimmed)
            seg["clip_path"] = str(trimmed)
            seg["is_placeholder"] = True
            meta_file.write_text(
                json.dumps({"key": cache_key, "url": None, "is_placeholder": True}),
                encoding="utf-8",
            )
            misses += 1
            _log(f"          ⬛ Placeholder ({seg['duration']:.1f}s)", "warn")

    _log(f"\n  ── {hits} clips  |  {misses} placeholders ──", "info")

    # ── 4. Assemble ────────────────────────────────────────────
    _check_cancelled(cancel_event)
    _progress("assemble", "\n[4/6] 🎬  Assembling rough cut...")
    out_vid = out_dir / "rough_cut.mp4"
    assemble_video(
        str(audio_file) if audio_file is not None else None,
        clip_seq,
        out_vid,
        output_dir=out_dir,
        cancel_event=cancel_event,
    )
    mode_note = "silent" if audio_file is None else "with audio"
    _log(f"  ✅  rough_cut.mp4  ({out_vid.stat().st_size // (1024 * 1024)} MB, {mode_note})", "ok")

    # ── 5. EDL ─────────────────────────────────────────────────
    _check_cancelled(cancel_event)
    _progress("edl", "\n[5/6] 📋  Exporting EDL...")
    edl_path = out_dir / "timeline.edl"
    export_edl(segments, edl_path)
    _log("  ✅  timeline.edl", "ok")

    # ── 6. Manifest ────────────────────────────────────────────
    _check_cancelled(cancel_event)
    _progress("manifest", "\n[6/6] 💾  Saving manifest...")
    clean = [{k: v for k, v in s.items() if k != "words"} for s in segments]
    manifest_path = out_dir / "segments.json"
    manifest_path.write_text(json.dumps(clean, indent=2), encoding="utf-8")
    _log("  ✅  segments.json", "ok")

    total_min = sum(s["duration"] for s in segments) / 60
    _log("\n" + "═" * 64, "info")
    _log("  ✅  Pipeline complete!", "ok")
    _log(f"  ⏱  {total_min:.1f} min  |  {len(segments)} segments  |  {hits}/{len(segments)} clips", "info")
    _log(f"  📂  {out_dir.resolve()}", "info")
    _log("═" * 64 + "\n", "info")

    _progress("done", f"done:{hits}/{len(segments)}:{out_dir.resolve()}")
    return {
        "mode": "audio" if audio_file is not None else "text_only",
        "total_min": total_min,
        "segments": len(segments),
        "hits": hits,
        "misses": misses,
        "output_dir": str(out_dir.resolve()),
        "video_path": str(out_vid.resolve()),
        "edl_path": str(edl_path.resolve()),
        "manifest_path": str(manifest_path.resolve()),
    }


# ══════════════════════════════════════════════════════════════
#  CLI
# ══════════════════════════════════════════════════════════════

def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Cinematix v4.0 — Director-driven documentary pipeline")
    ap.add_argument(
        "input_file",
        nargs="?",
        default=None,
        help="Voiceover file (.mp3 .m4a .wav .flac) or script (.txt for silent text-only mode)",
    )
    ap.add_argument(
        "--script",
        help="Full typed script .txt (recommended with audio, or standalone without audio)",
        default=None,
    )
    ap.add_argument(
        "--text-only",
        action="store_true",
        help="Generate a silent video using only a .txt script (no audio/Whisper required)",
    )
    ap.add_argument(
        "--wpm",
        type=float,
        default=DEFAULT_TEXT_WPM,
        help=f"Reading pace in words/minute for text-only timing (default: {int(DEFAULT_TEXT_WPM)})",
    )
    ap.add_argument(
        "--min-segment",
        type=float,
        default=SEGMENT_MIN_SEC,
        help=f"Minimum segment duration in seconds (default: {SEGMENT_MIN_SEC})",
    )
    ap.add_argument(
        "--model",
        default="base",
        choices=["tiny", "base", "small", "medium", "large"],
        help="Whisper model size (default: base)",
    )
    ap.add_argument("--language", default="en", help="Spoken language code or 'auto' (default: en)")
    ap.add_argument("--output", default=None, help="Output directory (default: ./output)")
    ap.add_argument("--no-gpu", action="store_true", help="Force CPU Whisper")
    ap.add_argument("--no-vision", action="store_true", help="Skip LLaVA visual scoring")
    ap.add_argument("--no-split", action="store_true", help="Disable sub-segment splitting")
    ap.add_argument(
        "--yake-fallback",
        action="store_true",
        help="Allow YAKE keyword extraction if Ollama/Director is unavailable",
    )
    return ap


def _resolve_cli_inputs(args: argparse.Namespace, parser: argparse.ArgumentParser) -> tuple[Optional[str], Optional[str]]:
    """Resolve (audio_path, script_path) from CLI arguments cleanly."""
    input_file: Optional[str] = args.input_file
    script_arg: Optional[str] = args.script

    if input_file and Path(input_file).suffix.lower() == ".txt":
        if script_arg and Path(script_arg).resolve() != Path(input_file).resolve():
            parser.error("Provide either a positional .txt script or --script, not two different script files.")
        return None, input_file

    if args.text_only:
        if input_file:
            parser.error("--text-only cannot be combined with an audio input file; pass a .txt script only.")
        if not script_arg:
            parser.error("--text-only requires --script <file.txt> (or a positional .txt file).")
        return None, script_arg

    if input_file is None:
        if script_arg:
            return None, script_arg
        parser.error("Provide an audio file or --script <file.txt>.")

    return input_file, script_arg


if __name__ == "__main__":
    ap = build_arg_parser()
    args = ap.parse_args()
    cli_audio, cli_script = _resolve_cli_inputs(args, ap)

    try:
        run_pipeline(
            audio_path=cli_audio,
            script_path=cli_script,
            whisper_model=args.model,
            language=args.language,
            use_gpu=not args.no_gpu,
            use_vision=not args.no_vision,
            allow_split=not args.no_split,
            allow_yake_fallback=args.yake_fallback,
            output_dir=args.output,
            wpm=args.wpm,
            min_segment_sec=args.min_segment,
        )
    except PipelineCancelledError:
        print("\n⚠ Cancelled.")
        sys.exit(130)
    except PipelineError as exc:
        print(f"\n✗ Error: {exc}", file=sys.stderr)
        sys.exit(1)
