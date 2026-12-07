const $ = (id) => document.getElementById(id);

const state = {
  connected: false,
  liveView: false,
  focus: {
    position: 0,
    min: -80,
    max: 80,
    mark_a: null,
    mark_b: null,
    span_ab: null,
    note: "Relative step tracker (no absolute lens encoder)",
  },
  focusDragging: false,
  brackets: [
    { name: "Under -1EV", iso: "", aperture: "", shutter_speed: "1/250", frames: 1 },
    { name: "Base 0EV", iso: "", aperture: "", shutter_speed: "1/125", frames: 1 },
    { name: "Over +1EV", iso: "", aperture: "", shutter_speed: "1/60", frames: 1 },
  ],
};

function showAlert(msg, isOk = false) {
  const bar = $("alert-bar");
  bar.textContent = msg;
  bar.classList.remove("hidden", "ok");
  if (isOk) bar.classList.add("ok");
  clearTimeout(showAlert._t);
  showAlert._t = setTimeout(() => bar.classList.add("hidden"), 6000);
}

const relUrl = (p) => String(p).replace(/^\/+/, "");

async function api(method, path, body = null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const resp = await fetch(relUrl(path), opts);
  const data = await resp.json();
  if (!data.ok) {
    const err = data.error || {};
    const detail = err.details && err.details.allowed ? ` (allowed: ${err.details.allowed.slice(0, 8).join(", ")})` : "";
    throw new Error((err.message || `HTTP ${resp.status}`) + detail);
  }
  return data;
}

function setControlsEnabled(enabled) {
  const ids = [
    "btn-disconnect", "btn-sync", "btn-lv-start",
    "exp-iso", "exp-av", "exp-tv", "btn-apply-exp",
    "wb-mode", "wb-temp", "btn-apply-wb",
    "btn-shoot", "btn-bulb", "btn-brk-gen", "btn-brk-validate", "btn-brk-run",
    "btn-fs-run", "btn-int-run", "btn-card-list", "btn-card-dl",
    "btn-ir-shoot-prep", "btn-astro-seq",
  ];
  for (const id of ids) $(id).disabled = !enabled;
  const lvReady = enabled && state.liveView;
  $("btn-lv-stop").disabled = !lvReady;
  $("btn-af").disabled = !lvReady;
  $("btn-lv-metrics").disabled = !lvReady;
  $("btn-focus-sweep").disabled = !lvReady;
  $("btn-find-flat").disabled = !lvReady;
  $("focus-slider").disabled = !lvReady;
  $("btn-focus-zero").disabled = !lvReady;
  $("btn-focus-set-a").disabled = !lvReady;
  $("btn-focus-set-b").disabled = !lvReady;
  $("btn-focus-go-a").disabled = !lvReady || state.focus.mark_a === null;
  $("btn-focus-go-b").disabled = !lvReady || state.focus.mark_b === null;
  $("btn-focus-clear").disabled = !lvReady || (state.focus.mark_a === null && state.focus.mark_b === null);
  document.querySelectorAll(".focus-btn").forEach((b) => { b.disabled = !lvReady; });
  document.querySelectorAll(".zoom-btn").forEach((b) => { b.disabled = !lvReady; });
}

function renderFocus(focus) {
  if (!focus) return;
  state.focus = focus;
  const slider = $("focus-slider");
  slider.min = String(focus.min);
  slider.max = String(focus.max);
  if (!state.focusDragging) {
    slider.value = String(focus.position);
    const sign = focus.position > 0 ? "+" : "";
    $("focus-pos-val").textContent = `${sign}${focus.position}`;
  }
  $("focus-min-lbl").textContent = String(focus.min);
  $("focus-max-lbl").textContent = focus.max > 0 ? `+${focus.max}` : String(focus.max);
  $("focus-note").textContent = focus.note || "Relative step tracker (no absolute lens encoder)";

  const range = Math.max(1, focus.max - focus.min);
  const placePin = (elId, val) => {
    const pin = $(elId);
    if (val === null || val === undefined) {
      pin.classList.add("hidden");
      return;
    }
    const pct = Math.max(0, Math.min(100, ((val - focus.min) / range) * 100));
    pin.style.left = `${pct}%`;
    pin.classList.remove("hidden");
  };
  placePin("focus-pin-a", focus.mark_a);
  placePin("focus-pin-b", focus.mark_b);

  const parts = [];
  if (focus.mark_a !== null) parts.push(`A=${focus.mark_a}`);
  if (focus.mark_b !== null) parts.push(`B=${focus.mark_b}`);
  if (focus.span_ab !== null) parts.push(`Span=${focus.span_ab}`);
  $("focus-span-lbl").textContent = parts.join(" · ");
  setControlsEnabled(state.connected);
}

