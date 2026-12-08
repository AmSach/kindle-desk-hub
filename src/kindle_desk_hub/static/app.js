const state = {
  activeMode: "spotify",
  displayOrientation: "portrait",
  lastFrameHash: "",
  activePdfFilename: "",
  activePdfPage: 0,
  activePdfTotal: 0,
};

function showToast(message) {
  const banner = document.getElementById("toastBanner");
  banner.textContent = message;
  banner.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => banner.classList.add("hidden"), 2800);
}

async function apiJson(url, options = {}) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const errText = await response.text();
    throw new Error(errText || `HTTP ${response.status}`);
  }
  return response.json();
}

function setActivePanel(mode) {
  state.activeMode = mode;
  document.querySelectorAll(".mode-pill").forEach((pill) => {
    pill.classList.toggle("active", pill.dataset.mode === mode);
  });
  document.querySelectorAll(".mode-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `panel-${mode}`);
  });
  document.getElementById("previewModeTag").textContent = mode.toUpperCase();
}

async function switchMode(mode) {
  setActivePanel(mode);
  await apiJson("/api/mode", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode }),
  });
  await refreshPreviewFrame(true);
}

function applyOrientationUI(orientation) {
  state.displayOrientation = orientation || "portrait";
  const isLandscape = state.displayOrientation !== "portrait";
  document.querySelectorAll(".orient-pill").forEach((pill) => {
    pill.classList.toggle("active", pill.dataset.orient === state.displayOrientation);
  });
  document.getElementById("kindleBezel").classList.toggle("landscape", isLandscape);
  document.getElementById("previewResolution").textContent = isLandscape ? "1448 x 1072" : "1072 x 1448";
}

async function refreshPreviewFrame(forceReload = false) {
  try {
    const meta = await apiJson("/api/kindle/meta");
    applyOrientationUI(meta.orientation || "portrait");
    document.getElementById("previewHash").textContent = meta.hash;
    document.getElementById("previewPollMs").textContent = `${meta.poll_ms} ms`;
    document.getElementById("previewModeTag").textContent = String(meta.mode || "").toUpperCase();
    if (forceReload || meta.hash !== state.lastFrameHash) {
      state.lastFrameHash = meta.hash;
      document.getElementById("kindlePreviewImg").src = `/api/kindle/preview.png?t=${Date.now()}`;
    }
  } catch (err) {
    console.error("Preview refresh failed:", err);
  }
}

async function loadStatus() {
  const data = await apiJson("/api/status");
  setActivePanel(data.active_mode);
  applyOrientationUI(data.display_orientation || "portrait");
  document.getElementById("clock24hToggle").checked = Boolean(data.clock_24h);
  document.getElementById("lanBaseUrl").textContent = data.base_url;
  document.getElementById("opdsUrl").textContent = data.opds_url;

  const liveDot = document.getElementById("liveDot");
  const connLabel = document.getElementById("kindleConnLabel");
  if (data.kindle_connected) {
    liveDot.className = "status-dot online";
    connLabel.textContent = `Kindle synced ${data.kindle_last_poll_age_s}s ago`;
  } else if (data.firewall_port_open === false) {
    liveDot.className = "status-dot idle";
    connLabel.textContent = "Firewall blocks :8787 (Run Allow_Firewall_Port_8787.bat)";
  } else {
    liveDot.className = "status-dot idle";
    connLabel.textContent = data.kindle_last_poll_age_s !== null
      ? `Last poll ${data.kindle_last_poll_age_s}s ago`
      : "Waiting for Kindle poll";
  }

  document.getElementById("spotifyDemoToggle").checked = Boolean(data.spotify_state.demo_mode);
  if (data.spotify_state.redirect_uri) {
    document.getElementById("spotifyRedirectHint").textContent = `Redirect URI: ${data.spotify_state.redirect_uri}`;
  }

  document.getElementById("lbSource").value = data.leaderboard_state.source;
  document.getElementById("lbTitle").value = data.leaderboard_state.title || "";
  document.getElementById("lbSubtitle").value = data.leaderboard_state.subtitle || "";
  document.getElementById("lbGithubQuery").value = data.leaderboard_state.github_query || "";
  document.getElementById("lbJsonUrl").value = data.leaderboard_state.json_url || "";
  document.getElementById("lbEntriesJson").value = JSON.stringify(data.leaderboard_state.entries || [], null, 2);
  toggleLeaderboardFields();

  document.getElementById("pngFitMode").value = data.png_state.fit_mode;
  document.getElementById("pngDitherToggle").checked = Boolean(data.png_state.dither_enabled);
  document.getElementById("pngSlideshowToggle").checked = Boolean(data.png_state.slideshow_enabled);
  document.getElementById("pngSlideSeconds").value = data.png_state.slideshow_seconds;
  renderPngGallery(data.png_state.files || [], data.png_state.active_filename);

  document.getElementById("pdfContrastInput").value = data.pdf_state.contrast_boost;
  renderPdfLibrary(data.pdf_state.files || [], data.pdf_state.active_filename, data.pdf_state.active_page);

  document.getElementById("kindleIpInput").value = data.kindle_device_ip || "";
  document.getElementById("kindlePortInput").value = data.kindle_push_port || 8080;

  await refreshNowPlaying();
  await refreshPreviewFrame(true);
}

