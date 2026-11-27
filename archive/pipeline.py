#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════╗
║           AutoDoc Pipeline  v4.0                             ║
║                                                              ║
║  .mp3/.m4a/.wav  +  script.txt                              ║
║       ↓                                                      ║
║  Whisper  →  word-level timestamps (the timing oracle)       ║
║  Director →  context-aware queries + optional split points   ║
║  Pexels / Pixabay / Coverr  →  candidate clips               ║
║  LLaVA   →  visual relevance scoring                         ║
║  FFmpeg  →  trim, scale, assemble, mux voiceover             ║
║       ↓                                                      ║
║  rough_cut.mp4  +  timeline.edl  +  segments.json            ║
╚══════════════════════════════════════════════════════════════╝

Usage:
    python pipeline.py voiceover.mp3 --script script.txt
    python pipeline.py voiceover.mp3 --script script.txt --model small
    python pipeline.py voiceover.mp3                        (transcript used as context)
    python pipeline.py voiceover.mp3 --no-vision            (skip LLaVA scoring)
    python pipeline.py voiceover.mp3 --no-split             (disable sub-segment splitting)
"""

import os, sys, json, re, time, hashlib, argparse, subprocess, base64
import requests
from pathlib import Path
from typing import Optional

# ══════════════════════════════════════════════════════════════
#  CONFIGURATION — edit before first run
# ══════════════════════════════════════════════════════════════

# Free API keys:
#   Pexels  → https://www.pexels.com/api/
#   Pixabay → https://pixabay.com/api/docs/
PEXELS_API_KEY  = os.environ.get("PEXELS_API_KEY", "")
PIXABAY_API_KEY = os.environ.get("PIXABAY_API_KEY", "")
# Coverr  → no key needed

# Output
OUTPUT_WIDTH  = 1920
OUTPUT_HEIGHT = 1080
OUTPUT_FPS    = 24
OUTPUT_DIR    = Path("./output")
CLIPS_DIR     = Path("./output/clips_raw")
TRIMMED_DIR   = Path("./output/clips_trimmed")
FRAMES_DIR    = Path("./output/frames")

# Segmentation
SEGMENT_MIN_SEC   = 3.5    # merge segments shorter than this
SPLIT_THRESHOLD   = 6.0    # segments longer than this are eligible for Director-guided split

# Ollama
OLLAMA_HOST    = "http://localhost:11434"
DIRECTOR_MODEL = "qwen2.5:14b"
VISION_MODEL   = "llava"            # or "llava:13b" for better accuracy

# Free API keys (Unsplash: unsplash.com/developers, Videezy: videezy.com/api)
UNSPLASH_API_KEY = "YOUR_UNSPLASH_KEY_HERE"   # 50 req/hr free
VIDEEZY_API_KEY  = "YOUR_VIDEEZY_KEY_HERE"    # free tier available

# Stock search — 3 candidates × 5 sources = 15 total
CANDIDATES_PER_SOURCE = 3
PEXELS_DELAY_SEC      = 0.4
PIXABAY_DELAY_SEC     = 0.3
COVERR_DELAY_SEC      = 0.3
UNSPLASH_DELAY_SEC    = 0.3
VIDEEZY_DELAY_SEC     = 0.3

# LLaVA scoring
# Vision scoring is OFF by default (use --vision to enable).
# llava 7b (base) is faster than llava:13b for this task.
# Run: ollama pull llava   (gets the 7b version)
FRAMES_PER_CLIP  = 1           # 1 frame per clip is enough for scoring
VISION_TIMEOUT   = 120         # generous timeout for model load on first call
MIN_SCORE_TO_USE = 3           # threshold to use a clip


# ══════════════════════════════════════════════════════════════
#  UTILITY
# ══════════════════════════════════════════════════════════════

def url_hash(url: str) -> str:
    return hashlib.md5(url.encode()).hexdigest()[:10]

def _model_available(model_prefix: str) -> bool:
    try:
        r = requests.get(f"{OLLAMA_HOST}/api/tags", timeout=3)
        models = [m["name"] for m in r.json().get("models", [])]
        return any(model_prefix.split(":")[0] in m for m in models)
    except Exception:
        return False


# ══════════════════════════════════════════════════════════════
#  STEP 1 — TRANSCRIPTION  (Whisper)
#
#  Whisper is the sole timing oracle. It physically analyses the
#  audio waveform and returns exact start/end times per word.
#  No LLM ever touches or estimates timestamps.
# ══════════════════════════════════════════════════════════════

def transcribe_audio(audio_path: str, model_size: str = "base", use_gpu: bool = True) -> list[dict]:
    """
    Returns segments, each containing:
        text      — spoken text of this segment
        start     — float seconds, from Whisper waveform analysis
        end       — float seconds, from Whisper waveform analysis
        duration  — end - start
        words     — list of {word, start, end} for sub-segment splitting
    """
    print(f"  Loading Whisper '{model_size}'...")
    import whisper
    device = "cuda" if use_gpu else "cpu"
    try:
        model = whisper.load_model(model_size, device=device)
    except Exception:
        print("  ⚠ GPU failed, using CPU")
        model = whisper.load_model(model_size, device="cpu")

    result = model.transcribe(audio_path, word_timestamps=True, language="en", verbose=False)

    segments = []
    for seg in result["segments"]:
        # Collect word-level timestamps — needed for sub-segment splitting
        words = []
        for w in seg.get("words", []):
            words.append({
                "word" : w["word"].strip(),
                "start": round(w["start"], 3),
                "end"  : round(w["end"],   3),
            })

        segments.append({
            "text"    : seg["text"].strip(),
            "start"   : round(seg["start"], 3),
            "end"     : round(seg["end"],   3),
            "duration": round(seg["end"] - seg["start"], 3),
            "words"   : words,
        })

    print(f"  → {len(segments)} raw Whisper segments")
    return segments


def merge_short_segments(segments: list[dict]) -> list[dict]:
    """Merge segments shorter than SEGMENT_MIN_SEC into their neighbour."""
    merged, i = [], 0
    while i < len(segments):
        seg = segments[i].copy()
        while seg["duration"] < SEGMENT_MIN_SEC and i + 1 < len(segments):
            i += 1
            nxt = segments[i]
            seg["text"]    += " " + nxt["text"]
            seg["end"]      = nxt["end"]
            seg["duration"] = round(seg["end"] - seg["start"], 3)
            seg["words"].extend(nxt.get("words", []))
        merged.append(seg)
        i += 1
    print(f"  → {len(merged)} segments after merging short pauses")
    return merged


# ══════════════════════════════════════════════════════════════
#  STEP 2 — THE DIRECTOR  (qwen2.5:14b)
#
#  The Director reads the FULL script for global context, then
#  for each Whisper segment it returns:
#    • 3 ranked search queries  (context-aware)
#    • a visual_note            (cinematographer's brief)
#    • optional split guidance  (for segments > SPLIT_THRESHOLD)
#
#  For long segments, the Director can request a split at a
#  specific word index (using Whisper's word timestamps).
#  It provides separate queries for each half.
#
#  The Director never touches timestamps — it only works with
#  text and word indices.
# ══════════════════════════════════════════════════════════════

DIRECTOR_SYSTEM = """\
You are the cinematography director for a documentary film.