function populateSelect(sel, items, current) {
  sel.innerHTML = "";
  const list = items && items.length ? items : (current ? [current] : []);
  for (const v of list) {
    const opt = document.createElement("option");
    opt.value = v;
    opt.textContent = v;
    if (v === current) opt.selected = true;
    sel.appendChild(opt);
  }
}

function renderGallery(files) {
  const el = $("capture-gallery");
  $("capture-count").textContent = `${files.length} file(s)`;
  if (!files.length) {
    el.innerHTML = '<div class="muted">Captured JPEGs and RAW provenance will appear here.</div>';
    return;
  }
  el.innerHTML = "";
  for (const f of files) {
    const div = document.createElement("div");
    div.className = "thumb";
    const mb = (f.size_bytes / (1024 * 1024)).toFixed(2);
    if (f.is_jpeg) {
      const img = document.createElement("img");
      img.src = `api/captures/file?key=${encodeURIComponent(f.key)}`;
      img.alt = f.filename;
      div.appendChild(img);
    } else {
      const box = document.createElement("div");
      box.className = "raw-box";
      box.textContent = f.filename.split(".").pop().toUpperCase();
      div.appendChild(box);
    }
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.innerHTML = `<strong>${f.filename}</strong><span class="muted">${mb} MB</span><span class="mono muted">${f.sha256.slice(0, 10)}</span>`;
    div.appendChild(meta);
    el.appendChild(div);
  }
}

function renderJob(job) {
  const banner = $("job-banner");
  if (!job) {
    banner.classList.add("hidden");
    return;
  }
  banner.classList.remove("hidden");
  $("job-title").textContent = `${job.kind} (${job.job_id}) — ${job.status.toUpperCase()}`;
  const pct = job.total > 0 ? Math.min(100, Math.round((job.current / job.total) * 100)) : 0;
  $("job-bar").style.width = `${job.status === "completed" ? 100 : pct}%`;
  $("btn-job-cancel").disabled = job.status !== "running";
  const errMsg = job.error ? ` ERROR: ${job.error.message}` : "";
  $("job-detail").textContent = `${job.detail || ""} (${job.current}/${job.total})${errMsg}`;
}

function applyStatus(data) {
  state.connected = !!data.connected;
  state.liveView = !!data.live_view_active;
  $("conn-dot").classList.toggle("on", state.connected);
  $("t-root").textContent = data.capture_root || "--";

  if (data.snapshot) {
    const { info, exposure, capabilities, focus_shift_supported } = data.snapshot;
    $("model-badge").textContent = info.model;
    $("t-model").textContent = info.model;
    $("t-fw").textContent = info.firmware;
    $("t-body").textContent = info.body_id_masked || "--";
    $("t-batt").textContent = info.battery_status === "battery" ? `${info.battery_level}%` : info.battery_status.toUpperCase();
    $("t-mode").textContent = info.ae_mode || "--";
    $("t-shots").textContent = info.available_shots ?? "--";
    $("t-fs").textContent = focus_shift_supported ? "Supported" : "Unsupported on body";

    populateSelect($("exp-iso"), capabilities.iso.allowed_display, exposure.iso);
    populateSelect($("exp-av"), capabilities.aperture.allowed_display, exposure.aperture);
    populateSelect($("exp-tv"), capabilities.shutter_speed.allowed_display, exposure.shutter_speed);
    if (data.snapshot.white_balance) {
      const wb = data.snapshot.white_balance;
      populateSelect($("wb-mode"), wb.allowed_modes, wb.mode);
      const temps = (wb.allowed_temperatures_k || []).map(String);
      populateSelect($("wb-temp"), temps, wb.color_temperature_k ? String(wb.color_temperature_k) : "");
    }
  } else {
    $("model-badge").textContent = "Disconnected";
    ["t-model", "t-fw", "t-body", "t-batt", "t-mode", "t-shots", "t-fs"].forEach((id) => { $(id).textContent = "--"; });
  }

  if (state.liveView) {
    const img = $("lv-img");
    if (!img.src.includes("api/liveview/stream")) {
      img.src = `api/liveview/stream?ts=${Date.now()}`;
    }
    img.classList.remove("hidden");
    $("lv-placeholder").classList.add("hidden");
  } else {
    const img = $("lv-img");
    img.src = "";
    img.classList.add("hidden");
    $("lv-placeholder").classList.remove("hidden");
  }

  renderGallery(data.recent_captures || []);
  renderJob(data.active_job);
  if (data.focus) renderFocus(data.focus);
  if (data.live_view_preview_mode) {
    $("lv-preview-mode").value = data.live_view_preview_mode;
  }
  if (data.imaging) {
    const ready = data.imaging.imaging_ready;
    $("imaging-badge").textContent = ready ? "[imaging] Ready" : "[imaging] Missing";
    $("imaging-hint").textContent = ready
      ? "Optional [imaging] ready (numpy, rawpy, Pillow, tifffile). Raw-domain WB bypasses Canon's in-camera IR WB limit."
      : `Install optional imaging extras to enable RAW IR/Astro prep: ${data.imaging.install_hint}`;
  }
  setControlsEnabled(state.connected);
}

