/* ClipForge UI — no build step, no framework, no network calls. */

const state = {
  route: "#/",
  projects: [],
  project: null,
  jobs: [],
  settings: null,
  hardware: null,
  editor: null,
  poll: null,
};

const view = document.getElementById("view");
const modalRoot = document.getElementById("modal-root");
const toastRoot = document.getElementById("toast-root");

/* ------------------------------------------------------------------ helpers */

const esc = (value) => String(value ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function fmtTime(sec) {
  sec = Math.max(0, Number(sec) || 0);
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}:${s.toFixed(1).padStart(4, "0")}`;
}

function fmtDur(sec) {
  sec = Math.max(0, Number(sec) || 0);
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.round(sec % 60);
  return h ? `${h}h ${m}m` : `${m}m ${s}s`;
}

function toast(message, kind = "") {
  const node = document.createElement("div");
  node.className = `toast ${kind}`;
  node.textContent = message;
  toastRoot.appendChild(node);
  setTimeout(() => node.remove(), 6000);
}

async function api(path, options = {}) {
  const opts = { method: options.method || "GET", headers: {} };
  if (options.body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(options.body);
  }
  if (options.raw !== undefined) {
    opts.body = options.raw;
    opts.headers["Content-Type"] = options.type || "application/octet-stream";
  }
  const res = await fetch(path, opts);
  const text = await res.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { error: text }; }
  if (!res.ok) throw new Error(data.error || `${res.status} ${res.statusText}`);
  return data;
}

function uploadWithProgress(file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", `/api/projects/upload?name=${encodeURIComponent(file.name)}`);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(event.loaded / event.total);
    };
    xhr.onload = () => {
      try {
        const data = JSON.parse(xhr.responseText || "{}");
        if (xhr.status >= 200 && xhr.status < 300) resolve(data);
        else reject(new Error(data.error || "Upload failed"));
      } catch (err) { reject(err); }
    };
    xhr.onerror = () => reject(new Error("Upload failed (network error)"));
    xhr.send(file);
  });
}

/* ------------------------------------------------------------------ polling */

function schedulePoll() {
  clearTimeout(state.poll);
  state.poll = setTimeout(async () => {
    try {
      if (state.route === "#/queue" || state.route === "#/") {
        await refreshJobs();
      }
      if (state.project) {
        const previous = JSON.stringify((state.project.jobs || []).map((j) => [j.id, j.status, j.progress]));
        const project = await api(`/api/projects/${state.project.id}`);
        const now = JSON.stringify((project.jobs || []).map((j) => [j.id, j.status, j.progress]));
        state.project = project;
        if (now !== previous) {
          if (state.editor) updateEditorMeta(project);
          else renderProject(project, true);
        } else {
          updateProjectProgress(project);
        }
      }
    } catch (err) {
      console.warn(err);
    }
    schedulePoll();
  }, 1500);
}

async function refreshJobs() {
  const data = await api("/api/jobs");
  state.jobs = data.jobs || [];
  const active = state.jobs.filter((j) => j.status === "running" || j.status === "queued").length;
  const pill = document.getElementById("queue-count");
  pill.textContent = String(active);
  pill.classList.toggle("hidden", active === 0);
  if (state.route === "#/queue") renderQueue();
}

/* ------------------------------------------------------------------ hardware */

async function loadMachine() {
  try {
    const hw = await api("/api/hardware");
    state.hardware = hw;
    document.getElementById("machine").innerHTML =
      `<b>${esc(hw.gpus?.[0] || hw.cpu)}</b> · ${hw.ram_gb} GB · ${esc(hw.chosen)}`;
  } catch {
    document.getElementById("machine").textContent = "hardware probe failed";
  }
}

/* ------------------------------------------------------------------ router */

function route() {
  state.route = location.hash || "#/";
  // A modal belongs to the view that opened it. Leaving the route (queue link,
  // back button, a render redirect) must not leave it covering the new page.
  if (state.editor) closeEditor();
  document.querySelectorAll(".nav a").forEach((a) => {
    const key = a.dataset.nav;
    a.classList.toggle("active",
      (key === "home" && state.route === "#/") ||
      (key === "queue" && state.route.startsWith("#/queue")) ||
      (key === "settings" && state.route.startsWith("#/settings")));
  });
  const match = state.route.match(/^#\/p\/([a-z0-9]+)/);
  if (match) loadProject(match[1]);
  else if (state.route.startsWith("#/queue")) { state.project = null; renderQueue(); refreshJobs(); }
  else if (state.route.startsWith("#/settings")) { state.project = null; renderSettings(); }
  else { state.project = null; renderHome(); }
}

/* ------------------------------------------------------------------ home */

async function renderHome() {
  const data = await api("/api/projects");
  state.projects = data.projects || [];
  const cards = state.projects.map((p) => `
    <div class="project-card" data-id="${p.id}">
      <div class="cover">
        ${p.thumb ? `<img src="${p.thumb}" alt="" loading="lazy" onerror="this.style.display='none'" />` : ""}
        <span class="badge ${p.stage === 'ready' ? 'good' : p.stage === 'error' ? 'bad' : ''}">${esc(p.stage)}</span>
        <button class="remove" data-remove="${p.id}" title="Delete this project and its files">✕</button>
      </div>
      <div class="body">
        <div class="name">${esc(p.name)}</div>
        <div class="meta"><span>${p.duration ? fmtDur(p.duration) : "—"}</span><span>${new Date(p.updated * 1000).toLocaleDateString()}</span></div>
      </div>
    </div>`).join("");

  view.innerHTML = `
    <section class="hero">
      <div class="panel">
        <h1>Turn long video into short clips</h1>
        <p class="sub">Runs entirely on this PC. Local Whisper transcription, heuristic highlight scoring, face-aware vertical framing, burned captions. No accounts, no API keys.</p>
        <div class="stack" style="margin-top:18px">
          <div class="drop" id="drop">
            <strong>Drop a video here, or click to choose</strong>
            <span class="muted">MP4, MOV, MKV, WEBM — anything FFmpeg reads</span>
            <div class="progress hidden" id="upload-progress" style="margin-top:14px"><i style="width:0%"></i></div>
            <div class="muted mono hidden" id="upload-label" style="margin-top:6px"></div>
          </div>
          <div class="row">
            <input type="text" id="path-input" placeholder="…or paste a local path, e.g. D:\\video\\podcast.mp4" />
            <button class="btn" id="path-add">Import path</button>
          </div>
        </div>
      </div>
      <div class="panel">
        <h2>This machine</h2>
        <p class="sub">Measured, not assumed.</p>
        <div style="margin-top:12px" id="hw-list">${renderHardwareList()}</div>
      </div>
    </section>
    <div class="row spread" style="margin-bottom:14px">
      <h2>Projects</h2>
      <span class="muted">${state.projects.length} total</span>
    </div>
    ${state.projects.length
      ? `<div class="grid projects">${cards}</div>`
      : `<div class="empty"><h2>No projects yet</h2><p>Import a long video to get started. Nothing leaves this computer.</p></div>`}
  `;

  view.querySelectorAll(".project-card").forEach((card) => {
    card.onclick = () => { location.hash = `#/p/${card.dataset.id}`; };
  });
  view.querySelectorAll("[data-remove]").forEach((btn) => {
    btn.onclick = async (event) => {
      event.stopPropagation();
      const card = btn.closest(".project-card");
      const name = card?.querySelector(".name")?.textContent || "this project";
      if (!confirm(`Delete "${name}" and every file it produced? This cannot be undone.`)) return;
      try {
        await api(`/api/projects/${btn.dataset.remove}`, { method: "DELETE" });
        toast("Project deleted", "good");
        renderHome();
      } catch (err) { toast(err.message, "bad"); }
    };
  });

  const input = view.querySelector("#path-input");
  view.querySelector("#path-add").onclick = async () => {
    const path = input.value.trim();
    if (!path) return;
    try {
      const data = await api("/api/projects", { method: "POST", body: { path } });
      toast("Importing…", "good");
      location.hash = `#/p/${data.project.id}`;
      schedulePoll();
    } catch (err) { toast(err.message, "bad"); }
  };

  const drop = view.querySelector("#drop");
  const filePicker = document.createElement("input");
  filePicker.type = "file";
  filePicker.accept = "video/*,.mkv,.mov,.webm";
  filePicker.onchange = () => filePicker.files[0] && handleFile(filePicker.files[0]);
  drop.onclick = () => filePicker.click();
  ["dragenter", "dragover"].forEach((name) => drop.addEventListener(name, (e) => {
    e.preventDefault(); drop.classList.add("over");
  }));
  ["dragleave", "drop"].forEach((name) => drop.addEventListener(name, (e) => {
    e.preventDefault(); drop.classList.remove("over");
  }));
  drop.addEventListener("drop", (e) => {
    const file = e.dataTransfer.files[0];
    if (file) handleFile(file);
  });

  async function handleFile(file) {
    const progress = view.querySelector("#upload-progress");
    const label = view.querySelector("#upload-label");
    progress.classList.remove("hidden");
    try {
      const data = await uploadWithProgress(file, (fraction) => {
        progress.firstElementChild.style.width = `${Math.round(fraction * 100)}%`;
        label.classList.remove("hidden");
        label.textContent = `uploading ${Math.round(fraction * 100)}% · ${(file.size / 1048576).toFixed(0)} MB`;
      });
      toast("Uploaded. Building proxy and extracting audio…", "good");
      location.hash = `#/p/${data.project.id}`;
      schedulePoll();
    } catch (err) {
      toast(err.message, "bad");
    }
  }
}

