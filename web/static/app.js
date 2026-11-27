(() => {
  const $ = (id) => document.getElementById(id);

  // Views
  const viewCompose = $("view-compose");
  const viewRunning = $("view-running");
  const viewDone = $("view-done");

  function showView(target) {
    for (const v of [viewCompose, viewRunning, viewDone]) {
      const active = v === target;
      v.hidden = !active;
      v.classList.toggle("active", active);
    }
  }

  // ── Projects Drawer (Navigation Drawer pattern) ───────────────────────────
  const drawer = $("projects-drawer");
  const openDrawerBtn = $("drawer-open");
  const closeDrawerBtn = $("drawer-close");
  const scroller = drawer.querySelector(".Drawer-scroller");
  const sheet = drawer.querySelector(".Drawer-sheet");

  if (!CSS.supports("animation-timeline: scroll()")) {
    scroller.addEventListener("scroll", () => {
      const ratio = 1 - scroller.scrollLeft / Math.max(sheet.offsetWidth, 1);
      drawer.style.setProperty("--drawer-backdrop", String(Math.max(0, Math.min(1, ratio))));
    });
  }

  async function openDrawer() {
    await refreshProjects();
    drawer.showModal();
    if (!CSS.supports("scroll-initial-target", "nearest")) {
      scroller.scrollTo({ left: scroller.offsetWidth, behavior: "instant" });
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    }
    scroller.scrollTo({ left: 0, behavior: "auto" });
  }

  function closeDrawer() {
    scroller.scrollTo({ left: scroller.offsetWidth, behavior: "auto" });
  }

  const visibleThreshold = 1 / Math.max(window.innerWidth, 1);
  const drawerObserver = new IntersectionObserver(
    (entries) => {
      const entry = entries.at(-1);
      if (!entry) return;
      if (entry.intersectionRatio < visibleThreshold && drawer.open) {
        drawer.close();
        openDrawerBtn.setAttribute("aria-expanded", "false");
      } else if (entry.intersectionRatio === 1) {
        openDrawerBtn.setAttribute("aria-expanded", "true");
      }
    },
    { root: drawer, threshold: [visibleThreshold, 1] }
  );
  drawerObserver.observe(sheet);

  openDrawerBtn.addEventListener("click", openDrawer);
  closeDrawerBtn.addEventListener("click", closeDrawer);
  drawer.addEventListener("click", (e) => {
    if (!sheet.contains(e.target)) closeDrawer();
  });
  drawer.addEventListener("cancel", (e) => {
    if (e.cancelable) {
      e.preventDefault();
      closeDrawer();
    }
  });

  // ── Settings Dialog ───────────────────────────────────────────────────────
  const settingsDialog = $("settings-dialog");
  const settingsForm = $("settings-form");
  const settingsStatus = $("settings-status");

  if (!("closedBy" in HTMLDialogElement.prototype)) {
    const outside = (e, dlg) => {
      const r = dlg.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    let pressedOutside = false;
    settingsDialog.addEventListener("pointerdown", (e) => { pressedOutside = outside(e, settingsDialog); });
    settingsDialog.addEventListener("pointerup", (e) => {
      if (pressedOutside && outside(e, settingsDialog)) settingsDialog.close();
    });
  }

  async function openSettings() {
    settingsStatus.textContent = "";
    const res = await fetch("/api/settings");
    const data = await res.json();
    $("set-pexels").value = "";
    $("set-pixabay").value = "";
    $("pexels-badge").textContent = data.has_pexels_key ? "configured" : "missing";
    $("pexels-badge").className = `badge ${data.has_pexels_key ? "ok" : "missing"}`;
    $("pixabay-badge").textContent = data.has_pixabay_key ? "configured" : "missing";
    $("pixabay-badge").className = `badge ${data.has_pixabay_key ? "ok" : "missing"}`;
    $("set-ollama").value = data.ollama_host || "";
    $("set-director").value = data.director_model || "";
    $("set-vision").value = data.vision_model || "";
    settingsDialog.showModal();
  }

  $("open-settings-btn").addEventListener("click", openSettings);
  $("settings-close").addEventListener("click", () => settingsDialog.close());
  $("settings-cancel").addEventListener("click", () => settingsDialog.close());

  settingsForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    settingsStatus.textContent = "Saving…";
    const res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        pexels_api_key: $("set-pexels").value,
        pixabay_api_key: $("set-pixabay").value,
        ollama_host: $("set-ollama").value,
        director_model: $("set-director").value,
        vision_model: $("set-vision").value,
      }),
    });
    if (res.ok) {
      await refreshHealth();
      settingsDialog.close();
    } else {
      settingsStatus.textContent = "Failed to save settings.";
    }
  });

  // ── Health Pills ──────────────────────────────────────────────────────────
  async function refreshHealth() {
    try {
      const res = await fetch("/api/health");
      const h = await res.json();
      const setPill = (id, ok, label) => {
        const el = $(id);
        el.textContent = label;
        el.className = `pill ${ok ? "ok" : "err"}`;
      };
      setPill("pill-ffmpeg", h.ffmpeg && h.ffprobe, h.ffmpeg ? "FFmpeg ✓" : "FFmpeg missing");
      setPill("pill-ollama", h.ollama_reachable, h.director_ready ? "Ollama ✓" : (h.ollama_reachable ? "Ollama (pull model)" : "Ollama offline"));
      setPill("pill-keys", h.has_pexels_key || h.has_pixabay_key, (h.has_pexels_key || h.has_pixabay_key) ? "Stock Keys ✓" : "No Stock Keys");
    } catch {
      // Ignore transient load error
    }
  }

  // ── Drop Zones ────────────────────────────────────────────────────────────
  let selectedAudio = null;
  let selectedScript = null;

  function wireDropZone(zoneId, inputId, browseId, labelId, allowedExts, onFile) {
    const zone = $(zoneId);
    const input = $(inputId);
    const browse = $(browseId);
    const label = $(labelId);

    const handleFile = (file) => {
      if (!file) return;
      const ext = "." + file.name.split(".").pop().toLowerCase();
      if (!allowedExts.includes(ext)) {
        alert(`Expected ${allowedExts.join(", ")}, got ${ext}`);
        return;
      }
      label.textContent = file.name;
      zone.classList.add("has-file");
      onFile(file);
    };

    browse.addEventListener("click", (e) => { e.stopPropagation(); input.click(); });
    zone.addEventListener("click", () => input.click());
    zone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); }
    });
    input.addEventListener("change", () => handleFile(input.files[0]));

    zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("dragover"); });
    zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
    zone.addEventListener("drop", (e) => {
      e.preventDefault();
      zone.classList.remove("dragover");
      if (e.dataTransfer.files.length) handleFile(e.dataTransfer.files[0]);
    });
  }

  const composeBtn = $("compose-btn");
  wireDropZone("script-drop", "script-input", "script-browse", "script-file-label", [".txt"], (f) => {
    selectedScript = f;
  });
  wireDropZone("audio-drop", "audio-input", "audio-browse", "audio-file-label", [".mp3", ".m4a", ".wav", ".flac", ".ogg"], (f) => {
    selectedAudio = f;
    if (!$("project-name").value.trim()) {
      $("project-name").value = f.name.replace(/\.[^.]+$/, "");
    }
    composeBtn.disabled = false;
    composeBtn.textContent = "⚡ COMPOSE";
  });

  // ── Pipeline Execution & SSE ──────────────────────────────────────────────
  let activeJobId = null;
  let activeEventSource = null;

  const STEP_ORDER = ["transcribe", "director", "footage", "assemble", "edl", "manifest", "done"];
  const STEP_LABELS = {
    transcribe: "Transcribing audio…",
    director: "Director — building visual brief…",
    footage: "Searching & scoring footage…",
    assemble: "Assembling rough cut…",
    edl: "Exporting EDL…",
    manifest: "Saving manifest…",
    done: "Complete!",
  };

  function setStepUI(step) {
    const idx = STEP_ORDER.indexOf(step);
    document.querySelectorAll("#step-track .step-item").forEach((el, i) => {
      el.classList.toggle("done", i < idx || step === "done");
      el.classList.toggle("active", i === idx && step !== "done");
    });
    $("run-status").textContent = STEP_LABELS[step] || step;
  }

  function appendLog(text, level = "info") {
    const log = $("live-log");
    const span = document.createElement("span");
    span.className = `log-${level}`;
    span.textContent = text + "\n";
    log.appendChild(span);
    log.scrollTop = log.scrollHeight;
  }

  $("compose-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!selectedAudio) return;

    const fd = new FormData();
    fd.append("audio", selectedAudio);
    if (selectedScript) fd.append("script", selectedScript);
    fd.append("project_name", $("project-name").value.trim());
    fd.append("whisper_model", document.querySelector('input[name="whisper_model"]:checked').value);
    fd.append("language", $("lang-select").value);
    fd.append("use_gpu", $("opt-gpu").checked);
    fd.append("use_vision", $("opt-vision").checked);
    fd.append("allow_split", $("opt-split").checked);
    fd.append("allow_yake_fallback", $("opt-yake").checked);

    $("live-log").textContent = "";
    $("run-segment").textContent = "";
    $("seg-progress").removeAttribute("value");
    $("cancel-btn").disabled = false;
    $("cancel-btn").textContent = "✕ Cancel";
    setStepUI("transcribe");
    showView(viewRunning);

    const res = await fetch("/api/jobs", { method: "POST", body: fd });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Failed to start job" }));
      alert(err.detail || "Failed to start job");
      showView(viewCompose);
      return;
    }

    const { job_id } = await res.json();
    activeJobId = job_id;
    activeEventSource = new EventSource(`/api/jobs/${job_id}/events`);

    activeEventSource.addEventListener("log", (ev) => {
      const d = JSON.parse(ev.data);
      appendLog(d.text, d.level);
    });
    activeEventSource.addEventListener("step", (ev) => {
      const d = JSON.parse(ev.data);
      setStepUI(d.step);
    });
    activeEventSource.addEventListener("segment", (ev) => {
      const d = JSON.parse(ev.data);
      $("run-segment").textContent = `Segment ${d.current} / ${d.total}`;
      const prog = $("seg-progress");
      prog.max = d.total;
      prog.value = d.current;
    });
    activeEventSource.addEventListener("done", async (ev) => {
      activeEventSource.close();
      activeJobId = null;
      const d = JSON.parse(ev.data);
      await loadProjectView(d.project_id, d);
    });
    activeEventSource.addEventListener("cancelled", () => {
      activeEventSource.close();
      activeJobId = null;
      showView(viewCompose);
    });
    activeEventSource.addEventListener("error", (ev) => {
      if (ev.data) {
        const d = JSON.parse(ev.data);
        activeEventSource.close();
        activeJobId = null;
        alert(`Pipeline Error:\n\n${d.message}`);
        showView(viewCompose);
      }
    });
  });

  $("cancel-btn").addEventListener("click", async () => {
    if (!activeJobId) return;
    $("cancel-btn").disabled = true;
    $("cancel-btn").textContent = "Cancelling…";
    await fetch(`/api/jobs/${activeJobId}/cancel`, { method: "POST" });
  });

  // ── Done / Project Preview ────────────────────────────────────────────────
  async function loadProjectView(projectId, summary = null) {
    $("dl-video").href = `/api/projects/${projectId}/download/rough_cut.mp4`;
    $("dl-edl").href = `/api/projects/${projectId}/download/timeline.edl`;
    $("dl-manifest").href = `/api/projects/${projectId}/download/segments.json`;
    $("preview-video").src = `/api/projects/${projectId}/video`;

    if (summary) {
      $("done-title").textContent = "Pipeline Complete!";
      $("done-summary").textContent = `${summary.total_min.toFixed(1)} min · ${summary.segments} segments · ${summary.hits}/${summary.segments} clips`;
    } else {
      $("done-title").textContent = "Project Preview";
      $("done-summary").textContent = "";
    }

    const list = $("segments-list");
    list.innerHTML = `<p class="muted">Loading segments…</p>`;
    try {
      const res = await fetch(`/api/projects/${projectId}/segments`);
      if (res.ok) {
        const data = await res.json();
        list.innerHTML = "";
        for (const [i, seg] of data.segments.entries()) {
          const card = document.createElement("div");
          card.className = `seg-card ${seg.is_placeholder ? "placeholder" : ""}`;
          const top = document.createElement("div");
          top.className = "seg-top";
          top.textContent = `#${i + 1} · ${seg.start.toFixed(1)}s–${seg.end.toFixed(1)}s (${seg.duration.toFixed(1)}s) · ${seg.is_placeholder ? "Placeholder" : seg.source}`;
          const txt = document.createElement("div");
          txt.className = "seg-text";
          txt.textContent = seg.text;
          card.append(top, txt);
          if (seg.visual_note) {
            const note = document.createElement("div");
            note.className = "seg-note";
            note.textContent = `Shot: ${seg.visual_note}`;
            card.appendChild(note);
          }
          list.appendChild(card);
        }
      } else {
        list.innerHTML = `<p class="muted">No manifest found.</p>`;
      }
    } catch {
      list.innerHTML = `<p class="muted">Could not load segments.</p>`;
    }

    showView(viewDone);
  }

  $("new-project-btn").addEventListener("click", () => {
    $("preview-video").pause();
    $("preview-video").removeAttribute("src");
    showView(viewCompose);
  });

  // ── Projects List in Drawer ───────────────────────────────────────────────
  async function refreshProjects() {
    const container = $("projects-list");
    const res = await fetch("/api/projects");
    const data = await res.json();
    if (!data.projects.length) {
      container.innerHTML = `<p class="muted italic">No projects yet.</p>`;
      return;
    }
    container.innerHTML = "";
    for (const p of data.projects) {
      const card = document.createElement("div");
      card.className = "proj-card";

      const head = document.createElement("div");
      head.className = "proj-head";
      const dot = document.createElement("span");
      dot.className = `dot ${p.status}`;
      dot.textContent = "●";
      const name = document.createElement("span");
      name.textContent = p.name;
      head.append(dot, name);

      const meta = document.createElement("div");
      meta.className = "proj-meta";
      const parts = [p.created];
      if (p.duration) parts.push(`${p.duration.toFixed(1)} min`);
      if (p.segments) parts.push(`${p.segments} segs`);
      if (p.hits !== null && p.segments) parts.push(`${p.hits}/${p.segments} clips`);
      meta.textContent = parts.join(" · ");

      const actions = document.createElement("div");
      actions.className = "proj-actions";
      if (p.has_video) {
        const previewBtn = document.createElement("button");
        previewBtn.type = "button";
        previewBtn.className = "btn btn-primary btn-sm";
        previewBtn.textContent = "▶ Preview";
        previewBtn.addEventListener("click", () => {
          closeDrawer();
          loadProjectView(p.id, p.duration ? { total_min: p.duration, segments: p.segments, hits: p.hits } : null);
        });
        actions.appendChild(previewBtn);
      }
      if (p.has_edl) {
        const edlLink = document.createElement("a");
        edlLink.className = "btn btn-surface btn-sm";
        edlLink.href = `/api/projects/${p.id}/download/timeline.edl`;
        edlLink.textContent = "📋 EDL";
        actions.appendChild(edlLink);
      }
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.textContent = "🗑 Delete";
      delBtn.addEventListener("click", async () => {
        if (!confirm(`Delete "${p.name}" and all its generated clips?`)) return;
        await fetch(`/api/projects/${p.id}`, { method: "DELETE" });
        refreshProjects();
      });
      actions.appendChild(delBtn);

      card.append(head, meta, actions);
      container.appendChild(card);
    }
  }

  refreshHealth();
})();