function renderBrackets() {
  const tbody = $("brk-tbody");
  tbody.innerHTML = "";
  state.brackets.forEach((b, idx) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><input data-i="${idx}" data-k="name" value="${b.name || ""}"></td>
      <td><input data-i="${idx}" data-k="iso" value="${b.iso ?? ""}" placeholder="keep"></td>
      <td><input data-i="${idx}" data-k="aperture" value="${b.aperture ?? ""}" placeholder="keep"></td>
      <td><input data-i="${idx}" data-k="shutter_speed" value="${b.shutter_speed ?? ""}" placeholder="keep"></td>
      <td><input data-i="${idx}" data-k="frames" type="number" min="1" value="${b.frames || 1}"></td>
      <td><button class="btn small danger" data-del="${idx}">&times;</button></td>
    `;
    tbody.appendChild(tr);
  });
  tbody.querySelectorAll("input").forEach((inp) => {
    inp.addEventListener("change", (e) => {
      const i = Number(e.target.dataset.i);
      const k = e.target.dataset.k;
      state.brackets[i][k] = k === "frames" ? Number(e.target.value) : e.target.value;
    });
  });
  tbody.querySelectorAll("button[data-del]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.brackets.splice(Number(btn.dataset.del), 1);
      renderBrackets();
    });
  });
}

async function scanCameras() {
  try {
    const data = await api("GET", "/api/cameras");
    const sel = $("camera-select");
    sel.innerHTML = "";
    if (!data.cameras.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "No Canon cameras found";
      sel.appendChild(opt);
    } else {
      for (const c of data.cameras) {
        const opt = document.createElement("option");
        opt.value = String(c.index);
        opt.textContent = `[${c.index}] ${c.model}`;
        sel.appendChild(opt);
      }
    }
  } catch (err) {
    showAlert(err.message);
  }
}

async function refreshStatus() {
  try {
    const data = await api("GET", "/api/status");
    applyStatus(data);
  } catch (err) {
    showAlert(err.message);
  }
}

function appendEventLog(item) {
  const box = $("event-log");
  const line = `[${new Date().toLocaleTimeString()}] ${JSON.stringify(item)}\n`;
  box.textContent = line + box.textContent.slice(0, 8000);
}

function startSse() {
  const es = new EventSource("api/events");
  es.onmessage = (ev) => {
    try {
      const item = JSON.parse(ev.data);
      appendEventLog(item);
      if (item.type === "job_update") {
        renderJob(item.job);
        if (item.job.status !== "running") refreshStatus();
      } else if (item.type === "capture") {
        refreshStatus();
      }
    } catch (_e) { /* ignore malformed keepalive */ }
  };
}

async function loadTools() {
  try {
    const data = await api("GET", "/api/tools");
    $("tools-json").textContent = JSON.stringify(data.tools, null, 2);
  } catch (err) {
    showAlert(err.message);
  }
}

function bindEvents() {
  document.querySelectorAll(".tab").forEach((t) => {
    t.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
      document.querySelectorAll(".tab-pane").forEach((x) => x.classList.remove("active"));
      t.classList.add("active");
      $(t.dataset.tab).classList.add("active");
    });
  });

  $("btn-refresh").addEventListener("click", scanCameras);
  $("btn-sync").addEventListener("click", refreshStatus);

  $("btn-connect").addEventListener("click", async () => {
    try {
      const idx = Number($("camera-select").value || 0);
      await api("POST", "/api/cameras/connect", { index: idx });
      await refreshStatus();
      showAlert("Camera connected", true);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-disconnect").addEventListener("click", async () => {
    try {
      await api("POST", "/api/cameras/disconnect", {});
      await refreshStatus();
      showAlert("Camera disconnected", true);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-lv-start").addEventListener("click", async () => {
    try {
      await api("POST", "/api/liveview/start", { output: $("lv-output").value });
      await refreshStatus();
    } catch (err) { showAlert(err.message); }
  });

  $("btn-lv-stop").addEventListener("click", async () => {
    try {
      await api("POST", "/api/liveview/stop", {});
      await refreshStatus();
    } catch (err) { showAlert(err.message); }
  });

  document.querySelectorAll(".focus-btn").forEach((b) => {
    b.addEventListener("click", async () => {
      try {
        const res = await api("POST", "/api/focus/drive", {
          direction: b.dataset.dir,
          speed: Number(b.dataset.speed),
          steps: 1,
        });
        if (res.focus) renderFocus(res.focus);
      } catch (err) { showAlert(err.message); }
    });
  });

  $("btn-af").addEventListener("click", async () => {
    try {
      const res = await api("POST", "/api/focus/af", {});
      if (res.focus) renderFocus(res.focus);
      showAlert("Autofocus completed (relative tracker reset to 0)", true);
    } catch (err) { showAlert(err.message); }
  });

  const slider = $("focus-slider");
  slider.addEventListener("input", () => {
    state.focusDragging = true;
    const target = Number(slider.value);
    const delta = target - state.focus.position;
    const dir = delta > 0 ? `Far +${delta}` : (delta < 0 ? `Near ${delta}` : "no change");
    const sign = target > 0 ? "+" : "";
    $("focus-pos-val").textContent = `${sign}${target} (${dir})`;
  });
  slider.addEventListener("change", async () => {
    state.focusDragging = false;
    const target = Number(slider.value);
    try {
      const res = await api("POST", "/api/focus/seek", { target, max_speed: 3 });
      if (res.focus) renderFocus(res.focus);
    } catch (err) {
      renderFocus(state.focus);
      showAlert(err.message);
    }
  });

  const markAction = async (action) => {
    try {
      const res = await api("POST", "/api/focus/mark", { action });
      if (res.focus) renderFocus(res.focus);
    } catch (err) { showAlert(err.message); }
  };
  $("btn-focus-zero").addEventListener("click", () => markAction("zero"));
  $("btn-focus-set-a").addEventListener("click", () => markAction("set_a"));
  $("btn-focus-set-b").addEventListener("click", () => markAction("set_b"));
  $("btn-focus-clear").addEventListener("click", () => markAction("clear_marks"));
  $("btn-focus-go-a").addEventListener("click", async () => {
    if (state.focus.mark_a === null) return;
    try {
      const res = await api("POST", "/api/focus/seek", { target: state.focus.mark_a, max_speed: 3 });
      if (res.focus) renderFocus(res.focus);
    } catch (err) { showAlert(err.message); }
  });
  $("btn-focus-go-b").addEventListener("click", async () => {
    if (state.focus.mark_b === null) return;
    try {
      const res = await api("POST", "/api/focus/seek", { target: state.focus.mark_b, max_speed: 3 });
      if (res.focus) renderFocus(res.focus);
    } catch (err) { showAlert(err.message); }
  });

  $("lv-viewport").addEventListener("click", async (ev) => {
    if (!state.connected || !state.liveView) return;
    const rect = ev.currentTarget.getBoundingClientRect();
    const rx = (ev.clientX - rect.left) / rect.width;
    const ry = (ev.clientY - rect.top) / rect.height;
    const marker = $("af-marker");
    marker.style.left = `${rx * 100}%`;
    marker.style.top = `${ry * 100}%`;
    marker.classList.remove("hidden");
    try {
      await api("POST", "/api/focus/point", { x: Math.round(rx * 1000), y: Math.round(ry * 1000) });
    } catch (err) { showAlert(err.message); }
  });

  $("btn-apply-exp").addEventListener("click", async () => {
    try {
      await api("POST", "/api/exposure", {
        iso: $("exp-iso").value || null,
        aperture: $("exp-av").value || null,
        shutter_speed: $("exp-tv").value || null,
        verify: true,
      });
      await refreshStatus();
      showAlert("Exposure applied and verified", true);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-apply-wb").addEventListener("click", async () => {
    try {
      const mode = $("wb-mode").value || null;
      const tempVal = $("wb-temp").value;
      await api("POST", "/api/white-balance", {
        mode,
        color_temperature_k: mode === "ColorTemp" && tempVal ? Number(tempVal) : null,
      });
      await refreshStatus();
      showAlert("White balance applied", true);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-shoot").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/capture/shoot", {
        save_to: $("cap-save-to").value,
        mode: $("cap-mode").value,
        subdir: $("cap-subdir").value,
      });
      renderGallery(data.recent_captures || []);
      showAlert(`Captured ${data.capture.files.length} file(s)`, true);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-bulb").addEventListener("click", async () => {
    try {
      const sec = Number($("bulb-sec").value || 2);
      const data = await api("POST", "/api/capture/bulb", {
        duration_seconds: sec,
        save_to: $("cap-save-to").value,
        subdir: $("cap-subdir").value,
      });
      renderGallery(data.recent_captures || []);
      showAlert(`Bulb (${sec}s) captured`, true);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-brk-add").addEventListener("click", () => {
    state.brackets.push({ name: `Bracket ${state.brackets.length + 1}`, iso: "", aperture: "", shutter_speed: "", frames: 1 });
    renderBrackets();
  });

  $("btn-brk-gen").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/workflows/brackets/generate", {
        count: Number($("brk-count").value),
        stops_step: Number($("brk-step").value),
        vary: $("brk-vary").value,
      });
      state.brackets = data.steps;
      renderBrackets();
      showAlert(`Generated ${state.brackets.length} EV brackets from live camera`, true);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-brk-validate").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/workflows/brackets/validate", {
        steps: state.brackets,
        save_to: $("cap-save-to").value,
      });
      const lines = data.results.map((r) => `${r.valid ? "OK" : "FAIL"} [${r.step_name}] ${r.issues.join("; ")}`);
      $("brk-validation").textContent = lines.join(" | ");
      showAlert(data.all_valid ? "Preflight valid" : "Some brackets failed preflight", data.all_valid);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-brk-run").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/workflows/brackets/run", {
        steps: state.brackets,
        save_to: $("cap-save-to").value,
        mode: $("cap-mode").value,
      });
      renderJob(data.job);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-fs-run").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/workflows/focus-stack/run", {
        steps: Number($("fs-steps").value),
        direction: $("fs-dir").value,
        speed: Number($("fs-speed").value),
        pulses_per_step: Number($("fs-pulses").value),
        settle_s: Number($("fs-settle").value),
        reset_focus: $("fs-reset").checked,
        force_single_drive: $("fs-single").checked,
        subdir: $("fs-subdir").value,
        save_to: $("cap-save-to").value,
      });
      renderJob(data.job);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-int-run").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/workflows/interval/run", {
        frames: Number($("int-frames").value),
        interval_s: Number($("int-sec").value),
        subdir: $("int-subdir").value,
        save_to: $("cap-save-to").value,
      });
      renderJob(data.job);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-job-cancel").addEventListener("click", async () => {
    try {
      await api("POST", "/api/jobs/cancel", {});
      showAlert("Cancel requested", true);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-card-list").addEventListener("click", async () => {
    try {
      const data = await api("GET", "/api/card/files");
      $("card-summary").textContent = `${data.count} file(s) across all volumes`;
      $("card-list").textContent = data.files
        .slice(0, 200)
        .map((f) => `[vol ${f.volume_index}] ${f.folder}/${f.filename} (${(f.size_bytes / 1e6).toFixed(2)} MB)`)
        .join("\n");
    } catch (err) { showAlert(err.message); }
  });

  $("btn-card-dl").addEventListener("click", async () => {
    try {
      const n = Number($("card-max").value || 5);
      const data = await api("POST", "/api/card/download", { max_files: n });
      await refreshStatus();
      showAlert(`Downloaded ${data.count} file(s) from card`, true);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-load-tools").addEventListener("click", loadTools);

  $("lv-preview-mode").addEventListener("change", async (e) => {
    try {
      await api("POST", "/api/liveview/preview-mode", { mode: e.target.value });
      showAlert(`Live View preview filter: ${e.target.value}`, true);
    } catch (err) {
      e.target.value = "none";
      showAlert(err.message);
    }
  });

  document.querySelectorAll(".zoom-btn").forEach((b) => {
    b.addEventListener("click", async () => {
      try {
        const z = Number(b.dataset.zoom);
        await api("POST", "/api/liveview/zoom", { zoom: z });
        showAlert(`Live View zoom set to ${z}x`, true);
      } catch (err) { showAlert(err.message); }
    });
  });

  $("btn-lv-metrics").addEventListener("click", async () => {
    try {
      const m = await api("GET", "/api/liveview/metrics");
      const parts = [`Zoom=${m.zoom}x`];
      if (m.focus_score) {
        parts.push(`Sharpness=${m.focus_score.tenengrad}`);
        parts.push(`Lap=${m.focus_score.laplacian_var}`);
        if (m.focus_score.star_hfr_px !== null) parts.push(`StarHFR=${m.focus_score.star_hfr_px}px`);
      }
      if (m.histogram) {
        parts.push(`HistMed=${m.histogram.median_pct}%`);
        parts.push(`Clip=${m.histogram.clipped_high_pct}%`);
        parts.push(`RedClip=${m.histogram.clipped_red_pct}%`);
      }
      $("lv-metrics-bar").textContent = parts.join(" | ");
    } catch (err) { showAlert(err.message); }
  });

  $("btn-ir-shoot-prep").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/imaging/ir/shoot-prep", {
        preset: $("ir-preset").value,
        output_format: $("ir-format").value,
        subdir: $("ir-subdir").value,
        mode: $("cap-mode").value,
      });
      renderGallery(data.recent_captures || []);
      const p = data.prep;
      $("ir-output-info").textContent =
        `Prepped ${p.preset}: ${p.output_path} (${p.width}x${p.height}, WB=${p.wb_multipliers.join(",")})`;
      showAlert(`IR prep complete (${p.preset})`, true);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-ir-batch").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/imaging/ir/batch", {
        input_subdir: $("ir-batch-in").value,
        output_subdir: $("ir-subdir").value,
        preset: $("ir-preset").value,
        output_format: $("ir-format").value,
      });
      renderGallery(data.recent_captures || []);
      $("ir-output-info").textContent = `Batch prepped ${data.count} RAW file(s) -> ${$("ir-subdir").value}`;
      showAlert(`Batch IR prep finished (${data.count} files)`, true);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-focus-sweep").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/imaging/focus-sweep", {
        steps: Number($("sweep-steps").value),
        direction: $("sweep-dir").value,
        speed: 2,
        pulses_per_step: 2,
      });
      renderJob(data.job);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-find-flat").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/imaging/astro/find-flat", {
        target_median_pct: Number($("flat-target").value),
      });
      const f = data.flat_exposure;
      $("astro-assist-info").textContent =
        `Flat exposure: Tv=${f.shutter_speed}, median=${f.median_pct}% (target ${f.target_pct}%, iters=${f.iterations}, ok=${f.within_tolerance})`;
      await refreshStatus();
      showAlert(`Flat shutter found: ${f.shutter_speed} (${f.median_pct}%)`, f.within_tolerance);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-astro-seq").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/imaging/astro/sequence", {
        session_name: $("astro-session").value,
        frame_type: $("astro-type").value,
        frames: Number($("astro-frames").value),
        bulb_duration_s: Number($("astro-bulb").value) || null,
        interval_s: Number($("astro-interval").value),
        mode: $("cap-mode").value,
      });
      renderJob(data.job);
    } catch (err) { showAlert(err.message); }
  });

  $("btn-astro-cal").addEventListener("click", async () => {
    try {
      const data = await api("POST", "/api/imaging/astro/calibrate", {
        session_name: $("astro-session").value,
      });
      renderGallery(data.recent_captures || []);
      const c = data.calibration;
      $("astro-cal-info").textContent =
        `Calibrated ${c.lights_count} light(s) (D=${c.darks_count}, F=${c.flats_count}, B=${c.biases_count}) -> ${c.output_dir}`;
      showAlert(`Calibrated ${c.lights_count} light(s) to 16-bit FITS`, true);
    } catch (err) { showAlert(err.message); }
  });
}

window.addEventListener("DOMContentLoaded", async () => {
  bindEvents();
  renderBrackets();
  startSse();
  await scanCameras();
  await refreshStatus();
  await loadTools();
});