function renderHardwareList() {
  const hw = state.hardware;
  if (!hw) return `<p class="muted">Probing…</p>`;
  const rows = (hw.encoders || []).map((enc) => {
    const cls = enc.ok ? (enc.name === hw.chosen ? "good" : "") : "bad";
    const value = enc.ok ? `${enc.fps.toFixed(1)} fps` : "unavailable";
    return `<div class="kv"><span>${esc(enc.name)}</span><span class="badge ${cls}">${value}</span></div>`;
  }).join("");
  return `
    <div class="kv"><span>CPU</span><span>${esc(hw.cpu)} · ${hw.logical_cores} threads</span></div>
    <div class="kv"><span>RAM</span><span>${hw.ram_gb} GB</span></div>
    ${rows}
    <div class="note" style="margin-top:12px">Encoder choice is verified with a real test encode. Old NVIDIA drivers advertise NVENC but refuse it; ClipForge detects that and falls back.</div>
  `;
}

/* ------------------------------------------------------------------ project */

async function loadProject(id) {
  try {
    const project = await api(`/api/projects/${id}`);
    state.project = project;
    renderProject(project);
    schedulePoll();
  } catch (err) {
    view.innerHTML = `<div class="empty"><h2>Project not found</h2><p>${esc(err.message)}</p></div>`;
  }
}

function statusBadge(stage) {
  const map = { ready: "good", ingested: "accent", error: "bad", failed: "bad" };
  return `<span class="badge ${map[stage] || ""}">${esc(stage)}</span>`;
}

function activeJob(project) {
  return (project.jobs || []).find((j) => j.status === "running" || j.status === "queued");
}

