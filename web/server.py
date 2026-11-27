#!/usr/bin/env python3
"""
Cinematix Web GUI — FastAPI Server
===================================
Browser-based interface for Cinematix Pipeline v4.0.

Run:
    python web/server.py
    python -m web.server --port 8000 --no-browser
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import queue
import re
import shutil
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

WEB_DIR = Path(__file__).parent.resolve()
STATIC_DIR = WEB_DIR / "static"
PROJECT_ROOT = WEB_DIR.parent.resolve()
PIPELINE_PATH = PROJECT_ROOT / "pipeline_v4.0.py"
ENV_FILE = PROJECT_ROOT / ".env"
PROJECTS_JSON = PROJECT_ROOT / "gui" / "projects.json"

ALLOWED_AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".flac", ".ogg"}
ALLOWED_SCRIPT_EXTS = {".txt"}
ALLOWED_DOWNLOADS = {"rough_cut.mp4", "timeline.edl", "segments.json"}

_PROJECTS_LOCK = threading.Lock()
_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict] = {}


def load_pipeline_module():
    spec = importlib.util.spec_from_file_location("cinematix_pipeline", str(PIPELINE_PATH))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sanitize_slug(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", name.strip()).strip("._-")
    return cleaned or f"project_{int(time.time())}"


def _read_projects() -> list[dict]:
    with _PROJECTS_LOCK:
        if not PROJECTS_JSON.exists():
            return []
        try:
            data = json.loads(PROJECTS_JSON.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []


def _write_projects(projects: list[dict]) -> None:
    with _PROJECTS_LOCK:
        PROJECTS_JSON.parent.mkdir(parents=True, exist_ok=True)
        PROJECTS_JSON.write_text(json.dumps(projects, indent=2), encoding="utf-8")


def _add_project(name: str, output_dir: str, audio: str, script: str) -> dict:
    p = {
        "id": str(int(time.time() * 1000)),
        "name": name,
        "output_dir": output_dir,
        "audio": audio,
        "script": script,
        "status": "running",
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "duration": None,
        "segments": None,
        "hits": None,
    }
    projects = _read_projects()
    projects.insert(0, p)
    _write_projects(projects)
    return p


def _update_project(pid: str, **kwargs) -> None:
    projects = _read_projects()
    for p in projects:
        if p.get("id") == pid:
            p.update(kwargs)
    _write_projects(projects)


def _get_project(pid: str) -> dict:
    for p in _read_projects():
        if p.get("id") == pid:
            return p
    raise HTTPException(status_code=404, detail="Project not found.")


class SettingsPayload(BaseModel):
    pexels_api_key: Optional[str] = None
    pixabay_api_key: Optional[str] = None
    clear_pexels_key: bool = False
    clear_pixabay_key: bool = False
    ollama_host: Optional[str] = None
    director_model: Optional[str] = None
    vision_model: Optional[str] = None


app = FastAPI(title="Cinematix Web GUI", version="4.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
def index():
    html_path = STATIC_DIR / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/api/health")
def api_health():
    mod = load_pipeline_module()
    return mod.check_environment()


@app.get("/api/settings")
def api_get_settings():
    mod = load_pipeline_module()
    mod.reload_config()
    return {
        "has_pexels_key": bool(mod.PEXELS_API_KEY),
        "has_pixabay_key": bool(mod.PIXABAY_API_KEY),
        "ollama_host": mod.OLLAMA_HOST,
        "director_model": mod.DIRECTOR_MODEL,
        "vision_model": mod.VISION_MODEL,
        "output_width": mod.OUTPUT_WIDTH,
        "output_height": mod.OUTPUT_HEIGHT,
        "output_fps": mod.OUTPUT_FPS,
    }


@app.post("/api/settings")
def api_save_settings(payload: SettingsPayload):
    existing: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                existing[k.strip()] = v.strip()

    if payload.clear_pexels_key:
        existing["PEXELS_API_KEY"] = ""
    elif payload.pexels_api_key is not None and payload.pexels_api_key.strip():
        existing["PEXELS_API_KEY"] = payload.pexels_api_key.strip()

    if payload.clear_pixabay_key:
        existing["PIXABAY_API_KEY"] = ""
    elif payload.pixabay_api_key is not None and payload.pixabay_api_key.strip():
        existing["PIXABAY_API_KEY"] = payload.pixabay_api_key.strip()

    if payload.ollama_host is not None and payload.ollama_host.strip():
        existing["OLLAMA_HOST"] = payload.ollama_host.strip()
    if payload.director_model is not None and payload.director_model.strip():
        existing["DIRECTOR_MODEL"] = payload.director_model.strip()
    if payload.vision_model is not None and payload.vision_model.strip():
        existing["VISION_MODEL"] = payload.vision_model.strip()

    ENV_FILE.write_text("\n".join(f"{k}={v}" for k, v in existing.items()) + "\n", encoding="utf-8")
    mod = load_pipeline_module()
    mod.reload_config()
    return {"ok": True}


@app.get("/api/projects")
def api_list_projects():
    items = []
    for p in _read_projects():
        od = Path(p.get("output_dir", ""))
        item = dict(p)
        item["has_video"] = (od / "rough_cut.mp4").exists()
        item["has_edl"] = (od / "timeline.edl").exists()
        item["has_manifest"] = (od / "segments.json").exists()
        items.append(item)
    return {"projects": items}


@app.delete("/api/projects/{pid}")
def api_delete_project(pid: str):
    proj = _get_project(pid)
    od = Path(proj.get("output_dir", ""))
    if od.exists():
        shutil.rmtree(od, ignore_errors=True)
    projects = [p for p in _read_projects() if p.get("id") != pid]
    _write_projects(projects)
    return {"ok": True}


@app.get("/api/projects/{pid}/video")
def api_project_video(pid: str):
    proj = _get_project(pid)
    vid = Path(proj["output_dir"]) / "rough_cut.mp4"
    if not vid.exists():
        raise HTTPException(status_code=404, detail="rough_cut.mp4 not found.")
    return FileResponse(str(vid), media_type="video/mp4", filename=f"{_sanitize_slug(proj['name'])}_rough_cut.mp4")


@app.get("/api/projects/{pid}/download/{filename}")
def api_project_download(pid: str, filename: str):
    if filename not in ALLOWED_DOWNLOADS:
        raise HTTPException(status_code=400, detail="Unsupported file download.")
    proj = _get_project(pid)
    target = Path(proj["output_dir"]) / filename
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"{filename} not found.")
    return FileResponse(str(target), filename=f"{_sanitize_slug(proj['name'])}_{filename}")


@app.get("/api/projects/{pid}/segments")
def api_project_segments(pid: str):
    proj = _get_project(pid)
    seg_file = Path(proj["output_dir"]) / "segments.json"
    if not seg_file.exists():
        raise HTTPException(status_code=404, detail="segments.json not found.")
    return {"segments": json.loads(seg_file.read_text(encoding="utf-8"))}


@app.post("/api/jobs")
async def api_create_job(
    audio: UploadFile = File(...),
    script: Optional[UploadFile] = File(default=None),
    project_name: str = Form(default=""),
    whisper_model: str = Form(default="base"),
    language: str = Form(default="en"),
    use_gpu: bool = Form(default=True),
    use_vision: bool = Form(default=True),
    allow_split: bool = Form(default=True),
    allow_yake_fallback: bool = Form(default=False),
):
    audio_name = Path(audio.filename or "voiceover.wav").name
    audio_ext = Path(audio_name).suffix.lower()
    if audio_ext not in ALLOWED_AUDIO_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported audio type '{audio_ext}'. Allowed: {', '.join(sorted(ALLOWED_AUDIO_EXTS))}",
        )

    raw_name = project_name.strip() or Path(audio_name).stem
    slug = _sanitize_slug(raw_name)
    out_dir = (PROJECT_ROOT / "output" / slug).resolve()
    if out_dir.exists():
        out_dir = (PROJECT_ROOT / "output" / f"{slug}_{int(time.time())}").resolve()
    inputs_dir = out_dir / "_inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    audio_dest = inputs_dir / audio_name
    with open(audio_dest, "wb") as f:
        shutil.copyfileobj(audio.file, f)

    script_dest: Optional[Path] = None
    if script is not None and script.filename:
        script_name = Path(script.filename).name
        script_ext = Path(script_name).suffix.lower()
        if script_ext not in ALLOWED_SCRIPT_EXTS:
            raise HTTPException(status_code=400, detail="Script must be a .txt file.")
        script_dest = inputs_dir / script_name
        with open(script_dest, "wb") as f:
            shutil.copyfileobj(script.file, f)

    proj = _add_project(
        name=raw_name,
        output_dir=str(out_dir),
        audio=str(audio_dest),
        script=str(script_dest) if script_dest else "",
    )
    job_id = uuid.uuid4().hex
    cancel_event = threading.Event()
    ev_queue: queue.Queue = queue.Queue()
    history: list[dict] = []

    def push(event_type: str, data: dict) -> None:
        item = {"event": event_type, "data": data}
        history.append(item)
        ev_queue.put(item)

    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "id": job_id,
            "project_id": proj["id"],
            "cancel_event": cancel_event,
            "queue": ev_queue,
            "history": history,
            "done": False,
        }

    def runner() -> None:
        def log_cb(msg: str, level: str = "info") -> None:
            if msg.strip():
                push("log", {"text": msg.rstrip(), "level": level})

        def progress_cb(step: str, detail: str) -> None:
            if step == "segment":
                parts = detail.split(":")
                if len(parts) == 2:
                    push("segment", {"current": int(parts[0]), "total": int(parts[1])})
            elif step != "done":
                push("step", {"step": step})

        try:
            mod = load_pipeline_module()
            result = mod.run_pipeline(
                audio_path=str(audio_dest),
                script_path=str(script_dest) if script_dest else None,
                whisper_model=whisper_model,
                language=language,
                use_gpu=use_gpu,
                use_vision=use_vision,
                allow_split=allow_split,
                allow_yake_fallback=allow_yake_fallback,
                output_dir=str(out_dir),
                progress_callback=progress_cb,
                log_callback=log_cb,
                cancel_event=cancel_event,
            )
            _update_project(
                proj["id"],
                status="done",
                duration=result.get("total_min"),
                segments=result.get("segments"),
                hits=result.get("hits"),
            )
            push("step", {"step": "done"})
            push("done", {"project_id": proj["id"], **result})
        except Exception as exc:
            _update_project(proj["id"], status="failed")
            if type(exc).__name__ == "PipelineCancelledError" or cancel_event.is_set():
                push("log", {"text": "⚠ Pipeline cancelled by user.", "level": "warn"})
                push("cancelled", {"project_id": proj["id"]})
            else:
                push("log", {"text": f"✗ {exc}", "level": "error"})
                push("error", {"project_id": proj["id"], "message": str(exc)})
        finally:
            with _JOBS_LOCK:
                if job_id in _JOBS:
                    _JOBS[job_id]["done"] = True
            ev_queue.put(None)

    threading.Thread(target=runner, daemon=True).start()
    return {"job_id": job_id, "project_id": proj["id"]}


@app.get("/api/jobs/{job_id}/events")
def api_job_events(job_id: str):
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    def event_stream():
        # Replay existing history first, then tail the live queue
        sent = 0
        while True:
            history = job["history"]
            while sent < len(history):
                item = history[sent]
                sent += 1
                yield f"event: {item['event']}\ndata: {json.dumps(item['data'])}\n\n"
                if item["event"] in ("done", "error", "cancelled"):
                    return
            try:
                nxt = job["queue"].get(timeout=0.5)
                if nxt is None:
                    return
            except queue.Empty:
                if job["done"] and sent >= len(job["history"]):
                    return
                yield ": keepalive\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.post("/api/jobs/{job_id}/cancel")
def api_cancel_job(job_id: str):
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    job["cancel_event"].set()
    return {"ok": True}


def main() -> None:
    import uvicorn

    ap = argparse.ArgumentParser(description="Cinematix Web GUI Server")
    ap.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8000, help="Port (default: 8000)")
    ap.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    args = ap.parse_args()

    url = f"http://{args.host}:{args.port}"
    print(f"Starting Cinematix Web GUI at {url}")
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
