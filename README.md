# Cinematix

**Cinematix** turns a voiceover recording (or a standalone `.txt` script) into a synced documentary rough cut (`rough_cut.mp4`), an NLE-ready edit decision list (`timeline.edl` for Premiere Pro / DaVinci Resolve), and a structured shot manifest (`segments.json`).

## How It Works

1. **Transcribe (Whisper) or Segment Script** — Analyzes the voiceover audio waveform locally for millisecond-accurate timestamps, or in `.txt`-only mode splits the script into clauses and estimates shot durations from reading pace (`--wpm`, default `150`).
2. **Direct (Ollama LLM)** — Reads the full script for global context and generates 3 ranked visual search queries, a shot note, and optional word-level split points for long segments. *(Explicit `--yake-fallback` flag available if Ollama is unavailable.)*
3. **Search & Download** — Queries Pexels, Pixabay, and Coverr for landscape HD clips, caching downloads by URL hash and avoiding clip repetition across segments.
4. **Score (LLaVA via Ollama)** — Extracts keyframes and scores visual relevance (`0–10`) against each segment's narration and shot note *(optional via `--no-vision`)*.
5. **Trim, Normalize & Assemble (FFmpeg)** — Loops or trims clips to exact segment durations, normalizes resolution/FPS/pixel format (`1920x1080`, `24fps`, `yuv420p`), generates black placeholders where no suitable footage was found, and muxes the voiceover when audio is provided (or writes a silent video in `.txt`-only mode).
6. **Export EDL & Manifest** — Produces `timeline.edl` and `segments.json`.

---

## Interfaces

Cinematix provides three ways to run the exact same core pipeline ([pipeline_v4.0.py](pipeline_v4.0.py)):

1. **Web GUI** (`web/server.py`) — Browser-based UI with drag-and-drop upload, live SSE logs & progress bar, in-browser rough-cut video preview, shot breakdown inspector, and Settings modal.
2. **Desktop GUI** (`gui/app.py`) — PyQt6 hardware-accelerated desktop application.
3. **CLI** (`pipeline_v4.0.py`) — Scriptable command-line runner.

---

## Setup

### 1. System Prerequisites

- **Python 3.10+**
- **FFmpeg & FFprobe** on `PATH`:
  - Windows: `winget install ffmpeg`
  - macOS: `brew install ffmpeg`
  - Linux: `sudo apt install ffmpeg`
- **Ollama** *(for Director & LLaVA Vision scoring)*: https://ollama.com/download
  ```bash
  ollama pull qwen2.5:14b
  ollama pull llava
  ```

### 2. Python Dependencies

```bash
pip install -r requirements.txt
```

For GPU-accelerated Whisper, install PyTorch matching your CUDA version (see [requirements.txt](requirements.txt)).

### 3. API Keys & Configuration

Copy `.env.example` to `.env` and add your free stock footage API keys:

```bash
cp .env.example .env
```

- **Pexels**: https://www.pexels.com/api/
- **Pixabay**: https://pixabay.com/api/docs/

You can also configure keys and Ollama models directly from the **Settings** dialog in either the Web GUI or Desktop GUI.

---

## Usage

### Web GUI (Recommended)

```bash
python -m web.server
```

This starts the local server at `http://127.0.0.1:8000` and opens it in your browser.
Options: `--host 0.0.0.0 --port 8000 --no-browser`

### Desktop GUI (PyQt6)

```bash
python gui/app.py
```

### Command Line

```bash
# Full run (Whisper + Director + Stock Search + LLaVA Vision)
python pipeline_v4.0.py voiceover.wav --script script.txt

# Faster run without LLaVA vision scoring
python pipeline_v4.0.py voiceover.wav --script script.txt --no-vision

# CPU transcription + YAKE keyword fallback (no GPU / no Ollama required)
python pipeline_v4.0.py voiceover.wav --no-gpu --no-vision --yake-fallback

# Text-only silent video (no audio / Whisper required; timed at 150 WPM by default)
python pipeline_v4.0.py --script script.txt --text-only
python pipeline_v4.0.py script.txt --wpm 140 --min-segment 4.0

# Custom output directory, Whisper model, and language
python pipeline_v4.0.py voiceover.mp3 --script script.txt --model small --language auto --output ./my_doc
```

---

## Outputs

```text
output/<project>/
├── rough_cut.mp4       # Synced video draft with voiceover audio
├── timeline.edl        # Import into Premiere Pro or DaVinci Resolve
├── segments.json       # Segment timestamps, narration, shot notes, and clip paths
├── clips_raw/          # Cached downloaded stock clips (by URL hash)
├── clips_trimmed/      # Normalized segment clips + cache metadata
└── frames/             # Extracted keyframes used for LLaVA scoring
```

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```

---

## Project Structure

- `pipeline_v4.0.py` — Main pipeline orchestrator and CLI
- `web/` — FastAPI backend and browser frontend
- `gui/` — PyQt6 desktop application
- `archive/` — Legacy experimental pipeline scripts (`pipeline.py`, `pipeline_exp.py`) kept for reference
- `tests/` — Unit tests

## License

MIT — see [LICENSE](LICENSE).