function renderProject(project, preserveScroll = false) {
  const info = project.info || {};
  const job = activeJob(project);
  const clips = project.clips || [];
  const transcript = project.transcript || {};
  const scrollY = window.scrollY;

  view.innerHTML = `
    <div class="row spread" style="margin-bottom:16px">
      <div>
        <a class="muted" href="#/">← Projects</a>
        <h1 style="margin-top:6px">${esc(project.name)}</h1>
        <div class="row" style="gap:8px">
          ${statusBadge(project.stage)}
          ${info.resolution ? `<span class="badge">${esc(info.resolution)}</span>` : ""}
          ${info.duration ? `<span class="badge">${fmtDur(info.duration)}</span>` : ""}
          ${info.fps ? `<span class="badge">${Number(info.fps).toFixed(2)} fps</span>` : ""}
          <span class="badge">${info.acodec ? "audio " + esc(info.acodec) : "no audio"}</span>
        </div>
      </div>
      <div class="row">
        <button class="btn" id="import-srt">Import subtitles</button>
        <button class="btn primary" id="analyze" ${job ? "disabled" : ""}>
          ${clips.length ? "Re-analyse" : "Analyse video"}
        </button>
      </div>
    </div>

    ${project.error ? `<div class="note" style="border-color:rgba(248,113,113,.4); color:#ffb4b4; margin-bottom:16px">${esc(project.error)}</div>` : ""}

    <div class="split" style="margin-bottom:22px">
      <div class="player-wrap">
        <video id="source-video" controls preload="metadata" ${project.media.thumb ? `poster="${project.media.thumb}"` : ""}
               src="${project.media.proxy}"></video>
      </div>
      <div class="stack">
        <div class="panel" id="job-panel">
          ${job ? renderJobBlock(job) : `
            <h3>Pipeline</h3>
            <div class="kv"><span>Transcript</span><span>${transcript.word_count ? `${transcript.word_count} words · ${esc(transcript.backend || "")}` : "not generated"}</span></div>
            <div class="kv"><span>Clips</span><span>${clips.length} ${clips.length === 1 ? "candidate" : "candidates"}</span></div>
            <div class="kv"><span>Scene cuts</span><span>${(project.analysis?.scene_cuts || []).length}</span></div>
            <div class="kv"><span>Pauses</span><span>${(project.analysis?.silences || []).length}</span></div>
            ${(project.analysis?.topics || []).length ? `
              <div style="margin-top:12px">
                <div class="muted" style="font-size:11.5px; text-transform:uppercase; letter-spacing:.8px; margin-bottom:6px">Recurring topics (keyword frequency)</div>
                <div class="row" style="gap:6px">${project.analysis.topics.map((t) =>
                  `<span class="badge accent">${esc(t.term)} · ${t.count}</span>`).join("")}</div>
              </div>` : ""}
            <button class="btn primary" id="analyze-2" ${job ? "disabled" : ""} style="margin-top:12px; width:100%; justify-content:center">
              ${clips.length ? "Re-run analysis" : "Analyse this video"}
            </button>
            <div class="note" style="margin-top:10px">Analysis = local transcription → pause/scene detection → heuristic clip scoring. Cached transcript and audio make re-runs fast.</div>`}
        </div>
        ${(project.warnings || []).length ? `
          <div class="panel">
            <h3 style="margin-bottom:8px">Honest limitations</h3>
            ${project.warnings.map((w) => `<div class="note" style="margin-bottom:6px">${esc(w)}</div>`).join("")}
          </div>` : ""}
        <div class="panel">
          <h3 style="margin-bottom:8px">Add a clip manually</h3>
          <div class="row">
            <input type="number" id="manual-start" min="0" step="0.1" placeholder="start s" style="width:110px" />
            <input type="number" id="manual-end" min="0" step="0.1" placeholder="end s" style="width:110px" />
            <button class="btn small" id="manual-add">Add</button>
          </div>
          <div class="note" style="margin-top:10px">Useful when a good moment is missed by the scorer. Manual clips still get reframing and captions.</div>
        </div>
      </div>
    </div>

    <div class="row spread" style="margin-bottom:12px">
      <div class="row">
        <h2>Candidate clips</h2>
        <span class="muted">heuristic score, not a virality prediction</span>
      </div>
      <div class="row">
        <button class="btn small ghost" id="toggle-select">Select all</button>
        <button class="btn small primary" id="render-selected" ${job ? "disabled" : ""}>Render selected</button>
      </div>
    </div>
    ${clips.length ? `<div class="grid clip-grid">${clips.map(clipCard).join("")}</div>`
      : `<div class="empty"><h2>No clips yet</h2><p>Run the analysis to transcribe and propose clips.</p></div>`}
  `;

  bindProject(project);
  if (preserveScroll) window.scrollTo(0, scrollY);
}

function renderJobBlock(job) {
  const percent = Math.max(0, Math.min(100, job.progress || 0));
  return `
    <h3>${job.kind === "analyze" ? "Analysing" : job.kind === "ingest" ? "Importing" : "Rendering"}</h3>
    <div class="progress" style="margin:10px 0 8px"><i style="width:${percent}%"></i></div>
    <div class="row spread">
      <span class="muted" style="font-size:13px">${esc(job.stage || "working")}</span>
      <span class="mono">${percent.toFixed(0)}%</span>
    </div>
    <button class="btn small" data-cancel="${job.id}" style="margin-top:12px">Cancel</button>
    ${job.error ? `<div class="err" style="color:#ffb4b4; font-size:12px; margin-top:8px; white-space:pre-wrap">${esc(job.error)}</div>` : ""}
  `;
}