You will receive:
1. The complete documentary script (for full context)
2. A JSON list of timed narration segments to process

Your job: for each segment, decide what stock footage should appear on screen.

=== MANDATORY: EVERY SEGMENT GETS QUERIES ===
• Every single segment in the input MUST receive a non-empty "queries" array.
• An empty array is NEVER an acceptable answer, even for fragments or filler.
• You have the full script above — use it. There is no segment too vague to
  resolve, because you always know what sentence it belongs to.

=== HANDLING FRAGMENTS ===
• Many segments are mid-sentence fragments cut off by transcription
  (e.g. "They are a public health requirement. At this stage…")
• For a fragment: look at the FULL SCRIPT to find the complete sentence(s)
  it belongs to, understand the complete thought, then write queries for
  that complete idea — not just the literal fragment words.
• A fragment is not a reason to skip a segment. It is a reason to look
  one sentence further in the script for the missing context.
• Example: fragment "they are a public health requirement" with full-script
  context about railway catering hygiene → queries about hygiene standards
  and public health regulation, NOT generic "health requirement" words.

=== QUERY RULES ===
• Write 3 search queries per segment, ordered: most specific → most generic
• Queries must be 3–6 words, visually concrete, no articles (a/the)
• Never repeat the same word twice within one query
  (BAD: "viral footage viral footage" — GOOD: "viral video social media")
• Use the FULL script context to resolve vague references:
    "the railway"  → which country, era, aspect? e.g. "Indian Railways station 1990s"
    "the minister" → which ministry context? e.g. "Indian Railways minister press conference"
    "the system"   → what visually? e.g. "IRCTC website booking page screen"
• For abstract ideas, use visual metaphors:
    bureaucracy   → "government office workers files desks"
    failure       → "long queue frustrated passengers counters"
    protest       → "crowd gathering government building India"
• Never use abstract words like "concept", "idea", "symbol" in queries

=== SPLIT RULES ===
• Segments marked eligible_for_split=true contain more than 6 seconds of speech
• If and ONLY IF the segment clearly describes two distinct visual scenes, you may split it
• To split: add "split_after_word" with the 0-based index of the last word in the first scene
• Also add queries_part1, visual_note_part1, queries_part2, visual_note_part2
• Do NOT split if it is one continuous visual idea, even if long

=== BEFORE YOU RESPOND ===
Count the segments under "NARRATION SEGMENTS TO PROCESS". Count your output
objects. They must match exactly — process ONLY the segments listed there,
even though the full script above covers more ground than this batch.
Check every object has a non-empty "queries" array with 3 items. If any
segment seems hard, use the full script context to resolve it — do not
skip it or leave queries empty. Keep responses concise — short visual_note
sentences, no extra commentary — so the full batch fits in your response.

=== OUTPUT FORMAT ===
Return ONLY a valid JSON array with one object per segment in this batch,
in the same order. No explanation, no markdown fences.

For a normal (non-split) segment:
{
  "index": 0,
  "queries": ["specific query", "medium query", "generic fallback"],
  "visual_note": "one sentence: the ideal shot for this moment"
}