async function refreshNowPlaying() {
  try {
    const np = await apiJson("/api/spotify/now-playing");
    document.getElementById("npSourceBadge").textContent = np.lyrics_source || "IDLE";
    document.getElementById("npTitle").textContent = np.track_title || "No Track";
    document.getElementById("npArtist").textContent = np.artist_name || "";
    const activeCue = (np.cues && np.active_index >= 0 && np.cues[np.active_index])
      ? np.cues[np.active_index].text
      : (np.status_notice || "Waiting for lyrics...");
    document.getElementById("npActiveLyric").textContent = activeCue;
  } catch (err) {
    console.error("Now playing fetch failed:", err);
  }
}

function toggleLeaderboardFields() {
  const source = document.getElementById("lbSource").value;
  document.getElementById("lbGithubField").classList.toggle("hidden", source !== "github");
  document.getElementById("lbJsonUrlField").classList.toggle("hidden", source !== "json_url");
  document.getElementById("lbEntriesField").classList.toggle("hidden", source !== "custom");
}

function renderPngGallery(files, activeFilename) {
  const container = document.getElementById("pngGalleryList");
  container.innerHTML = "";
  if (!files.length) {
    container.innerHTML = `<p class="muted">No images uploaded yet.</p>`;
    return;
  }
  files.forEach((fileItem) => {
    const tile = document.createElement("div");
    tile.className = `asset-tile ${fileItem.filename === activeFilename ? "selected" : ""}`;
    tile.innerHTML = `
      <img src="${fileItem.url}" alt="${fileItem.filename}" loading="lazy" />
      <div class="asset-actions">
        <span class="asset-name" title="${fileItem.filename}">${fileItem.filename}</span>
        <button class="btn-ghost btn-del" type="button">Del</button>
      </div>
      <button class="btn-secondary btn-show" type="button">Display</button>
    `;
    tile.querySelector(".btn-show").addEventListener("click", async () => {
      await apiJson("/api/pngs/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename: fileItem.filename }),
      });
      showToast(`Showing ${fileItem.filename}`);
      await loadStatus();
    });
    tile.querySelector(".btn-del").addEventListener("click", async () => {
      await apiJson(`/api/pngs/${encodeURIComponent(fileItem.filename)}`, { method: "DELETE" });
      showToast(`Deleted ${fileItem.filename}`);
      await loadStatus();
    });
    container.appendChild(tile);
  });
}