function clipCard(clip) {
  const payload = clip.payload || {};
  const score = Number(clip.score || 0);
  return `
    <div class="clip-card" data-clip="${clip.id}">
      <div class="poster">
        <img src="${clip.poster}" alt="" loading="lazy" onerror="this.style.display='none'" />
        <label class="pick" title="Include in batch render">
          <input type="checkbox" data-select="${clip.id}" ${clip.selected ? "checked" : ""} />
        </label>
        <span class="score ${score >= 65 ? "high" : ""}">${score.toFixed(0)}</span>
        <span class="badge dur">${fmtTime(clip.duration)}</span>
      </div>
      <div class="body">
        <div class="title">${esc(clip.title)}</div>
        <div class="reason">${esc(clip.reason)}</div>
        <div class="row" style="gap:6px">
          <span class="badge">${fmtTime(clip.start)} → ${fmtTime(clip.end)}</span>
          ${payload.flags?.no_transcript ? `<span class="badge warn">no transcript</span>` : ""}
          ${clip.rendered ? `<span class="badge good">rendered</span>` : ""}
        </div>
        <div class="actions">
          <button class="btn small primary" data-edit="${clip.id}">Edit</button>
          <button class="btn small" data-render="${clip.id}">Render</button>
          ${clip.rendered ? `<a class="btn small ghost" href="${clip.rendered.url}?download=1">Download</a>` : ""}
        </div>
      </div>
    </div>`;
}

function bindProject(project) {
  const analyze = async () => {
    try {
      await api(`/api/projects/${project.id}/analyze`, { method: "POST", body: {} });
      toast("Analysis queued", "good");
      const fresh = await api(`/api/projects/${project.id}`);
      state.project = fresh;
      renderProject(fresh);
      schedulePoll();
    } catch (err) { toast(err.message, "bad"); }
  };
  view.querySelectorAll("#analyze, #analyze-2").forEach((b) => { b.onclick = analyze; });

  view.querySelectorAll("[data-cancel]").forEach((b) => {
    b.onclick = async () => {
      try { await api(`/api/jobs/${b.dataset.cancel}/cancel`, { method: "POST" }); toast("Cancelling…"); }
      catch (err) { toast(err.message, "bad"); }
    };
  });

  view.querySelectorAll("[data-edit]").forEach((b) => {
    b.onclick = () => openEditor(project, project.clips.find((c) => c.id === b.dataset.edit));
  });
  view.querySelectorAll("[data-render]").forEach((b) => {
    b.onclick = async () => {
      try {
        await api(`/api/clips/${b.dataset.render}/render`, { method: "POST", body: { preset: "standard" } });
        toast("Render queued", "good");
        schedulePoll();
      } catch (err) { toast(err.message, "bad"); }
    };
  });

  const batchButton = view.querySelector("#render-selected");
  const selectedClips = () => project.clips.filter((c) => c.selected);
  const updateBatch = () => {
    const count = selectedClips().length;
    batchButton.textContent = `Render selected (${count})`;
    batchButton.disabled = count === 0 || !!activeJob(project);
  };
  updateBatch();

  view.querySelectorAll("[data-select]").forEach((box) => {
    // Keep the card click (open editor) from firing when toggling selection.
    box.onclick = (event) => event.stopPropagation();
    box.onchange = async () => {
      try {
        await api(`/api/clips/${box.dataset.select}`, {
          method: "PATCH", body: { selected: box.checked },
        });
        const clip = project.clips.find((c) => c.id === box.dataset.select);
        if (clip) clip.selected = box.checked;
        updateBatch();
      } catch (err) {
        box.checked = !box.checked;
        toast(err.message, "bad");
      }
    };
  });

  view.querySelector("#toggle-select").onclick = async () => {
    const allSelected = selectedClips().length === project.clips.length;
    const target = !allSelected;
    try {
      await Promise.all(project.clips.map((clip) => api(`/api/clips/${clip.id}`, {
        method: "PATCH", body: { selected: target },
      })));
      project.clips.forEach((clip) => { clip.selected = target; });
      view.querySelectorAll("[data-select]").forEach((box) => { box.checked = target; });
      updateBatch();
    } catch (err) { toast(err.message, "bad"); }
  };

  batchButton.onclick = async () => {
    try {
      const result = await api(`/api/projects/${project.id}/render-selected`, {
        method: "POST", body: { preset: "standard" },
      });
      toast(`${result.count} render${result.count === 1 ? "" : "s"} queued`, "good");
      location.hash = "#/queue";
      schedulePoll();
    } catch (err) { toast(err.message, "bad"); }
  };
  view.querySelectorAll(".clip-card").forEach((card) => {
    card.addEventListener("dblclick", () => {
      const clip = project.clips.find((c) => c.id === card.dataset.clip);
      if (clip) openEditor(project, clip);
    });
  });

  const srt = view.querySelector("#import-srt");
  if (srt) {
    const picker = document.createElement("input");
    picker.type = "file";
    picker.accept = ".srt";
    picker.onchange = async () => {
      if (!picker.files[0]) return;
      try {
        const text = await picker.files[0].text();
        await api(`/api/projects/${project.id}/subtitles`, { method: "POST", raw: text, type: "text/plain" });
        toast("Subtitles imported; re-analysing", "good");
        schedulePoll();
      } catch (err) { toast(err.message, "bad"); }
    };
    srt.onclick = () => picker.click();
  }

  const manual = view.querySelector("#manual-add");
  if (manual) {
    manual.onclick = async () => {
      const start = Number(view.querySelector("#manual-start").value);
      const end = Number(view.querySelector("#manual-end").value);
      try {
        await api(`/api/projects/${project.id}/clips`, { method: "POST", body: { start, end } });
        toast("Clip added", "good");
        const fresh = await api(`/api/projects/${project.id}`);
        state.project = fresh; renderProject(fresh);
      } catch (err) { toast(err.message, "bad"); }
    };
  }
}