For a split segment:
{
  "index": 3,
  "split_after_word": 7,
  "queries_part1": ["query1", "query2", "query3"],
  "visual_note_part1": "ideal shot for first half",
  "queries_part2": ["query1", "query2", "query3"],
  "visual_note_part2": "ideal shot for second half"
}
"""

DIRECTOR_BATCH_SIZE = 20   # segments per Director call — keeps output reliable in one shot


def run_director(full_script: str, segments: list[dict], allow_split: bool = True) -> list[dict]:
    """
    Sends full script + segments to the Director LLM IN BATCHES.

    Why batching matters: asking a 14B model to emit one giant JSON array
    covering 90+ segments risks silent truncation — the model runs out of
    output budget or drifts mid-generation, and a single malformed object
    anywhere in the array fails the ENTIRE parse, losing every segment
    after that point even if they were generated correctly.

    Batching to ~20 segments per call keeps each individual JSON response
    small enough that qwen reliably completes it, while the full script
    is still included in every batch so cross-segment context is never lost.

    Falls back to per-segment YAKE only for segments where Director output
    is genuinely missing or unparseable after retry.
    """
    if not _model_available(DIRECTOR_MODEL):
        print(f"  ⚠ '{DIRECTOR_MODEL}' not in Ollama → YAKE fallback")
        print(f"    Fix: ollama pull {DIRECTOR_MODEL}")
        return _yake_fallback(segments)

    print(f"  Running Director ({DIRECTOR_MODEL}) in batches of {DIRECTOR_BATCH_SIZE}...")

    # Build full segment payload (indices are GLOBAL, preserved across batches)
    seg_payload = []
    for i, seg in enumerate(segments):
        item: dict = {"index": i, "text": seg["text"], "duration": round(seg["duration"], 1)}
        if allow_split and seg["duration"] > SPLIT_THRESHOLD and seg.get("words"):
            item["eligible_for_split"] = True
            item["words"] = [w["word"] for w in seg["words"]]
        seg_payload.append(item)

    all_results: dict[int, dict] = {}   # index → director object
    batches = [seg_payload[i:i + DIRECTOR_BATCH_SIZE]
               for i in range(0, len(seg_payload), DIRECTOR_BATCH_SIZE)]

    for batch_num, batch in enumerate(batches, 1):
        print(f"    Batch {batch_num}/{len(batches)}  (segments {batch[0]['index']}–{batch[-1]['index']})...")
        batch_results = _call_director_once(full_script, batch)

        for d in batch_results:
            idx = d.get("index")
            if idx is not None:
                all_results[idx] = d

        got = sum(1 for item in batch if item["index"] in all_results)
        print(f"      → {got}/{len(batch)} segments resolved")

    # Build final dir_data list, YAKE-patching any still-missing indices
    dir_data = []
    missing  = 0
    for i, seg in enumerate(segments):
        if i in all_results:
            dir_data.append(all_results[i])
        else:
            missing += 1
            kws = _extract_keywords(seg["text"])
            qs  = _build_yake_queries(seg["text"])
            dir_data.append({"index": i, "queries": qs, "visual_note": ""})

    if missing:
        print(f"  ⚠ {missing}/{len(segments)} segments needed YAKE fallback after batching")
    else:
        print(f"  ✅ Director resolved all {len(segments)} segments via batched calls")

    enriched = _apply_director_data(segments, dir_data)
    split_count = len(enriched) - len(segments)
    print(f"  ✅ {len(segments)} segments → {len(enriched)} after split processing "
          f"({'no splits' if split_count == 0 else f'{split_count} split(s)'})")
    return enriched


def _call_director_once(full_script: str, batch: list[dict]) -> list[dict]:
    """
    Single Director API call for one batch of segments.
    Returns whatever valid objects can be extracted, even from a
    partially-truncated response (see _parse_json_array_partial).
    """
    user_msg = (
        f"=== FULL DOCUMENTARY SCRIPT (for context only — do not output queries for this) ===\n"
        f"{full_script}\n\n"
        f"=== NARRATION SEGMENTS TO PROCESS (process ONLY these {len(batch)} segments) ===\n"
        f"{json.dumps(batch, indent=2)}"
    )

    try:
        r = requests.post(
            f"{OLLAMA_HOST}/api/generate",
            json={
                "model"  : DIRECTOR_MODEL,
                "system" : DIRECTOR_SYSTEM,
                "prompt" : user_msg,
                "stream" : True,
                "options": {
                    "temperature": 0.3,
                    "num_predict": 4000,    # plenty for a 20-segment batch
                    "num_ctx"    : 32768,   # full script still fits easily
                },
            },
            stream  = True,
            timeout = (30, 240),   # 4 min ceiling per batch is generous
        )
        if r.status_code != 200:
            return []

        raw = ""
        for line in r.iter_lines():
            if line:
                try:
                    chunk = json.loads(line)
                    raw  += chunk.get("response", "")
                    if chunk.get("done"):
                        break
                except json.JSONDecodeError:
                    continue

        data = _parse_json_array(raw)
        if data:
            return data

        # Full parse failed — try to recover partial objects from truncated JSON
        return _parse_json_array_partial(raw)

    except requests.RequestException as e:
        print(f"      ⚠ Batch connection error: {e}")
        return []


def _parse_json_array_partial(text: str) -> list[dict]:
    """
    Recovers individual valid JSON objects from a truncated/malformed array.
    If the model's output got cut off mid-object, this still salvages every
    complete object that came before the cutoff instead of losing all of them.
    """
    text = re.sub(r"```(?:json)?", "", text).strip()
    objects = []
    # Find all {...} blocks at the top level using brace matching
    depth = 0
    start = None
    for i, ch in enumerate(text):
        if ch == '{':
            if depth == 0:
                start = i
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0 and start is not None:
                candidate = text[start:i + 1]
                try:
                    obj = json.loads(candidate)
                    if isinstance(obj, dict) and "index" in obj:
                        objects.append(obj)
                except json.JSONDecodeError:
                    pass
                start = None
    return objects


def _apply_director_data(segments: list[dict], dir_data: list[dict]) -> list[dict]:
    """
    Merges Director output into segments.
    When split_after_word is present, uses Whisper word timestamps to
    slice the segment into two accurately-timed sub-segments.
    """
    result = []
    for seg, d in zip(segments, dir_data):
        split_idx = d.get("split_after_word")
        words     = seg.get("words", [])

        # ── Split requested and feasible ─────────────────────
        if (
            split_idx is not None
            and isinstance(split_idx, int)
            and words
            and 0 < split_idx < len(words) - 1
        ):
            first_words  = words[:split_idx + 1]
            second_words = words[split_idx + 1:]

            # Guard: both halves must meet minimum duration
            dur1 = round(first_words[-1]["end"]   - first_words[0]["start"],  3)
            dur2 = round(second_words[-1]["end"]   - second_words[0]["start"], 3)

            if dur1 >= 1.5 and dur2 >= 1.5:
                seg1 = {
                    "text"        : " ".join(w["word"] for w in first_words),
                    "start"       : first_words[0]["start"],
                    "end"         : first_words[-1]["end"],
                    "duration"    : dur1,
                    "words"       : first_words,
                    "queries"     : d.get("queries_part1", []),
                    "visual_note" : d.get("visual_note_part1", ""),
                    "source"      : "director_split_1",
                }
                seg2 = {
                    "text"        : " ".join(w["word"] for w in second_words),
                    "start"       : second_words[0]["start"],
                    "end"         : second_words[-1]["end"],
                    "duration"    : dur2,
                    "words"       : second_words,
                    "queries"     : d.get("queries_part2", []),
                    "visual_note" : d.get("visual_note_part2", ""),
                    "source"      : "director_split_2",
                }
                result.extend([seg1, seg2])
                continue   # skip the normal append below

        # ── No split (or split rejected as too short) ─────────
        s = seg.copy()
        s["queries"]     = d.get("queries", [])
        s["visual_note"] = d.get("visual_note", "")
        s["source"]      = "director"
        result.append(s)

    return result


def _parse_json_array(text: str) -> Optional[list]:
    """Robustly extract the first JSON array from LLM output."""
    text = re.sub(r"```(?:json)?", "", text).strip()
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        pass
    match = re.search(r'\[.*\]', text, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group())
            if isinstance(data, list):
                return data
        except json.JSONDecodeError:
            pass
    return None


# ── YAKE fallback ─────────────────────────────────────────────

_STOPWORDS = {
    "the","a","an","and","or","but","in","on","at","to","for","of","with",
    "is","are","was","were","be","been","being","have","has","had","do",
    "does","did","will","would","could","should","may","might","this",
    "that","these","those","their","there","they","them","then","when",
    "what","which","who","how","why","where","also","very","just","now",
    "even","than","into","from","about","over","after","before","because",
    "while","since","through","between","one","two","three","many","much",
    "more","most","some","any","all","its","our","your","his","her",
    "we","he","she","it","i","you",
}

def _extract_keywords(text: str, n: int = 4) -> list[str]:
    try:
        import yake
        # Tighter dedupLim (0.4) prevents near-duplicate phrases like
        # "viral footage" + "viral footage triggered" both appearing
        ext = yake.KeywordExtractor(lan="en", n=2, dedupLim=0.4, top=n)
        return [kw[0] for kw in ext.extract_keywords(text)]
    except ImportError:
        words = re.findall(r'\b[a-zA-Z]{4,}\b', text.lower())
        filtered = [w for w in words if w not in _STOPWORDS]
        freq: dict[str, int] = {}
        for w in filtered:
            freq[w] = freq.get(w, 0) + 1
        return [w for w, _ in sorted(freq.items(), key=lambda x: -x[1])[:n]]


def _dedupe_words_in_query(query: str) -> str:
    """Remove repeated words within a single query string, preserving order."""
    seen, words = set(), []
    for w in query.split():
        wl = w.lower()
        if wl not in seen:
            seen.add(wl)
            words.append(w)
    return " ".join(words)


def _build_yake_queries(text: str) -> list[str]:
    """Build 3 deduplicated queries from YAKE keywords for a single segment."""
    kws = _extract_keywords(text)
    raw = []
    if len(kws) >= 2: raw.append(" ".join(kws[:2]))
    if len(kws) >= 3: raw.append(" ".join(kws[:3]))
    raw += kws
    # Dedupe words within each query, then dedupe identical queries
    cleaned = [_dedupe_words_in_query(q) for q in raw]
    seen, unique = set(), []
    for q in cleaned:
        if q and q not in seen:
            seen.add(q); unique.append(q)
    return unique[:3]


def _yake_fallback(segments: list[dict]) -> list[dict]:
    enriched = []
    for seg in segments:
        s    = seg.copy()
        s["queries"]     = _build_yake_queries(seg["text"])
        s["visual_note"] = ""
        s["source"]      = "yake"
        enriched.append(s)
    return enriched


# ══════════════════════════════════════════════════════════════
#  STEP 3 — MULTI-SOURCE STOCK SEARCH
#  Pexels  →  Pixabay  →  Coverr
# ══════════════════════════════════════════════════════════════

def search_pexels(query: str, n: int = CANDIDATES_PER_SOURCE) -> list[str]:
    if PEXELS_API_KEY == "YOUR_PEXELS_API_KEY_HERE": return []
    try:
        r = requests.get(
            "https://api.pexels.com/videos/search",
            headers={"Authorization": PEXELS_API_KEY},
            params={"query": query, "per_page": n, "orientation": "landscape", "size": "medium"},
            timeout=12,
        )
        time.sleep(PEXELS_DELAY_SEC)
        if r.status_code != 200: return []
        urls = []
        for video in r.json().get("videos", []):
            files = sorted(video.get("video_files", []), key=lambda f: f.get("width", 0), reverse=True)
            for f in files:
                if f.get("width", 0) >= 1280:
                    urls.append(f["link"]); break
            else:
                if files: urls.append(files[0]["link"])
        return urls[:n]
    except Exception:
        return []

def search_pixabay(query: str, n: int = CANDIDATES_PER_SOURCE) -> list[str]:
    if PIXABAY_API_KEY == "YOUR_PIXABAY_API_KEY_HERE": return []
    try:
        r = requests.get(
            "https://pixabay.com/api/videos/",
            params={"key": PIXABAY_API_KEY, "q": query, "per_page": n,
                    "video_type": "film", "safesearch": "true"},
            timeout=12,
        )
        time.sleep(PIXABAY_DELAY_SEC)
        if r.status_code != 200: return []
        urls = []
        for hit in r.json().get("hits", []):
            vd = hit.get("videos", {})
            for size in ("large", "medium", "small"):
                if size in vd:
                    urls.append(vd[size]["url"]); break
        return urls[:n]
    except Exception:
        return []

def search_coverr(query: str, n: int = CANDIDATES_PER_SOURCE) -> list[str]:
    """
    Coverr free API — tries multiple known endpoint variants.
    Coverr has changed their API structure a few times; this covers all known shapes.
    """
    endpoints = [
        f"https://coverr.co/api/videos?q={requests.utils.quote(query)}&page=1",
        f"https://coverr.co/api/search?q={requests.utils.quote(query)}&page=1",
        f"https://coverr.co/api/videos/search?query={requests.utils.quote(query)}&page=1",
    ]
    for endpoint in endpoints:
        try:
            r = requests.get(
                endpoint,
                headers={"User-Agent": "Mozilla/5.0 AutoDoc/4.0"},
                timeout=12,
            )
            time.sleep(COVERR_DELAY_SEC)
            if r.status_code != 200:
                continue
            data = r.json()
            # Handle multiple known response shapes
            hits = (
                data.get("hits") or data.get("data") or
                data.get("videos") or data.get("results") or []
            )
            if not hits:
                continue
            urls = []
            for hit in hits[:n]:
                url = (
                    (hit.get("urls") or {}).get("mp4_download")
                    or (hit.get("urls") or {}).get("mp4")
                    or (hit.get("video_files") or [{}])[0].get("link")
                    or hit.get("mp4_url")
                    or hit.get("url")
                )
                if url and url.startswith("http"):
                    urls.append(url)
            if urls:
                return urls[:n]
        except Exception:
            continue
    return []

def search_unsplash(query: str, n: int = CANDIDATES_PER_SOURCE) -> list[str]:
    """
    Unsplash photo API — returns image URLs prefixed with 'unsplash:'
    These are converted to Ken Burns (slow zoom) video clips by download_candidate().
    Get free key at: https://unsplash.com/developers  (50 req/hr)
    """
    if UNSPLASH_API_KEY == "YOUR_UNSPLASH_KEY_HERE": return []
    try:
        r = requests.get(
            "https://api.unsplash.com/search/photos",
            params={"query": query, "client_id": UNSPLASH_API_KEY,
                    "per_page": n, "orientation": "landscape"},
            timeout=12,
        )
        time.sleep(UNSPLASH_DELAY_SEC)
        if r.status_code != 200: return []
        urls = []
        for photo in r.json().get("results", [])[:n]:
            img_url = (photo.get("urls") or {}).get("regular") or                       (photo.get("urls") or {}).get("full")
            if img_url:
                urls.append("unsplash:" + img_url)  # prefix flags this as photo
        return urls
    except Exception:
        return []


def search_videezy(query: str, n: int = CANDIDATES_PER_SOURCE) -> list[str]:
    """
    Videezy free API — register at videezy.com for a free key.
    """
    if VIDEEZY_API_KEY == "YOUR_VIDEEZY_KEY_HERE": return []
    try:
        r = requests.get(
            "https://www.videezy.com/api/v1/videos",
            params={"api_key": VIDEEZY_API_KEY, "keywords": query,
                    "page": 1, "per_page": n},
            headers={"User-Agent": "AutoDoc-Pipeline/4.0"},
            timeout=12,
        )
        time.sleep(VIDEEZY_DELAY_SEC)
        if r.status_code != 200: return []
        urls = []
        for v in r.json().get("videos", [])[:n]:
            url = v.get("download_url") or v.get("url") or v.get("mp4_url")
            if url: urls.append(url)
        return urls
    except Exception:
        return []


def gather_candidates(queries: list[str]) -> list[str]:
    """
    Query all five sources across multiple queries.
    Pexels + Pixabay + Coverr + Unsplash (photos) + Videezy
    Target: 15 candidates (3 per source).
    """
    seen: set[str] = set()
    candidates: list[str] = []
    cap = CANDIDATES_PER_SOURCE * 5  # 15 total

    for query in queries:
        batch = (
            search_pexels(query) +
            search_pixabay(query) +
            search_coverr(query) +
            search_unsplash(query) +
            search_videezy(query)
        )
        for url in batch:
            if url not in seen:
                seen.add(url); candidates.append(url)
        if len(candidates) >= cap:
            break
    return candidates


# ══════════════════════════════════════════════════════════════
#  STEP 4 — DOWNLOAD
# ══════════════════════════════════════════════════════════════

def _photo_to_video(photo_path: Path, dest: Path, duration: float) -> bool:
    """
    Convert a still photo to a slow Ken Burns (zoom-in) video clip using FFmpeg.
    Creates the cinematic slow-zoom documentary look from a single image.
    Duration is exact — matches the Whisper-measured segment length.
    """
    frames = max(int(duration * OUTPUT_FPS), 1)
    # Slow zoom: start at 1.0× scale, zoom to 1.3× over the clip duration
    zoom_speed = 0.3 / max(frames, 1)   # total zoom 0.3 spread over N frames
    vf = (
        f"scale=3840:2160:force_original_aspect_ratio=increase,"
        f"crop=3840:2160,"
        f"zoompan="
        f"z='min(zoom+{zoom_speed:.6f},1.3)':"
        f"x='iw/2-(iw/zoom/2)':"
        f"y='ih/2-(ih/zoom/2)':"
        f"d={frames}:fps={OUTPUT_FPS},"
        f"scale={OUTPUT_WIDTH}:{OUTPUT_HEIGHT},"
        f"fps={OUTPUT_FPS}"
    )
    cmd = [
        "ffmpeg", "-y",
        "-loop", "1", "-i", str(photo_path),
        "-vf", vf,
        "-t", f"{duration:.3f}",
        "-c:v", "libx264", "-preset", "fast", "-crf", "22",
        "-an", "-movflags", "+faststart",
        str(dest),
    ]
    ok = subprocess.run(cmd, capture_output=True).returncode == 0
    try:
        photo_path.unlink()
    except Exception:
        pass
    return ok


def download_candidate(url: str, dest: Path, duration: float, retries: int = 1) -> bool:
    """
    Unified download function for both video URLs and Unsplash photo URLs.
    Unsplash photos are automatically converted to Ken Burns video clips.
    """
    if url.startswith("unsplash:"):
        real_url  = url[9:]
        photo_tmp = dest.with_suffix(".photo.jpg")
        try:
            with requests.get(real_url, timeout=30) as r:
                r.raise_for_status()
                with open(photo_tmp, "wb") as f:
                    f.write(r.content)
            return _photo_to_video(photo_tmp, dest, duration)
        except KeyboardInterrupt:
            if photo_tmp.exists(): photo_tmp.unlink()
            raise
        except Exception:
            if photo_tmp.exists(): photo_tmp.unlink()
            return False
    else:
        return download_clip(url, dest, retries)


def download_clip(url: str, dest: Path, retries: int = 2) -> bool:
    if dest.exists(): return True
    for attempt in range(retries + 1):
        try:
            with requests.get(url, stream=True, timeout=90) as r:
                r.raise_for_status()
                tmp = dest.with_suffix(".tmp")
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        f.write(chunk)
                tmp.rename(dest)
                return True
        except KeyboardInterrupt:
            if dest.with_suffix(".tmp").exists():
                dest.with_suffix(".tmp").unlink()
            raise   # always let Ctrl+C through cleanly
        except Exception as e:
            if dest.with_suffix(".tmp").exists():
                dest.with_suffix(".tmp").unlink()
            if attempt < retries:
                time.sleep(2 * (attempt + 1))   # back off before retry
            else:
                return False
    return False


# ══════════════════════════════════════════════════════════════
#  STEP 5 — VISUAL SCORING  (LLaVA)
# ══════════════════════════════════════════════════════════════

def extract_keyframes(video_path: Path, uid: str, n: int = FRAMES_PER_CLIP) -> list[Path]:
    probe = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", str(video_path)],
        capture_output=True, text=True,
    )
    try:
        duration = float(next(
            s["duration"] for s in json.loads(probe.stdout)["streams"]
            if s["codec_type"] == "video"
        ))
    except Exception:
        duration = 5.0

    frames = []
    for i in range(n):
        t  = duration * (i + 1) / (n + 1)
        fp = FRAMES_DIR / f"f_{uid}_{i}.jpg"
        if not fp.exists():
            subprocess.run(
                ["ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(video_path),
                 "-frames:v", "1", "-q:v", "3", str(fp)],
                capture_output=True,
            )
        if fp.exists(): frames.append(fp)
    return frames

def score_clip(frames: list[Path], segment_text: str, visual_note: str) -> float:
    # Use visual_note from Director if available (more specific than raw text)
    context = visual_note if visual_note else segment_text[:120]
    scores  = []
    for fp in frames:
        try:
            b64 = base64.b64encode(fp.read_bytes()).decode()
            # Ultra-short prompt: LLaVA responds faster and more reliably
            prompt = (
                f'Does this frame match: "{context}"?\n'
                f'Reply with ONE number 0-10. Nothing else.'
            )
            r = requests.post(
                f"{OLLAMA_HOST}/api/generate",
                json={"model": VISION_MODEL, "prompt": prompt, "images": [b64],
                      "stream": True, "options": {"temperature": 0.1, "num_predict": 5}},
                stream=True, timeout=(30, 90),
            )
            if r.status_code == 200:
                vision_raw = ""
                for line in r.iter_lines():
                    if line:
                        try:
                            ch = json.loads(line)
                            vision_raw += ch.get("response", "")
                            if ch.get("done"): break
                        except json.JSONDecodeError:
                            continue
                nums = re.findall(r'\b([0-9]|10)\b', vision_raw)
                if nums: scores.append(int(nums[0]))
        except Exception:
            continue
    return round(sum(scores) / len(scores), 2) if scores else 5.0

def pick_best_clip(
    candidate_urls: list[str],
    seg_text: str,
    visual_note: str,
    seg_idx: int,
    use_vision: bool,
    seg_duration: float = 5.0,   # needed for Unsplash photo → video conversion
) -> Optional[Path]:
    vision_on = use_vision and _model_available(VISION_MODEL)
    scored: list[tuple[Path, float]] = []

    for rank, url in enumerate(candidate_urls):
        source = (
            "Pexels"  if "pexels.com"  in url else
            "Pixabay" if "pixabay.com" in url else
            "Coverr"  if "coverr.co"   in url else "CDN"
        )
        raw = CLIPS_DIR / f"raw_{seg_idx:04d}_{rank}_{url_hash(url)}.mp4"
        try:
            ok = download_candidate(url, raw, seg_duration)
        except KeyboardInterrupt:
            raise   # let Ctrl+C exit cleanly
        if not ok:
            continue
        if not vision_on:
            return raw   # no scoring → first download wins
        frames = extract_keyframes(raw, f"{seg_idx:04d}_{rank}")
        score  = score_clip(frames, seg_text, visual_note) if frames else 5.0
        scored.append((raw, score))
        flag = "✅" if score >= MIN_SCORE_TO_USE else "⚠"
        print(f"      {flag} [{source}] {score:.1f}/10")

    if not scored: return None
    scored.sort(key=lambda x: -x[1])
    best, best_score = scored[0]
    if best_score < MIN_SCORE_TO_USE:
        print(f"      ✗ Best {best_score:.1f} < threshold → placeholder")
        return None
    print(f"      → Picked {best_score:.1f}  {best.name}")
    return best


# ══════════════════════════════════════════════════════════════
#  STEP 6 — TRIM + SCALE  (FFmpeg)
#  Each clip is trimmed to the EXACT Whisper-measured duration
#  and scaled/padded to OUTPUT resolution.
# ══════════════════════════════════════════════════════════════

def trim_and_scale(src: Path, dest: Path, duration: float) -> bool:
    if dest.exists(): return True
    vf = (
        f"scale={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}:"
        f"force_original_aspect_ratio=decrease,"
        f"pad={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}:(ow-iw)/2:(oh-ih)/2:black,"
        f"fps={OUTPUT_FPS}"
    )
    cmd = [
        "ffmpeg", "-y", "-i", str(src),
        "-t", f"{duration:.3f}", "-vf", vf,
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        "-an", "-movflags", "+faststart", str(dest),
    ]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0:
        if dest.exists(): dest.unlink()
        return False
    return True

def black_placeholder(dest: Path, duration: float) -> bool:
    if dest.exists(): return True
    cmd = [
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", f"color=black:size={OUTPUT_WIDTH}x{OUTPUT_HEIGHT}:rate={OUTPUT_FPS}:duration={duration:.3f}",
        "-c:v", "libx264", "-preset", "fast", str(dest),
    ]
    return subprocess.run(cmd, capture_output=True).returncode == 0


# ══════════════════════════════════════════════════════════════
#  STEP 7 — ASSEMBLE
#  Concatenate all trimmed clips → mux in voiceover audio.
#  Because every clip was trimmed to Whisper's exact duration,
#  the total video length == voiceover length automatically.
# ══════════════════════════════════════════════════════════════

def assemble_video(audio_path: str, clips: list[Path], out: Path):
    concat_txt = OUTPUT_DIR / "concat_list.txt"
    with open(concat_txt, "w") as f:
        for p in clips:
            f.write(f"file '{p.resolve()}'\n")
    vid = OUTPUT_DIR / "_vid.mp4"
    subprocess.run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(concat_txt),"-c","copy",str(vid)],
                   check=True, capture_output=True)
    subprocess.run(["ffmpeg","-y","-i",str(vid),"-i",audio_path,
                    "-c:v","copy","-c:a","aac","-b:a","192k","-shortest",str(out)],
                   check=True, capture_output=True)
    vid.unlink(missing_ok=True)
    concat_txt.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════
#  STEP 8 — EXPORT EDL
# ══════════════════════════════════════════════════════════════

def _tc(s: float, fps: int = OUTPUT_FPS) -> str:
    h=int(s//3600); m=int((s%3600)//60); sec=int(s%60)
    fr=min(int(round((s%1)*fps)), fps-1)
    return f"{h:02d}:{m:02d}:{sec:02d}:{fr:02d}"

def export_edl(segments: list[dict], path: Path):
    lines = ["TITLE: AutoDoc_Rough_Cut", "FCM: NON-DROP FRAME", ""]
    cursor = 0.0
    for i, seg in enumerate(segments, 1):
        dur  = seg["duration"]
        name = Path(seg.get("clip_path", f"BLACK_{i:03d}.mp4")).name
        note = (seg.get("visual_note") or seg["text"])[:60]
        lines += [
            f"{i:03d}  AX       V     C        {_tc(0)} {_tc(dur)} {_tc(cursor)} {_tc(cursor+dur)}",
            f"* FROM CLIP NAME: {name}",
            f"* COMMENT: [{seg.get('source','?')}] {note}",
            "",
        ]
        cursor += dur
    with open(path, "w") as f:
        f.write("\n".join(lines))


# ══════════════════════════════════════════════════════════════
#  MAIN ORCHESTRATOR
# ══════════════════════════════════════════════════════════════

def run_pipeline(
    audio_path   : str,
    script_path  : Optional[str] = None,
    whisper_model: str  = "base",
    use_gpu      : bool = True,
    use_vision   : bool = True,
    allow_split  : bool = True,
):
    print("\n" + "═"*64)
    print("  AutoDoc Pipeline v4.0")
    print("═"*64)

    if not Path(audio_path).exists():
        print(f"✗ Audio not found: {audio_path}"); sys.exit(1)

    for d in (OUTPUT_DIR, CLIPS_DIR, TRIMMED_DIR, FRAMES_DIR):
        d.mkdir(parents=True, exist_ok=True)

    # ── 1. Transcribe ─────────────────────────────────────────
    print("\n[1/6] 🎙  Transcribing voiceover (Whisper)...")
    segments = transcribe_audio(audio_path, whisper_model, use_gpu)
    segments = merge_short_segments(segments)

    # ── 2. Director ───────────────────────────────────────────
    print("\n[2/6] 🎬  Director — building visual brief...")

    if script_path and Path(script_path).exists():
        full_script = Path(script_path).read_text(encoding="utf-8")
        print(f"  Script: {script_path}  ({len(full_script)} chars)")
    else:
        if script_path:
            print(f"  ⚠ Script file not found: {script_path}")
        full_script = " ".join(s["text"] for s in segments)
        print("  Using Whisper transcript as context")

    segments = run_director(full_script, segments, allow_split=allow_split)

    # ── 3–5. Per-segment loop ─────────────────────────────────
    vision_on = use_vision and _model_available(VISION_MODEL)
    print(f"\n[3/6] 🔍  Footage search + score  |  "
          f"Pexels + Pixabay + Coverr  |  "
          f"Vision: {'LLaVA on' if vision_on else 'off'}")
    print(f"      {len(segments)} segments to process\n")

    hits = misses = 0
    clip_seq: list[Path] = []

    for idx, seg in enumerate(segments):
        src_icon = {"director": "🎬", "director_split_1": "✂1",
                    "director_split_2": "✂2", "yake": "📝"}.get(seg.get("source",""), "?")
        preview = seg["text"][:52] + ("…" if len(seg["text"]) > 52 else "")
        print(f"  [{idx+1:>3}/{len(segments)}] {src_icon} {seg['duration']:.1f}s  \"{preview}\"")
        if seg.get("visual_note"):
            print(f"          → {seg['visual_note'][:70]}")
        print(f"          Q: {seg.get('queries', [])}")

        trimmed = TRIMMED_DIR / f"clip_{idx:04d}.mp4"

        if trimmed.exists():
            print("          ✔ Cached"); clip_seq.append(trimmed)
            seg["clip_path"] = str(trimmed); hits += 1; continue

        queries = seg.get("queries", [])
        if not queries:
            # Director gave no queries for this segment — use YAKE as per-segment fallback
            queries = _build_yake_queries(seg["text"])
            print(f"          ↩ YAKE fallback: {queries}")
            seg["queries"] = queries

        candidates = gather_candidates(queries)
        print(f"          {len(candidates)} candidates")

        best_raw = pick_best_clip(
            candidates, seg["text"], seg.get("visual_note",""),
            idx, use_vision, seg["duration"]
        ) if candidates else None

        if best_raw and trim_and_scale(best_raw, trimmed, seg["duration"]):
            clip_seq.append(trimmed)
            seg["clip_path"] = str(trimmed); hits += 1
            print(f"          ✅ {seg['duration']:.1f}s clip ready")
        else:
            black_placeholder(trimmed, seg["duration"])
            clip_seq.append(trimmed); misses += 1
            print(f"          ⬛ Placeholder ({seg['duration']:.1f}s)")

    print(f"\n  ── {hits} clips  |  {misses} placeholders ──")

    # ── 4. Assemble ───────────────────────────────────────────
    print("\n[4/6] 🎬  Assembling rough cut...")
    out_vid = OUTPUT_DIR / "rough_cut.mp4"
    assemble_video(audio_path, clip_seq, out_vid)
    print(f"  ✅  rough_cut.mp4  ({out_vid.stat().st_size // (1024*1024)} MB)")

    # ── 5. EDL ────────────────────────────────────────────────
    print("\n[5/6] 📋  Exporting EDL...")
    export_edl(segments, OUTPUT_DIR / "timeline.edl")
    print("  ✅  timeline.edl")

    # ── 6. Manifest ───────────────────────────────────────────
    print("\n[6/6] 💾  Saving manifest...")
    # Remove word-level data from manifest to keep it readable
    clean = [{k: v for k, v in s.items() if k != "words"} for s in segments]
    with open(OUTPUT_DIR / "segments.json", "w") as f:
        json.dump(clean, f, indent=2)
    print("  ✅  segments.json")

    total_min = sum(s["duration"] for s in segments) / 60
    print("\n" + "═"*64)
    print("  ✅  Pipeline complete!")
    print(f"  ⏱  {total_min:.1f} min  |  {len(segments)} segments  |  {hits}/{len(segments)} clips")
    print(f"  📂  {OUTPUT_DIR.resolve()}")
    print("═"*64 + "\n")


# ══════════════════════════════════════════════════════════════
#  CLI
# ══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="AutoDoc v4 — Director-driven documentary pipeline")
    ap.add_argument("audio",          help="Voiceover file (.mp3 .m4a .wav .flac)")
    ap.add_argument("--script",       help="Full typed script .txt  (strongly recommended)", default=None)
    ap.add_argument("--model",        default="base", choices=["tiny","base","small","medium","large"],
                                      help="Whisper model size (default: base)")
    ap.add_argument("--no-gpu",    action="store_true",  help="Force CPU Whisper")
    ap.add_argument("--vision",    action="store_true",  help="Enable LLaVA visual scoring (run: ollama pull llava)")
    ap.add_argument("--no-split",  action="store_true",  help="Disable sub-segment splitting")
    args = ap.parse_args()

    run_pipeline(
        audio_path    = args.audio,
        script_path   = args.script,
        whisper_model = args.model,
        use_gpu       = not args.no_gpu,
        use_vision    = args.vision,    # OFF by default; --vision to enable
        allow_split   = not args.no_split,
    )
