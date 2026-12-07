"use strict";

const state = {
  nodes: [],
  selectedIds: new Set(),
  liveViewOn: new Set(),
  recentCaptures: [],
  irPresetsLoaded: false,
  imagingReady: false,
};

const $ = (id) => document.getElementById(id);

function showAlert(msg, ok = false) {
  const el = $("alertBanner");
  el.textContent = msg;
  el.classList.remove("hidden", "ok");
  if (ok) el.classList.add("ok");
}

function clearAlert() {
  $("alertBanner").classList.add("hidden");
}

async function apiJson(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json();
  if (!data.ok) {
    const errMsg = (data.error && data.error.message) || `Request failed (${res.status})`;
    throw new Error(errMsg);
  }
  return data;
}

function formatGb(bytes) {
  if (typeof bytes !== "number" || bytes < 0) return "?";
  return `${(bytes / (1024 ** 3)).toFixed(1)} GB`;
}

function formatSize(bytes) {
  if (typeof bytes !== "number") return "";
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / 1024).toFixed(0)} KB`;
}

function updateSelectedBadge() {
  $("selectedCountBadge").textContent = `${state.selectedIds.size} selected`;
  $("btnFleetShoot").disabled = state.selectedIds.size === 0;
}

function renderIrPresets(presets, imaging) {
  state.imagingReady = Boolean(imaging && imaging.ready);
  const badge = $("imagingBadge");
  badge.textContent = state.imagingReady ? "Hub Imaging: ready" : "Hub Imaging: optional";
  badge.classList.remove("ok", "warn");
  badge.classList.add(state.imagingReady ? "ok" : "warn");

  if (state.irPresetsLoaded || !Array.isArray(presets)) return;
  const sel = $("fleetIrPreset");
  sel.innerHTML = '<option value="none">None (RAW only)</option>';
  for (const p of presets) {
    const opt = document.createElement("option");
    opt.value = p.name;
    opt.textContent = `${p.name} — ${p.label}`;
    if (!state.imagingReady) opt.disabled = true;
    sel.appendChild(opt);
  }
  state.irPresetsLoaded = true;
}

function syncNodeCardContents(card, node) {
  const info = node.info || {};
  const isSelected = state.selectedIds.has(node.node_id);
  card.classList.toggle("selected", isSelected);

  const chk = card.querySelector(".node-select-chk");
  if (chk) chk.checked = isSelected;

  const dot = card.querySelector(".dot");
  if (dot) {
    dot.classList.remove("on", "err");
    dot.classList.add(node.online ? "on" : "err");
  }

  const camBadge = card.querySelector(".node-cam-badge");
  if (camBadge) {
    if (!node.online) {
      camBadge.textContent = "Offline";
      camBadge.className = "badge node-cam-badge";
    } else if (info.connected) {
      camBadge.textContent = info.camera_model || "Camera connected";
      camBadge.className = "badge ok node-cam-badge";
    } else {
      camBadge.textContent = "No camera open";
      camBadge.className = "badge warn node-cam-badge";
    }
  }

  const metaEl = card.querySelector(".node-meta");
  if (metaEl) {
    const pills = [];
    pills.push(`<span class="meta-pill mono">${escapeHtml(node.url)}</span>`);
    if (node.has_token) pills.push('<span class="meta-pill">Token Auth</span>');
    if (node.online) {
      if (info.arch || info.platform) {
        pills.push(`<span class="meta-pill">${escapeHtml(info.platform || "")} ${escapeHtml(info.arch || "")}</span>`);
      }
      if (typeof info.cpu_temp_c === "number") {
        const hotClass = info.cpu_temp_c >= 72 ? "hot" : "ok";
        pills.push(`<span class="meta-pill ${hotClass}">${info.cpu_temp_c.toFixed(1)} °C</span>`);
      }
      if (typeof info.disk_free_bytes === "number") {
        pills.push(`<span class="meta-pill">${formatGb(info.disk_free_bytes)} free</span>`);
      }
      if (info.active_job_kind) {
        pills.push(`<span class="meta-pill ok">Job: ${escapeHtml(info.active_job_kind)} (${escapeHtml(info.active_job_status || "")})</span>`);
      }
    } else if (node.error) {
      pills.push(`<span class="meta-pill err">${escapeHtml(node.error)}</span>`);
    }
    metaEl.innerHTML = pills.join("");
  }

  const btnConnect = card.querySelector(".btn-node-connect");
  if (btnConnect) {
    btnConnect.classList.toggle("hidden", !node.online || Boolean(info.connected));
  }

  const btnLv = card.querySelector(".btn-node-lv");
  const lvActive = state.liveViewOn.has(node.node_id);
  if (btnLv) {
    btnLv.disabled = !node.online || !info.connected;
    btnLv.textContent = lvActive ? "Stop Live View" : "Start Live View";
  }

  const vp = card.querySelector(".node-viewport");
  if (vp) {
    const existingImg = vp.querySelector("img");
    if (lvActive && node.online && info.connected) {
      if (!existingImg) {
        vp.innerHTML = `<img alt="Live View ${escapeHtml(node.name)}" src="hub/node/${encodeURIComponent(node.node_id)}/api/liveview/stream?ts=${Date.now()}">`;
      }
    } else if (existingImg || vp.children.length === 0) {
      vp.innerHTML = `<div class="node-placeholder">${
        !node.online
          ? "Node offline"
          : !info.connected
            ? "Click Connect Cam 0 or open Full Studio"
            : "Live View stopped — click Start Live View"
      }</div>`;
    }
  }
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function buildNodeCard(node) {
  const card = document.createElement("article");
  card.className = "node-card";
  card.dataset.nodeId = node.node_id;
  card.innerHTML = `
    <div class="node-card-head">
      <div class="node-title">
        <input type="checkbox" class="node-select-chk" title="Include in synchronized capture">
        <span class="dot"></span>
        <span>${escapeHtml(node.name)}</span>
      </div>
      <div class="row">
        <span class="badge node-cam-badge">...</span>
        <button type="button" class="small-btn danger btn-node-remove" title="Remove node">&times;</button>
      </div>
    </div>
    <div class="node-meta"></div>
    <div class="node-viewport"></div>
    <div class="node-actions">
      <button type="button" class="btn-node-connect hidden">Connect Cam 0</button>
      <button type="button" class="btn-node-lv">Start Live View</button>
      <a class="btn-link" target="_blank" rel="noopener" href="hub/node/${encodeURIComponent(node.node_id)}/">Full Studio &#8599;</a>
    </div>
  `;

  card.querySelector(".node-select-chk").addEventListener("change", (ev) => {
    if (ev.target.checked) state.selectedIds.add(node.node_id);
    else state.selectedIds.delete(node.node_id);
    card.classList.toggle("selected", ev.target.checked);
    updateSelectedBadge();
  });

  card.querySelector(".btn-node-remove").addEventListener("click", async () => {
    try {
      clearAlert();
      state.liveViewOn.delete(node.node_id);
      state.selectedIds.delete(node.node_id);
      await apiJson("hub/api/nodes/remove", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ node_id: node.node_id }),
      });
      await refreshFleet();
    } catch (err) {
      showAlert(err.message);
    }
  });

  card.querySelector(".btn-node-connect").addEventListener("click", async () => {
    try {
      clearAlert();
      await apiJson(`hub/node/${encodeURIComponent(node.node_id)}/api/cameras/connect`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ index: 0 }),
      });
      showAlert(`Connected camera 0 on '${node.name}'.`, true);
      await refreshFleet();
    } catch (err) {
      showAlert(`Connect failed on '${node.name}': ${err.message}`);
    }
  });

  card.querySelector(".btn-node-lv").addEventListener("click", async () => {
    try {
      clearAlert();
      if (state.liveViewOn.has(node.node_id)) {
        state.liveViewOn.delete(node.node_id);
        await apiJson(`hub/node/${encodeURIComponent(node.node_id)}/api/liveview/stop`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
      } else {
        await apiJson(`hub/node/${encodeURIComponent(node.node_id)}/api/liveview/start`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ output: "pc" }),
        });
        state.liveViewOn.add(node.node_id);
      }
      await refreshFleet();
    } catch (err) {
      state.liveViewOn.delete(node.node_id);
      showAlert(`Live View error on '${node.name}': ${err.message}`);
    }
  });

  syncNodeCardContents(card, node);
  return card;
}

function renderFleetGrid(nodes) {
  const grid = $("fleetGrid");
  if (!nodes || nodes.length === 0) {
    grid.innerHTML = `<div class="empty-state">
      No camera nodes added yet. Start <code>edsdk-bridge node</code> on a Pi Zero 2 W and click
      <strong>Discover LAN Nodes</strong> or add its URL above.
    </div>`;
    return;
  }

  const emptyEl = grid.querySelector(".empty-state");
  if (emptyEl) emptyEl.remove();

  const activeIds = new Set(nodes.map((n) => n.node_id));
  for (const existing of Array.from(grid.querySelectorAll(".node-card"))) {
    if (!activeIds.has(existing.dataset.nodeId)) {
      existing.remove();
    }
  }

  for (const node of nodes) {
    // Auto-select newly discovered online+connected nodes if nothing selected yet
    if (node.online && node.info && node.info.connected && state.selectedIds.size === 0) {
      state.selectedIds.add(node.node_id);
    }
    let card = grid.querySelector(`.node-card[data-node-id="${CSS.escape(node.node_id)}"]`);
    if (!card) {
      card = buildNodeCard(node);
      grid.appendChild(card);
    } else {
      syncNodeCardContents(card, node);
    }
  }
  updateSelectedBadge();
}

function renderCaptures(captures) {
  const grid = $("capturesGrid");
  $("captureCountBadge").textContent = `${captures.length} file${captures.length === 1 ? "" : "s"}`;
  if (!captures.length) {
    grid.innerHTML = '<div class="muted small">No files pulled to this Hub yet.</div>';
    return;
  }
  grid.innerHTML = captures
    .map((c) => {
      const fileUrl = `hub/api/captures/file?key=${encodeURIComponent(c.key)}`;
      const thumb = c.is_jpeg
        ? `<img src="${fileUrl}" alt="${escapeHtml(c.filename)}" loading="lazy">`
        : `<span class="mono">${escapeHtml((c.filename.split(".").pop() || "RAW").toUpperCase())}</span>`;
      return `
        <div class="capture-tile">
          <div class="capture-thumb">${thumb}</div>
          <div class="capture-name">${escapeHtml(c.filename)}</div>
          <div class="row small muted">
            <span class="meta-pill">${escapeHtml(c.node_id || "")}</span>
            <span>${formatSize(c.size_bytes)}</span>
          </div>
          <div class="row small">
            <span class="mono muted">${escapeHtml((c.sha256 || "").slice(0, 10))}</span>
            <a class="btn-link small-btn" href="${fileUrl}" download="${escapeHtml(c.filename)}">Download</a>
          </div>
        </div>
      `;
    })
    .join("");
}

async function refreshFleet() {
  try {
    const data = await apiJson("hub/api/nodes");
    state.nodes = data.nodes || [];
    state.recentCaptures = data.recent_captures || [];

    const onlineCount = state.nodes.filter((n) => n.online).length;
    $("fleetBadge").textContent = `${onlineCount} / ${state.nodes.length} online`;
    const dot = $("hubDot");
    dot.classList.toggle("on", onlineCount > 0);
    $("captureRootBadge").textContent = data.capture_root || "";

    renderIrPresets(data.ir_presets || [], data.imaging);
    renderFleetGrid(state.nodes);
    renderCaptures(state.recentCaptures);
  } catch (err) {
    showAlert(`Fleet refresh error: ${err.message}`);
  }
}

async function discoverLan() {
  const btn = $("btnDiscover");
  btn.disabled = true;
  btn.textContent = "Listening (1.5s)...";
  try {
    clearAlert();
    const data = await apiJson("hub/api/nodes/discover", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ timeout_s: 1.5 }),
    });
    const list = data.discovered || [];
    const box = $("discoveredBox");
    const container = $("discoveredList");
    if (!list.length) {
      box.classList.add("hidden");
      showAlert("No edsdk-bridge nodes heard on LAN UDP beacon (port 48765). Add Tailscale/routed nodes manually by URL.");
      return;
    }
    box.classList.remove("hidden");
    container.innerHTML = "";
    for (const d of list) {
      const chip = document.createElement("div");
      chip.className = "chip";
      chip.innerHTML = `
        <strong>${escapeHtml(d.node_name)}</strong>
        <span class="mono muted">${escapeHtml(d.url)}</span>
        <span>${escapeHtml(d.camera_model || (d.connected ? "Connected" : "Idle"))}</span>
        <button type="button" class="small-btn primary">Add</button>
      `;
      chip.querySelector("button").addEventListener("click", async () => {
        try {
          await apiJson("hub/api/nodes/add", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url: d.url, name: d.node_name }),
          });
          showAlert(`Added discovered node '${d.node_name}'.`, true);
          await refreshFleet();
        } catch (err) {
          showAlert(err.message);
        }
      });
      container.appendChild(chip);
    }
    showAlert(`Found ${list.length} node(s) on LAN.`, true);
  } catch (err) {
    showAlert(`LAN discovery failed: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "Discover LAN Nodes";
  }
}