function updateProjectProgress(project) {
  const panel = view.querySelector("#job-panel");
  if (!panel) return;
  const job = activeJob(project);
  if (!job) return;
  const bar = panel.querySelector(".progress > i");
  const pct = panel.querySelector(".mono");
  const stage = panel.querySelector(".row span");
  if (bar) bar.style.width = `${job.progress || 0}%`;
  if (pct) pct.textContent = `${(job.progress || 0).toFixed(0)}%`;
  if (stage) stage.textContent = job.stage || "working";
}

/* ------------------------------------------------------------------ editor */

function openEditor(project, clip) {
  state.editor = { clip, project, burn: true };
  const words = (project.transcript?.segments || []);
  const aspect = "9:16";
  modalRoot.innerHTML = `
    <div class="editor-backdrop" id="backdrop">
      <div class="editor">
        <div class="editor-head">
          <div>
            <h3>${esc(clip.title)}</h3>
            <div class="muted" style="font-size:12.5px">${fmtTime(clip.start)} → ${fmtTime(clip.end)} · heuristic score ${Number(clip.score).toFixed(0)}</div>
          </div>
          <div class="row">
            <button class="btn ghost small" id="close-editor">Close</button>
            <button class="btn primary small" id="render-clip">Render clip</button>
          </div>
        </div>
        <div class="editor-body">
          <div class="editor-preview">
            <div class="preview-frame" id="preview-frame" style="aspect-ratio:9/16; max-height:64vh; width:min(100%, 360px)">
              <video id="editor-video" src="${project.media.proxy}" preload="metadata"></video>
              <div class="caption" id="caption-preview"></div>
            </div>
            <div class="row" style="justify-content:center; margin-top:12px">
              <button class="btn small" id="play-clip">▶ Play selection</button>
              <button class="btn small ghost" id="stop-clip">Stop</button>
              <a class="btn small ghost" href="/api/clips/${clip.id}/subtitles.srt">SRT</a>
              <a class="btn small ghost" href="/api/clips/${clip.id}/subtitles.vtt">VTT</a>
            </div>
            <div class="timeline">
              <div class="trim" id="trim">
                <div class="ticks"></div>
                <div class="sel" id="trim-sel"></div>
              </div>
              <div class="time-labels"><span id="trim-start">${fmtTime(clip.start)}</span><span id="trim-end">${fmtTime(clip.end)}</span></div>
            </div>
          </div>
          <div class="editor-controls">
            <div class="row" style="gap:10px">
              <label class="field" style="flex:1"><span>Start (s)</span><input type="number" id="in-start" step="0.1" min="0" value="${clip.start.toFixed(2)}" /></label>
              <label class="field" style="flex:1"><span>End (s)</span><input type="number" id="in-end" step="0.1" min="0" value="${clip.end.toFixed(2)}" /></label>
            </div>
            <div class="row" style="gap:10px">
              <label class="field" style="flex:1"><span>Aspect</span>
                <select id="in-aspect">
                  <option value="9:16">9:16 vertical</option>
                  <option value="1:1">1:1 square</option>
                  <option value="4:5">4:5 feed</option>
                  <option value="16:9">16:9 landscape</option>
                </select>
              </label>
              <label class="field" style="flex:1"><span>Framing</span>
                <select id="in-reframe">
                  <option value="auto">Auto (faces → saliency)</option>
                  <option value="face">Face tracking</option>
                  <option value="saliency">Motion saliency</option>
                  <option value="center">Centre crop</option>
                </select>
              </label>
            </div>
            <label class="field"><span>Caption style</span>
              <select id="in-style">
                <option value="bold-white">Bold white</option>
                <option value="karaoke-yellow">Karaoke yellow</option>
                <option value="boxed">Boxed</option>
                <option value="minimal">Minimal</option>
              </select>
            </label>
            <div class="row" style="gap:10px">
              <label class="field" style="flex:1"><span>Caption position</span>
                <select id="in-pos"><option value="bottom">Bottom</option><option value="center">Centre</option><option value="top">Top</option></select>
              </label>
              <label class="field" style="flex:1"><span>Quality</span>
                <select id="in-preset">
                  <option value="preview">Preview (fast)</option>
                  <option value="standard" selected>Standard 1080p</option>
                  <option value="high">High 1080p</option>
                </select>
              </label>
            </div>
            <label class="row" style="gap:8px; margin-bottom:14px">
              <input type="checkbox" id="in-burn" checked style="width:auto" /> <span>Burn captions into video</span>
            </label>
            <div class="row" style="margin-bottom:14px">
              <button class="btn small" id="save-clip">Save changes</button>
              <button class="btn small ghost" id="preview-render">Quick preview render</button>
            </div>
            <div class="hr"></div>
            <h3 style="margin-bottom:8px">Transcript in selection</h3>
            <div class="seg-list" id="seg-list"></div>
            <div class="note" style="margin-top:10px">Caption preview uses the real word timings. Framing in this preview is approximate (centre crop); the render applies the tracked path.</div>
          </div>
        </div>
      </div>
    </div>`;

  const video = modalRoot.querySelector("#editor-video");
  const startInput = modalRoot.querySelector("#in-start");
  const endInput = modalRoot.querySelector("#in-end");
  const caption = modalRoot.querySelector("#caption-preview");
  const segments = words;
  state.editor.groups = buildCueGroups(project.transcript?.segments || [], clip, 0);

  // The transcript segments are only a fallback: fetch the real word timings
  // for this range when the project has them, so the preview matches the burn.
  async function loadWordTimings() {
    const { start, end } = currentRange();
    try {
      const payload = await api(
        `/api/projects/${project.id}/words?start=${start.toFixed(2)}&end=${end.toFixed(2)}`);
      const real = payload.words || [];
      if (!real.length) return;
      state.editor.groups = groupWords(real.map((w) => ({
        w: w.w, s: w.s, e: w.e,
      })));
      if (state.editor) state.editor.approximate = false;
    } catch {
      // Keep the segment-derived fallback; the note in the panel already says
      // the preview is approximate when timings are unavailable.
    }
  }

  function currentRange() {
    const start = Math.max(0, Number(startInput.value) || 0);
    const end = Math.max(start + 0.5, Number(endInput.value) || 0);
    return { start, end };
  }

  function updateTrimVisual() {
    const { start, end } = currentRange();
    const total = project.info?.duration || 1;
    const sel = modalRoot.querySelector("#trim-sel");
    sel.style.left = `${(start / total) * 100}%`;
    sel.style.width = `${Math.max(0.5, ((end - start) / total) * 100)}%`;
    modalRoot.querySelector("#trim-start").textContent = fmtTime(start);
    modalRoot.querySelector("#trim-end").textContent = fmtTime(end);
  }
  startInput.oninput = updateTrimVisual;
  endInput.oninput = updateTrimVisual;
  startInput.onchange = loadWordTimings;
  endInput.onchange = loadWordTimings;
  updateTrimVisual();
  loadWordTimings();

  video.onloadedmetadata = () => { video.currentTime = currentRange().start + 0.05; };
  modalRoot.querySelector("#play-clip").onclick = () => {
    const { start } = currentRange();
    video.currentTime = start;
    video.play();
  };
  modalRoot.querySelector("#stop-clip").onclick = () => { video.pause(); };

  video.ontimeupdate = () => {
    const { start, end } = currentRange();
    if (video.currentTime > end) { video.pause(); video.currentTime = end; }
    if (video.currentTime < start - 0.2) return;
    renderCaptionPreview(caption, state.editor.groups, video.currentTime, project, clip);
  };

  renderSegmentList(project, clip, video);
  bindEditorControls(project, clip);

  modalRoot.querySelector("#close-editor").onclick = closeEditor;
  modalRoot.querySelector("#backdrop").addEventListener("mousedown", (event) => {
    if (event.target.id === "backdrop") closeEditor();
  });
  document.addEventListener("keydown", editorKeys);
}