function renderPdfLibrary(files, activeFilename, activePage) {
  const container = document.getElementById("pdfLibraryList");
  container.innerHTML = "";
  const activeDoc = files.find((item) => item.filename === activeFilename) || files[0];
  if (activeDoc) {
    state.activePdfFilename = activeDoc.filename;
    state.activePdfPage = activePage || 0;
    state.activePdfTotal = activeDoc.page_count || 0;
    document.getElementById("pdfActiveName").textContent = activeDoc.filename;
    document.getElementById("pdfPageCounter").textContent = `Page ${state.activePdfPage + 1} / ${state.activePdfTotal}`;
  } else {
    state.activePdfFilename = "";
    state.activePdfPage = 0;
    state.activePdfTotal = 0;
    document.getElementById("pdfActiveName").textContent = "No PDF selected";
    document.getElementById("pdfPageCounter").textContent = "Page 0 / 0";
  }

  if (!files.length) {
    container.innerHTML = `<p class="muted">No PDFs uploaded yet.</p>`;
    return;
  }

  files.forEach((doc) => {
    const row = document.createElement("div");
    row.className = `pdf-row ${doc.filename === state.activePdfFilename ? "selected" : ""}`;
    row.innerHTML = `
      <div>
        <strong>${doc.filename}</strong>
        <div class="muted">${doc.page_count} pages</div>
      </div>
      <div class="action-row">
        <button class="btn-secondary btn-stream" type="button">Stream</button>
        <a class="btn-ghost" href="/files/pdfs/${encodeURIComponent(doc.filename)}" target="_blank">Download</a>
        <button class="btn-ghost btn-del" type="button">Del</button>
      </div>
    `;
    row.querySelector(".btn-stream").addEventListener("click", async () => {
      await apiJson("/api/pdfs/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename: doc.filename, page: 0 }),
      });
      showToast(`Streaming ${doc.filename}`);
      await loadStatus();
    });
    row.querySelector(".btn-del").addEventListener("click", async () => {
      await apiJson(`/api/pdfs/${encodeURIComponent(doc.filename)}`, { method: "DELETE" });
      showToast(`Removed ${doc.filename}`);
      await loadStatus();
    });
    container.appendChild(row);
  });
}

async function uploadFile(endpoint, fileObj) {
  const formData = new FormData();
  formData.append("file", fileObj);
  await apiJson(endpoint, { method: "POST", body: formData });
}

function wireDropzone(zoneId, inputId, endpoint, onDone) {
  const zone = document.getElementById(zoneId);
  const fileInput = document.getElementById(inputId);
  zone.addEventListener("click", () => fileInput.click());
  zone.addEventListener("dragover", (event) => {
    event.preventDefault();
    zone.classList.add("dragover");
  });
  zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
  zone.addEventListener("drop", async (event) => {
    event.preventDefault();
    zone.classList.remove("dragover");
    const dropped = event.dataTransfer.files[0];
    if (!dropped) return;
    await uploadFile(endpoint, dropped);
    showToast(`Uploaded ${dropped.name}`);
    await onDone();
  });
  fileInput.addEventListener("change", async () => {
    const selected = fileInput.files[0];
    if (!selected) return;
    await uploadFile(endpoint, selected);
    fileInput.value = "";
    showToast(`Uploaded ${selected.name}`);
    await onDone();
  });
}