async function runFleetShoot() {
  const nodeIds = Array.from(state.selectedIds);
  if (!nodeIds.length) {
    showAlert("Select at least one camera node first.");
    return;
  }
  const btn = $("btnFleetShoot");
  btn.disabled = true;
  btn.textContent = `Triggering ${nodeIds.length} node(s)...`;
  try {
    clearAlert();
    const payload = {
      node_ids: nodeIds,
      save_to: $("fleetSaveTo").value,
      mode: $("fleetMode").value,
      subdir: $("fleetSubdir").value.trim() || "fleet_sync",
      pull_to_hub: $("chkPullToHub").checked,
      delete_from_node: $("chkDeleteFromNode").checked,
      ir_preset: $("fleetIrPreset").value,
      ir_format: $("fleetIrFormat").value,
    };
    const data = await apiJson("hub/api/fleet/shoot", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const box = $("syncResultBox");
    box.classList.remove("hidden");
    box.innerHTML = (data.results || [])
      .map((r) => {
        if (!r.ok) {
          const msg = (r.error && r.error.message) || "failed";
          return `<div><strong>${escapeHtml(r.node_id)}</strong>: <span style="color:var(--danger)">ERROR — ${escapeHtml(msg)}</span></div>`;
        }
        const pulledN = (r.pulled || []).length;
        const prunedN = (r.pruned_keys || []).length;
        const prepN = (r.prepped || []).length;
        return `<div><strong>${escapeHtml(r.node_id)}</strong>: <span style="color:var(--ok)">OK</span> — pulled ${pulledN} file(s), pruned ${prunedN} from node, IR-prepped ${prepN}</div>`;
      })
      .join("");
    showAlert(
      data.all_ok
        ? `Sync capture completed across ${data.count} node(s).`
        : `Sync capture finished with partial errors (${data.count} node(s)).`,
      Boolean(data.all_ok),
    );
    await refreshFleet();
  } catch (err) {
    showAlert(`Sync capture failed: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "Sync Shoot Selected";
    updateSelectedBadge();
  }
}

document.addEventListener("DOMContentLoaded", () => {
  $("addNodeForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      clearAlert();
      const url = $("inputNodeUrl").value.trim();
      const name = $("inputNodeName").value.trim() || undefined;
      const token = $("inputNodeToken").value.trim() || undefined;
      await apiJson("hub/api/nodes/add", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, name, token }),
      });
      $("inputNodeUrl").value = "";
      $("inputNodeName").value = "";
      $("inputNodeToken").value = "";
      showAlert(`Added node ${url}.`, true);
      await refreshFleet();
    } catch (err) {
      showAlert(err.message);
    }
  });

  $("btnDiscover").addEventListener("click", discoverLan);
  $("btnRefresh").addEventListener("click", refreshFleet);
  $("btnFleetShoot").addEventListener("click", runFleetShoot);
  $("btnSelectAll").addEventListener("click", () => {
    for (const n of state.nodes) {
      if (n.online) state.selectedIds.add(n.node_id);
    }
    renderFleetGrid(state.nodes);
  });
  $("btnSelectNone").addEventListener("click", () => {
    state.selectedIds.clear();
    renderFleetGrid(state.nodes);
  });

  refreshFleet();
  setInterval(refreshFleet, 4000);
});