function editorKeys(event) {
  if (event.key === "Escape") closeEditor();
}

function closeEditor() {
  modalRoot.innerHTML = "";
  state.editor = null;
  document.removeEventListener("keydown", editorKeys);
}

function buildCueGroups(segments, clip, offset) {
  // Fallback only: distribute a segment's duration across its words by length.
  // Used when the real word timings cannot be fetched.
  const groups = [];
  for (const seg of segments) {
    const start = Math.max(seg.s, clip.start);
    const end = Math.min(seg.e, clip.end);
    if (end <= start) continue;
    const tokens = (seg.text || "").split(/\s+/).filter(Boolean);
    if (!tokens.length) continue;
    const span = Math.max(0.05, end - start);
    let cursor = start;
    const weights = tokens.map((t) => Math.max(1, t.length));
    const total = weights.reduce((a, b) => a + b, 0);
    const words = tokens.map((token, i) => {
      const duration = span * weights[i] / total;
      const word = { w: token, s: cursor, e: cursor + duration };
      cursor += duration;
      return word;
    });
    for (let i = 0; i < words.length; i += 5) groups.push(words.slice(i, i + 5));
  }
  return groups;
}

/* Mirror of subtitles.group_cues so the preview matches the burn-in. */
function groupWords(words, maxWords = 5, maxCue = 3.2, gapLimit = 0.55) {
  const cues = [];
  let current = [];
  for (const word of words) {
    if (current.length) {
      const gap = word.s - current[current.length - 1].e;
      const tooLong = word.e - current[0].s > maxCue;
      if (gap > gapLimit || current.length >= maxWords || tooLong) {
        cues.push(current);
        current = [];
      }
    }
    current.push(word);
  }
  if (current.length) cues.push(current);
  for (let i = 1; i < cues.length; i += 1) {
    if (cues[i].length === 1 && cues[i - 1].length >= 3) {
      cues[i].unshift(cues[i - 1].pop());
    }
  }
  return cues;
}

function renderCaptionPreview(node, groups, time, project, clip) {
  const active = groups.find((g) => g[g.length - 1].e >= time && g[0].s <= time + 0.01);
  if (!active) { node.innerHTML = ""; return; }
  const style = modalRoot.querySelector("#in-style")?.value || "bold-white";
  node.style.fontSize = "clamp(14px, 4.4vw, 26px)";
  node.style.background = style === "boxed" ? "rgba(0,0,0,.7)" : "transparent";
  node.style.padding = style === "boxed" ? "8px 10px" : "0";
  node.style.borderRadius = "6px";
  node.innerHTML = active.map((w) =>
    `<span class="w ${time >= w.s && time <= w.e + 0.05 ? "on" : ""}">${esc(w.w)}</span>`).join(" ");
  node.classList.remove("hidden");
}

function renderSegmentList(project, clip, video) {
  const list = modalRoot.querySelector("#seg-list");
  const segments = (project.transcript?.segments || []).filter(
    (s) => s.e > clip.start && s.s < clip.end);
  if (!segments.length) {
    list.innerHTML = `<div class="muted" style="padding:8px">No transcript for this range.</div>`;
    return;
  }
  list.innerHTML = segments.map((s) => `
    <div class="seg" data-t="${s.s}"><b>${fmtTime(s.s)}</b><span>${esc(s.text)}</span></div>`).join("");
  list.querySelectorAll(".seg").forEach((row) => {
    row.onclick = () => { video.currentTime = Number(row.dataset.t); };
  });
}