function bindEvents() {
  document.querySelectorAll(".mode-pill").forEach((pill) => {
    pill.addEventListener("click", () => switchMode(pill.dataset.mode));
  });

  document.querySelectorAll(".orient-pill").forEach((pill) => {
    pill.addEventListener("click", async () => {
      const targetOrient = pill.dataset.orient;
      applyOrientationUI(targetOrient);
      await apiJson("/api/orientation", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ orientation: targetOrient }),
      });
      showToast(`Orientation: ${targetOrient.replace("_", " ")}`);
      await refreshPreviewFrame(true);
    });
  });

  document.getElementById("clock24hToggle").addEventListener("change", async (event) => {
    await apiJson("/api/orientation", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ clock_24h: event.target.checked }),
    });
    await refreshPreviewFrame(true);
  });

  document.getElementById("refreshFlashBtn").addEventListener("click", async () => {
    await apiJson("/api/kindle/refresh", { method: "POST" });
    showToast("Full screen flash queued for Kindle");
    await refreshPreviewFrame(true);
  });

  document.getElementById("spotifyDemoToggle").addEventListener("change", async (event) => {
    await apiJson("/api/spotify/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ demo_mode: event.target.checked }),
    });
    await refreshNowPlaying();
    await refreshPreviewFrame(true);
  });

  document.getElementById("saveSpotifyBtn").addEventListener("click", async () => {
    const payload = {
      demo_mode: document.getElementById("spotifyDemoToggle").checked,
    };
    const access = document.getElementById("spotifyAccessToken").value.trim();
    const spdc = document.getElementById("spotifySpDc").value.trim();
    const cid = document.getElementById("spotifyClientId").value.trim();
    const csec = document.getElementById("spotifyClientSecret").value.trim();
    if (access) payload.access_token = access;
    if (spdc) payload.sp_dc_cookie = spdc;
    if (cid) payload.client_id = cid;
    if (csec) payload.client_secret = csec;
    await apiJson("/api/spotify/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    showToast("Spotify settings saved");
    await loadStatus();
  });

  document.getElementById("lbSource").addEventListener("change", toggleLeaderboardFields);
  document.getElementById("activateLeaderboardBtn").addEventListener("click", () => switchMode("leaderboard"));
  document.getElementById("saveLeaderboardBtn").addEventListener("click", async () => {
    let entries;
    try {
      entries = JSON.parse(document.getElementById("lbEntriesJson").value || "[]");
    } catch (err) {
      showToast("Invalid leaderboard JSON");
      return;
    }
    await apiJson("/api/leaderboard/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source: document.getElementById("lbSource").value,
        title: document.getElementById("lbTitle").value,
        subtitle: document.getElementById("lbSubtitle").value,
        github_query: document.getElementById("lbGithubQuery").value,
        json_url: document.getElementById("lbJsonUrl").value,
        entries,
      }),
    });
    await switchMode("leaderboard");
    showToast("Leaderboard updated");
  });

  document.getElementById("activatePngBtn").addEventListener("click", () => switchMode("png"));
  ["pngFitMode", "pngDitherToggle", "pngSlideshowToggle", "pngSlideSeconds"].forEach((id) => {
    document.getElementById(id).addEventListener("change", async () => {
      await apiJson("/api/pngs/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          fit_mode: document.getElementById("pngFitMode").value,
          dither_enabled: document.getElementById("pngDitherToggle").checked,
          slideshow_enabled: document.getElementById("pngSlideshowToggle").checked,
          slideshow_seconds: Number(document.getElementById("pngSlideSeconds").value || 30),
        }),
      });
      await refreshPreviewFrame(true);
    });
  });

  document.getElementById("activatePdfBtn").addEventListener("click", () => switchMode("pdf"));
  document.getElementById("pdfPrevBtn").addEventListener("click", async () => {
    await apiJson("/api/pdfs/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ delta: -1 }),
    });
    await loadStatus();
  });
  document.getElementById("pdfNextBtn").addEventListener("click", async () => {
    await apiJson("/api/pdfs/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ delta: 1 }),
    });
    await loadStatus();
  });
  document.getElementById("pdfContrastInput").addEventListener("change", async (event) => {
    await apiJson("/api/pdfs/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ contrast_boost: Number(event.target.value) }),
    });
    await refreshPreviewFrame(true);
  });

  document.getElementById("saveKindleTargetBtn").addEventListener("click", async () => {
    const res = await apiJson("/api/kindle/target", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        kindle_ip: document.getElementById("kindleIpInput").value.trim(),
        kindle_port: Number(document.getElementById("kindlePortInput").value || 8080),
        brightness_level: Number(document.getElementById("kindleBrightnessInput").value),
      }),
    });
    document.getElementById("pushFeedback").textContent = res.brightness_message || "Saved Kindle IP/Port";
    showToast("Kindle push target updated");
  });

  document.getElementById("pushNowBtn").addEventListener("click", async () => {
    const res = await apiJson("/api/kindle/push-now", { method: "POST" });
    document.getElementById("pushFeedback").textContent = res.message;
    showToast(res.ok ? "Pushed frame to Kindle :8080" : res.message);
  });

  document.getElementById("discoverKindleBtn").addEventListener("click", async () => {
    const feedback = document.getElementById("pushFeedback");
    feedback.textContent = "Scanning local Wi-Fi for Kindle :8080...";
    try {
      const res = await apiJson("/api/kindle/discover", { method: "POST" });
      if (res.found && res.kindle_ip) {
        document.getElementById("kindleIpInput").value = res.kindle_ip;
      }
      feedback.textContent = res.message;
      showToast(res.found ? `Found Kindle at ${res.kindle_ip}` : "No :8080 receiver found yet");
    } catch (err) {
      feedback.textContent = `Scan failed: ${err.message}`;
      showToast("LAN scan error");
    }
  });

  wireDropzone("pngDropzone", "pngFileInput", "/api/pngs/upload", loadStatus);
  wireDropzone("pdfDropzone", "pdfFileInput", "/api/pdfs/upload", loadStatus);
}

bindEvents();
loadStatus();
setInterval(() => {
  refreshPreviewFrame(false);
  if (state.activeMode === "spotify") {
    refreshNowPlaying();
  }
}, 1400);