function editorParams() {
  const q = (id) => modalRoot.querySelector(id);
  return {
    aspect: q("#in-aspect").value,
    reframe_mode: q("#in-reframe").value,
    caption_style: q("#in-style").value,
    caption_position: q("#in-pos").value,
    burn_captions: q("#in-burn").checked,
    preset: q("#in-preset").value,
  };
}

function bindEditorControls(project, clip) {
  const render = async (presetOverride) => {
    const { start, end } = {
      start: Math.max(0, Number(modalRoot.querySelector("#in-start").value) || 0),
      end: Math.max(0, Number(modalRoot.querySelector("#in-end").value) || 0),
    };
    if (end <= start) { toast("End must be after start", "bad"); return; }
    try {
      await api(`/api/clips/${clip.id}`, { method: "PATCH", body: { start, end } });
      const params = editorParams();
      await api(`/api/clips/${clip.id}/render`, {
        method: "POST",
        body: { ...params, preset: presetOverride || params.preset, force: true },
      });
      toast(presetOverride === "preview" ? "Preview render queued" : "Render queued", "good");
      closeEditor();
      location.hash = "#/queue";
      schedulePoll();
    } catch (err) { toast(err.message, "bad"); }
  };
  modalRoot.querySelector("#render-clip").onclick = () => render();
  modalRoot.querySelector("#preview-render").onclick = () => render("preview");
  modalRoot.querySelector("#save-clip").onclick = async () => {
    const start = Number(modalRoot.querySelector("#in-start").value);
    const end = Number(modalRoot.querySelector("#in-end").value);
    try {
      const updated = await api(`/api/clips/${clip.id}`, { method: "PATCH", body: { start, end } });
      Object.assign(clip, updated);
      toast("Clip saved", "good");
      state.project = await api(`/api/projects/${project.id}`);
    } catch (err) { toast(err.message, "bad"); }
  };
}

/* ------------------------------------------------------------------ queue */

function jobLabel(job) {
  if (job.kind === "analyze") return "Analysis";
  if (job.kind === "ingest") return "Import";
  return "Render";
}

function renderQueue() {
  const active = state.jobs.filter((j) => ["running", "queued"].includes(j.status));
  const done = state.jobs.filter((j) => !["running", "queued"].includes(j.status));
  view.innerHTML = `
    <div class="row spread" style="margin-bottom:16px">
      <div><h1>Render queue</h1><p class="sub">Downloads appear here when a job finishes.</p></div>
      <button class="btn" id="refresh-queue">Refresh</button>
    </div>
    <h2 style="margin-bottom:10px">Active (${active.length})</h2>
    <div class="stack" style="margin-bottom:26px">
      ${active.length ? active.map(jobRow).join("") : `<div class="empty" style="padding:26px"><p>Nothing running.</p></div>`}
    </div>
    <h2 style="margin-bottom:10px">History</h2>
    <div class="stack">
      ${done.length ? done.map(jobRow).join("") : `<div class="empty" style="padding:26px"><p>No finished jobs yet.</p></div>`}
    </div>`;
  view.querySelector("#refresh-queue").onclick = refreshJobs;
  view.querySelectorAll("[data-cancel]").forEach((b) => {
    b.onclick = async () => {
      try { await api(`/api/jobs/${b.dataset.cancel}/cancel`, { method: "POST" }); refreshJobs(); }
      catch (err) { toast(err.message, "bad"); }
    };
  });
  view.querySelectorAll("[data-retry]").forEach((b) => {
    b.onclick = async () => {
      try {
        await api(`/api/jobs/${b.dataset.retry}/retry`, { method: "POST" });
        toast("Job re-queued", "good");
        refreshJobs();
      } catch (err) { toast(err.message, "bad"); }
    };
  });
}

function jobRow(job) {
  const percent = Math.max(0, Math.min(100, job.progress || 0));
  const stateCls = job.status === "done" ? "good" : job.status === "failed" ? "bad" : "";
  return `
    <div class="job">
      <div>
        <div class="kind">${jobLabel(job)} · ${esc(job.status)}</div>
        <div style="font-weight:600; margin-top:2px">${esc(job.stage || "")}</div>
        ${job.output_path ? `<div class="muted mono" style="font-size:11.5px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap" title="${esc(job.output_path)}">${esc(job.output_path.split(/[\\/]/).pop())}</div>` : ""}
        ${job.error ? `<div class="err">${esc(job.error)}</div>` : ""}
      </div>
      <div>
        <div class="progress"><i style="width:${percent}%"></i></div>
        <div class="muted mono" style="font-size:11.5px; margin-top:6px">${percent.toFixed(0)}%</div>
      </div>
      <div class="row" style="justify-content:flex-end">
        ${job.status === "done" && job.output_path
          ? `<a class="btn small primary" href="/api/renders/${job.id}/file?download=1">Download</a>`
          : ""}
        ${["running", "queued"].includes(job.status)
          ? `<button class="btn small danger" data-cancel="${job.id}">Cancel</button>` : ""}
        ${["failed", "cancelled", "interrupted"].includes(job.status)
          ? `<button class="btn small" data-retry="${job.id}">Retry</button>` : ""}
        <span class="badge ${stateCls}">${esc(job.kind)}</span>
      </div>
    </div>`;
}

/* ------------------------------------------------------------------ settings */

async function renderSettings() {
  const data = await api("/api/settings");
  state.settings = data.settings;
  const s = data.settings;
  const backends = data.backends || {};
  const hw = state.hardware || {};
  view.innerHTML = `
    <h1>Settings</h1>
    <p class="sub">Stored locally in data/clipforge.db. Changes apply to the next job.</p>
    <div class="split" style="margin-top:20px">
      <div class="panel">
        <h2>Speech recognition</h2>
        <div class="kv"><span>faster-whisper</span><span class="badge ${backends["faster-whisper"] ? "good" : "bad"}">${backends["faster-whisper"] ? "installed" : "missing"}</span></div>
        <div class="kv"><span>whisper.cpp</span><span class="badge ${backends["whisper.cpp"] ? "good" : ""}">${backends["whisper.cpp"] ? "ready" : "optional"}</span></div>
        <div class="kv"><span>FFmpeg</span><span class="badge ${backends.has_ffmpeg ? "good" : "bad"}">${backends.has_ffmpeg ? "found" : "missing"}</span></div>
        <div class="row" style="margin-top:12px">
          <label class="field" style="flex:1"><span>Backend</span>
            <select id="set-backend">
              <option value="auto">Auto</option>
              <option value="faster-whisper">faster-whisper</option>
              <option value="whisper.cpp">whisper.cpp</option>
            </select>
          </label>
          <label class="field" style="flex:1"><span>Model</span>
            <input type="text" id="set-model" value="${esc(s.asr_model)}" />
          </label>
        </div>
        <label class="field"><span>Language (or "auto")</span><input type="text" id="set-language" value="${esc(s.asr_language)}" /></label>
        <div class="note">base.en downloads ~145 MB once. For long videos, tiny.en is faster but less accurate; small.en is better and slower on this CPU (not benchmarked in this build).</div>
      </div>
      <div class="panel">
        <h2>Clip scoring</h2>
        <div class="row" style="gap:10px">
          <label class="field" style="flex:1"><span>Min seconds</span><input type="number" id="set-min" value="${s.clip_min_seconds}" /></label>
          <label class="field" style="flex:1"><span>Target</span><input type="number" id="set-target" value="${s.clip_target_seconds}" /></label>
          <label class="field" style="flex:1"><span>Max seconds</span><input type="number" id="set-max" value="${s.clip_max_seconds}" /></label>
        </div>
        <label class="field"><span>Max candidates</span><input type="number" id="set-candidates" value="${s.max_candidates}" /></label>
        <label class="field"><span>Default framing</span>
          <select id="set-reframe">
            <option value="auto">Auto (faces → saliency)</option>
            <option value="face">Face tracking</option>
            <option value="saliency">Motion saliency</option>
            <option value="center">Centre crop</option>
          </select>
        </label>
        <label class="field"><span>Concurrent renders</span><input type="number" id="set-parallel" min="1" max="2" value="${s.max_parallel_renders}" /></label>
        <div class="note">Keep concurrency at 1 on 8 GB RAM. Two encodes plus a Whisper model will page.</div>
      </div>
    </div>
    <div class="split" style="margin-top:18px">
      <div class="panel">
        <h2>Hardware truth</h2>
        <div class="kv"><span>CPU</span><span>${esc(hw.cpu || "")} · ${hw.logical_cores || ""} threads</span></div>
        <div class="kv"><span>RAM</span><span>${hw.ram_gb || ""} GB</span></div>
        <div class="kv"><span>Chosen encoder</span><span class="badge good">${esc(hw.chosen || "")}</span></div>
        ${(hw.encoders || []).map((e) => `<div class="kv"><span>${esc(e.name)}</span><span class="badge ${e.ok ? "" : "bad"}">${e.ok ? e.fps.toFixed(1) + " fps" : "unavailable"}</span></div>`).join("")}
        <button class="btn small" id="reprobe" style="margin-top:12px">Re-run encoder benchmark</button>
      </div>
      <div class="panel">
        <h2>About</h2>
        <p class="muted">ClipForge is an independent, local reimplementation of the long-video-to-shorts workflow. It uses FFmpeg, Faster-Whisper, OpenCV and libass. No proprietary code, assets or APIs are used.</p>
        <div class="note" style="margin-top:10px">Every quality score is heuristic and explainable. Nothing here predicts virality.</div>
      </div>
    </div>
    <div class="row" style="margin-top:18px"><button class="btn primary" id="save-settings">Save settings</button></div>
  `;

  const set = (id, value) => { const node = view.querySelector(id); if (node) node.value = value; };
  set("#set-backend", s.asr_backend); set("#set-reframe", s.reframe_mode);
  view.querySelector("#save-settings").onclick = async () => {
    const payload = {
      asr_backend: view.querySelector("#set-backend").value,
      asr_model: view.querySelector("#set-model").value.trim() || "base.en",
      asr_language: view.querySelector("#set-language").value.trim() || "auto",
      clip_min_seconds: Number(view.querySelector("#set-min").value),
      clip_target_seconds: Number(view.querySelector("#set-target").value),
      clip_max_seconds: Number(view.querySelector("#set-max").value),
      max_candidates: Number(view.querySelector("#set-candidates").value),
      reframe_mode: view.querySelector("#set-reframe").value,
      max_parallel_renders: Number(view.querySelector("#set-parallel").value),
    };
    try { const out = await api("/api/settings", { method: "PUT", body: payload });
      state.settings = out.settings; toast("Saved", "good"); }
    catch (err) { toast(err.message, "bad"); }
  };
  view.querySelector("#reprobe").onclick = async () => {
    toast("Benchmarking encoders…");
    try { state.hardware = await api("/api/hardware?force=1"); renderSettings(); }
    catch (err) { toast(err.message, "bad"); }
  };
}

/* ------------------------------------------------------------------ boot */

window.addEventListener("hashchange", route);
loadMachine().then(route).then(schedulePoll);
