"use strict";

const $ = (id) => document.getElementById(id);

function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function shorten(text, limit) {
  const s = String(text == null ? "" : text);
  if (s.length <= limit) return s;
  return s.slice(0, Math.max(0, limit - 3)).trimEnd() + "...";
}

/* Backend / yt-dlp fields can arrive as placeholder text ("NA", "None", …)
   or null — treat those as missing instead of rendering them literally. */
function displayValue(v) {
  if (v == null) return "";
  const s = String(v).trim();
  if (!s || /^(na|n\/a|none|null)$/i.test(s)) return "";
  return s;
}

const ICON = {
  image:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="8.5" cy="10" r="1.6"/><path d="M21 16l-5-5-9 8"/></svg>',
};

let snapshot = null;
let demo = false;
let demoStarted = false;
let realStarted = false;
let currentPage = "downloads";
let info = null;
let pollBusy = false;
let logsOpen = false;
let logsOffset = 0;
let logsTimer = null;
let downloadSigCache = null;
let toastTimer = null;
let clearArmed = false;
let clearTimer = null;
let updateChecking = false;
let updateCheckDone = false;
let bootUpdateChecked = false;
let updateOverride = null;
let updateOpen = false;
/* Bridges clicking "Download & install" and the first snapshot that reports
   download progress — never carries percent/progress state itself. */
let updateInstallStarting = false;
let uninstallArmed = false;
let uninstallTimer = null;
let consoleOffset = 0;
let consoleBusy = false;
let consolePollUntil = 0;
let advancedBusy = false;
let consoleDemoCleared = false;
let welcomeShown = false;
let welcomeOpen = false;
let welcomeInstallStarted = false;
let welcomeStartError = "";
let welcomeLastMessage = "";
let welcomeLogLines = [];
let lastInstallMessage = "";
const thumbCache = new Map();
const thumbPending = new Set();
let lastSigs = {};

function api() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}

/* ---------------- Demo snapshot (plain-browser QA fallback) ---------------- */

function demoSnapshot() {
  return {
    app_version: "3.0.0",
    config: {
      quality: "1080",
      container: "mp4",
      cookies_browser: "",
      last_folder: "/home/user/Videos",
      theme: "dark",
      open_after: false,
      embed_thumbnail: false,
      embed_subtitles: false,
      onboarded: false,
    },
    deps: {
      python: { name: "python", found: true, detail: "3.11.9", path: "/usr/bin/python3", version: "3.11.9" },
      webview: { name: "webview", found: true, detail: "pywebview ready", path: "", version: "5.1" },
      ffmpeg: { name: "ffmpeg", found: true, detail: "ffmpeg version 6.1.2", path: "/usr/bin/ffmpeg", version: "ffmpeg version 6.1.2" },
      ytdlp: { name: "yt-dlp", found: true, detail: "2024.10.07", path: "/usr/bin/yt-dlp", version: "2024.10.07" },
      ready: true,
    },
    deps_checking: false,
    items: [
      {
        id: 1, url: "https://www.youtube.com/watch?v=demo1", title: "Demo Song Title",
        is_playlist: false, quality: "1080", container: "mp4", status: "downloading",
        status_text: "64% · 2.4 MiB/s · remaining 00:12", percent: 64, speed: "2.4 MiB/s",
        eta: "00:12", remaining: "Demo Song Title.mp4", files: [], errors: [],
        added_at: "2026-12-09T19:00:00", thumb_path: "", date_label: "09 Dec 2026 19:00",
        save_dir: "/home/user/Videos",
      },
      {
        id: 2, url: "https://www.youtube.com/watch?v=demo2", title: "Second demo video",
        is_playlist: false, quality: "720", container: "mp4", status: "downloading",
        status_text: "23% · 1.1 MiB/s · remaining 00:48", percent: 23, speed: "1.1 MiB/s",
        eta: "00:48", remaining: "Second demo video.mp4", files: [], errors: [],
        added_at: "2026-12-09T19:02:00", thumb_path: "", date_label: "09 Dec 2026 19:02",
        save_dir: "/home/user/Videos",
      },
      {
        id: 3, url: "https://www.youtube.com/watch?v=demo3", title: "",
        is_playlist: false, quality: "1080", container: "webm", status: "queued",
        status_text: "Queued", percent: null, speed: "", eta: "", remaining: "",
        files: [], errors: [], added_at: "2026-12-09T19:04:00", thumb_path: "",
        date_label: "09 Dec 2026 19:04", save_dir: "/home/user/Videos",
      },
      {
        id: 4, url: "https://www.youtube.com/playlist?list=PLdemo", title: "Finished demo video",
        is_playlist: true, quality: "1080", container: "mp4", status: "done",
        status_text: "Finished demo video.mp4", percent: 100, speed: "", eta: "",
        remaining: "Finished demo video.mp4", files: ["/home/user/Videos/Finished demo video.mp4"],
        errors: [], added_at: "2026-12-09T18:40:00", thumb_path: "",
        date_label: "09 Dec 2026 18:40", save_dir: "/home/user/Videos",
      },
    ],
    history: [
      {
        url: "https://www.youtube.com/watch?v=demo3", title: "Finished demo video",
        filepath: "/home/user/Videos/Finished demo video.mp4", quality: "1080",
        status: "completed", size_bytes: 157286400,
        downloaded_at: "2026-12-09T18:41:00+00:00", thumb_path: "", is_playlist: true,
      },
      {
        url: "https://www.youtube.com/watch?v=demo4", title: "An older completed download",
        filepath: "/home/user/Videos/An older completed download.mp4", quality: "720",
        status: "completed", size_bytes: 52428800,
        downloaded_at: "2026-12-08T10:24:00+00:00", thumb_path: "", is_playlist: false,
      },
    ],
    install: { running: false, percent: null, message: "", error: null, done: false },
    install_state: { running: false, percent: 100, message: "All tools ready.", error: null, done: true },
    install_console: { running: true, command: "winget install --id Python.Python.3.12 ...", done: false, error: null },
    console_demo_lines: [
      "$ winget install --id Python.Python.3.12 --exact --silent",
      "Found Python 3.12 [Python.Python.3.12] Version 3.12.8",
      "Downloading https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe ...",
    ],
    update: { available: true, checking: false, current: "3.0.0", latest: "3.1.0", url: "https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/latest", notes: "## StreamGet v3.1.0\n- Added update checker\n- Install to Windows apps list", assets: ["StreamGet.exe", "StreamGet_Linux.deb"], error: null, download: { running: false, percent: null, message: "", done: false, error: null, path: "", restart_required: false } },
    install_info: { platform: "win32", installed: true, can_install: true, location: "C:\\Users\\Demo\\AppData\\Local\\Programs\\StreamGet", running_from: "C:\\Users\\Demo\\Downloads\\StreamGet.exe" },
    webview2: null,
    counts: { active: 2, completed: 1, failed: 0, queued: 1 },
  };
}

/* ---------------- Theme / toast / pages ---------------- */

function normalizeTheme(t) {
  return t === "light" ? "light" : "dark";
}

let queryTheme = null;
/* Last applied theme SETTING: "light" | "dark" | "system". Only the theme
   buttons persist a choice — boot/startReal/startDemo never write localStorage. */
let themeSetting = null;

function effectiveTheme(setting) {
  if (setting === "light" || setting === "dark") return setting;
  /* "system" (or unknown/absent): follow the OS preference instead of
     always coercing to dark. */
  try {
    if (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches) return "light";
  } catch (e) { /* ignore */ }
  return "dark";
}

function applyThemeVisual(t) {
  const n = normalizeTheme(t);
  document.documentElement.dataset.theme = n;
  $("themeLight").dataset.active = n === "light" ? "true" : "false";
  $("themeDark").dataset.active = n === "dark" ? "true" : "false";
  return n;
}

/* Apply a theme SETTING ("light"/"dark"/"system") without persisting it. */
function applyThemeSetting(setting) {
  themeSetting = setting === "light" || setting === "dark" || setting === "system" ? setting : "system";
  return applyThemeVisual(effectiveTheme(themeSetting));
}

/* Persist an explicit user choice — called only by the theme buttons. */
function applyTheme(t) {
  const n = applyThemeVisual(t);
  themeSetting = n;
  try {
    localStorage.setItem("streamget-theme", n);
  } catch (e) { /* private mode */ }
  return n;
}

/* While the active setting is "system", follow OS light/dark changes. */
function watchSystemTheme() {
  try {
    if (!window.matchMedia) return;
    const mq = window.matchMedia("(prefers-color-scheme: light)");
    const onChange = () => {
      if (themeSetting === "system") applyThemeVisual(effectiveTheme("system"));
    };
    if (mq.addEventListener) mq.addEventListener("change", onChange);
    else if (mq.addListener) mq.addListener(onChange);
  } catch (e) { /* ignore */ }
}

function themeFromQuery() {
  try {
    const v = new URLSearchParams(location.search).get("theme");
    return v === "light" || v === "dark" ? v : null;
  } catch (e) {
    return null;
  }
}

function showToast(message, isError) {
  const toast = $("toast");
  toast.textContent = message;
  toast.className = "toast show" + (isError ? " error" : "");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toast.className = "toast";
  }, 3400);
}

function showPage(name) {
  currentPage = name;
  document.querySelectorAll(".page").forEach((p) => {
    p.classList.toggle("active", p.id === "page-" + name);
  });
  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.page === name);
  });
  const scroller = document.querySelector(".content");
  if (scroller) scroller.scrollTop = 0;
  if (snapshot) renderDynamic(snapshot, true);
}

/* ---------------- Formatting helpers ---------------- */

function qualityLabel(q) {
  if (!q) return "—";
  const v = displayValue(q);
  if (!v) return "—";
  return v === "best" ? "Best" : v.replace(/p$/, "") + "p";
}

function fmtSizeMiB(bytes) {
  const n = Number(bytes) || 0;
  return (n / 1024 / 1024).toFixed(1) + " MB";
}

function fmtDate(iso) {
  const raw = displayValue(iso);
  if (!raw) return "";
  const dt = new Date(raw);
  if (isNaN(dt.getTime())) return raw.slice(0, 16).replace("T", " ");
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const pad = (v) => String(v).padStart(2, "0");
  return `${pad(dt.getDate())} ${months[dt.getMonth()]} ${dt.getFullYear()} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
}

function parentOf(path) {
  const clean = String(path || "").replace(/[\\/]+$/, "");
  const m = clean.match(/^(.*)[\\/][^\\/]*$/);
  return m ? m[1] : "";
}

function shortVersion(kind, dep) {
  if (!dep || !dep.found) return "—";
  const raw = displayValue(dep.version) || displayValue(dep.detail);
  if (!raw) return "—";
  if (kind === "ffmpeg") {
    const m = raw.match(/version\s+([^\s]+)/i);
    return m ? m[1] : shorten(raw.split(/\s+/)[0], 18);
  }
  return shorten(raw.split(/\s+/)[0], 18);
}

/* ---------------- Thumbnails ---------------- */

function loadThumb(path) {
  const a = api();
  if (!a || thumbPending.has(path)) return;
  thumbPending.add(path);
  Promise.resolve(a.get_thumb(path))
    .then((uri) => {
      thumbPending.delete(path);
      if (!uri) return;
      thumbCache.set(path, uri);
      document.querySelectorAll('[data-thumb]').forEach((el) => {
        if (el.dataset.thumb !== path) return;
        const img = document.createElement("img");
        img.className = el.className;
        img.alt = "";
        img.src = uri;
        el.replaceWith(img);
      });
    })
    .catch(() => thumbPending.delete(path));
}

function thumbHTML(path, cls) {
  if (!path) {
    return `<div class="${cls} thumb-ph" aria-hidden="true">${ICON.image}<span>No preview</span></div>`;
  }
  const uri = thumbCache.get(path);
  if (uri) return `<img class="${cls}" src="${esc(uri)}" alt="">`;
  loadThumb(path);
  return `<div class="${cls} thumb-ph" data-thumb="${esc(path)}" aria-hidden="true">${ICON.image}<span>No preview</span></div>`;
}

/* ---------------- Row builders ---------------- */

function smallBtn(action, id, label, disabled, extra, cls) {
  return `<button class="btn btn-ghost btn-sm${cls ? " " + cls : ""}" type="button" data-action="${action}" data-id="${id}"${extra || ""}${disabled ? " disabled" : ""}>${esc(label)}</button>`;
}

function pill(status, label) {
  return `<span class="pill ${esc(status)}">${esc(label)}</span>`;
}

function isPlaylistEntry(entry) {
  return Boolean(entry.is_playlist || /[?&]list=/.test(String(entry.url || "")));
}

function rowStatusClass(it) {
  return it.status === "done" ? "ok" :
    it.status === "failed" || it.status === "cancelled" ? "err" :
    it.status === "completed_with_errors" ? "warn" : "";
}

function itemRowHTML(it) {
  const title = displayValue(it.title) || shorten(it.url, 90);
  const pct = it.percent == null ? 0 : Math.max(0, Math.min(100, Number(it.percent) || 0));
  const isActive = it.status === "downloading" || it.status === "paused";
  const statusClass = rowStatusClass(it);
  const meta = `${displayValue(it.date_label)} · ${qualityLabel(it.quality)} · ${displayValue(it.container).toUpperCase()}${it.is_playlist ? " · Playlist" : ""}`;
  let actions = "";
  if (it.status === "paused") {
    actions += smallBtn("resume", it.id, "Resume", false);
  } else {
    actions += smallBtn("pause", it.id, "Pause", !isActive);
  }
  actions += smallBtn("cancel", it.id, "Cancel", !isActive);
  if (it.status === "failed" || it.status === "cancelled") {
    actions += smallBtn("retry", it.id, "Retry", false);
  }
  const hasFile = Array.isArray(it.files) && it.files.length > 0;
  actions += smallBtn("open-file", it.id, "Open file", !hasFile);
  actions += smallBtn("open-folder", it.id, "Open folder", false, ` data-folder="${esc(it.save_dir || "")}"`);
  actions += smallBtn("remove", it.id, "Remove", isActive, null, "btn-wide");
  const remaining = displayValue(it.remaining);
  const remainingLine = remaining && isActive
    ? `<div class="row-meta row-remaining">${esc(shorten(remaining, 70))}</div>` : "";
  return `
  <div class="row" data-row-id="${esc(it.id)}">
    ${thumbHTML(it.thumb_path || "", "row-thumb")}
    <div class="row-main">
      <div class="row-title" title="${esc(title)}">${esc(title)}</div>
      <div class="row-meta">${esc(meta)}</div>
      <div class="row-status ${statusClass}">${esc(it.status_text || it.status)} ${pill(it.status, it.status)}</div>
      ${remainingLine}
      <div class="row-progress progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
    </div>
    <div class="row-actions">${actions}</div>
  </div>`;
}

function historyRowHTML(entry) {
  const title = displayValue(entry.title) || shorten(entry.filepath || entry.url || "", 90) || "(unknown)";
  const dateText = fmtDate(entry.downloaded_at);
  const meta = `${dateText} · ${qualityLabel(entry.quality)} · ${entry.status || ""} · ${fmtSizeMiB(entry.size_bytes)}`;
  const filepath = String(entry.filepath || "");
  const folder = parentOf(filepath);
  const statusClass = String(entry.status || "").startsWith("completed") ? "ok" : "err";
  return `
  <div class="row">
    ${thumbHTML(entry.thumb_path || "", "row-thumb")}
    <div class="row-main">
      <div class="row-title" title="${esc(title)}">${esc(title)}</div>
      <div class="row-meta">${esc(meta)}</div>
      <div class="row-status ${statusClass}">${pill(entry.status || "", entry.status || "completed")}</div>
    </div>
    <div class="row-actions">
      <button class="btn btn-ghost btn-sm" type="button" data-action="hist-open-file" data-path="${esc(filepath)}">Open file</button>
      <button class="btn btn-ghost btn-sm" type="button" data-action="hist-open-folder" data-folder="${esc(folder)}">Open folder</button>
    </div>
  </div>`;
}

function emptyHTML(text) {
  return `<div class="empty-state">${esc(text)}</div>`;
}

/* ---------------- Renderers ---------------- */

function sigChanged(key, value) {
  const sig = JSON.stringify(value);
  if (lastSigs[key] === sig) return false;
  lastSigs[key] = sig;
  return true;
}

function renderBadges(snap) {
  const counts = snap.counts || {};
  const hist = snap.history || [];
  const completedCount = hist.filter((e) => String(e.status || "").startsWith("completed")).length;
  const playlistCount =
    (snap.items || []).filter((i) => i.is_playlist).length +
    hist.filter((e) => isPlaylistEntry(e)).length;
  const setBadge = (id, n) => {
    const el = $(id);
    if (!el) return;
    el.textContent = String(n);
    el.classList.toggle("badge-empty", !n);
  };
  setBadge("badgeDownloads", (counts.active || 0) + (counts.queued || 0));
  setBadge("badgeCompleted", completedCount || counts.completed || 0);
  setBadge("badgePlaylists", playlistCount);
}

/* Install progress lives at snapshot.install_state (legacy key: install). */
function installStateOf(snap) {
  return (snap && (snap.install_state || snap.install)) || {};
}

function renderStatusbar(snap) {
  const items = snap.items || [];
  const activeItem = items.find((i) => i.status === "downloading") || items.find((i) => i.status === "paused");
  const dot = $("engineDot");
  const statusEl = $("engineStatus");
  let dotClass = "dot";
  let statusText = "Engine Status: Ready";
  if (installStateOf(snap).running) {
    dotClass = "dot busy";
    statusText = "Engine Status: Installing tools…";
  } else if (activeItem && activeItem.status === "paused") {
    dotClass = "dot busy";
    statusText = "Engine Status: Paused";
  } else if (activeItem) {
    dotClass = "dot busy";
    statusText = "Engine Status: Downloading…";
  } else if (items.some((i) => i.status === "failed")) {
    dotClass = "dot error";
    statusText = "Engine Status: Finished with errors";
  }
  if (dot.className !== dotClass) dot.className = dotClass;
  if (statusEl.textContent !== statusText) statusEl.textContent = statusText;

  const counts = snap.counts || {};
  const completedCount = (snap.history || []).filter((e) => String(e.status || "").startsWith("completed")).length;
  const remaining = activeItem ? (activeItem.remaining || activeItem.eta || "—") : "—";
  const stats = `Speed: ${activeItem && activeItem.speed ? activeItem.speed : "—"} • Downloads Active: ${counts.active || 0} • Completed: ${completedCount || counts.completed || 0} • Remaining: ${shorten(remaining, 42)}`;
  const statsEl = $("statusStats");
  if (statsEl.textContent !== stats) statsEl.textContent = stats;
}

function renderSavePath(snap) {
  const folder = (snap.config && snap.config.last_folder) || "";
  const el = $("savePath");
  if (el.textContent !== folder) el.textContent = folder || "—";
  el.title = folder;
}

function renderToolVersions(snap) {
  const deps = snap.deps;
  const chip = $("verChip");
  const tools = $("toolVersions");
  if (!deps) {
    chip.textContent = `v${snap.app_version} • tools missing`;
    tools.textContent = "tools not installed";
    return;
  }
  const ready = Boolean(deps.ready);
  chip.textContent = `v${snap.app_version} • ${ready ? "yt-dlp + ffmpeg" : "tools missing"}`;
  const yv = shortVersion("ytdlp", deps.ytdlp);
  const fv = shortVersion("ffmpeg", deps.ffmpeg);
  const anyFound = (deps.ytdlp && deps.ytdlp.found) || (deps.ffmpeg && deps.ffmpeg.found);
  tools.textContent = anyFound ? `yt-dlp ${yv} | ffmpeg ${fv}` : "tools not installed";
}

/* Structural-only signature: percent/speed/eta/remaining change every poll,
   so those must NOT trigger a rebuild (it would destroy focus and race
   clicks). Rebuild only when the set of rows or their identity changes. */
function downloadSig(items) {
  return JSON.stringify(items.map((i) => [
    i.id, i.status, i.title || "", !!i.is_playlist, i.quality || "",
    i.container || "", (i.files || []).length, i.save_dir || "",
  ]));
}

function renderDownloads(snap) {
  const items = (snap.items || []).filter((i) =>
    ["downloading", "paused", "queued", "failed", "cancelled"].includes(i.status));
  const activeCount = (snap.items || []).filter((i) => i.status === "downloading" || i.status === "paused").length;
  $("activeCount").textContent = `(${activeCount} Active)`;
  const sig = downloadSig(items);
  if (sig !== downloadSigCache) {
    downloadSigCache = sig;
    $("downloadList").innerHTML = items.length ? items.map(itemRowHTML).join("") : emptyHTML("No downloads in progress. Paste a link above and fetch its info to start.");
    return;
  }
  /* Structure unchanged: patch the volatile bits in place. */
  if (!items.length) return;
  const list = $("downloadList");
  const rows = {};
  Array.prototype.forEach.call(list.children || [], (el) => {
    if (el && el.dataset && el.dataset.rowId != null) rows[el.dataset.rowId] = el;
  });
  items.forEach((it) => {
    const row = rows[String(it.id)];
    if (row) patchItemRow(row, it);
  });
}

/* Update a live row's progress text/width without touching its structure. */
function patchItemRow(row, it) {
  const statusEl = row.querySelector(".row-status");
  if (statusEl) {
    const pill = row.querySelector(".pill");
    const text = it.status_text || "";
    if (pill) {
      if (pill.textContent !== text) pill.textContent = text;
      const want = "pill" + (rowStatusClass(it) ? " " + rowStatusClass(it) : "");
      if (pill.className !== want) pill.className = want;
    } else if (statusEl.textContent !== text) {
      statusEl.textContent = text;
    }
  }
  const pct = it.percent == null ? 0 : Math.max(0, Math.min(100, Number(it.percent) || 0));
  const fill = row.querySelector(".row-progress .progress-fill");
  if (fill) fill.style.width = pct + "%";
  const remEl = row.querySelector(".row-remaining");
  const isActive = it.status === "downloading" || it.status === "paused";
  const remaining = displayValue(it.remaining);
  const text = remaining ? esc(shorten(remaining, 70)) : "";
  if (remEl) {
    if (text) remEl.innerHTML = text;
    else remEl.remove();
  } else if (text && isActive) {
    const meta = row.querySelector(".row-meta:not(.row-remaining)");
    const div = document.createElement("div");
    div.className = "row-meta row-remaining";
    div.innerHTML = text;
    (meta ? meta.parentNode : row).insertBefore(div, meta ? meta.nextSibling : null);
  }
}

function renderCompleted(snap) {
  const entries = (snap.history || []).filter((e) => String(e.status || "").startsWith("completed"));
  if (!sigChanged("completed", entries)) return;
  $("completedList").innerHTML = entries.length ? entries.map(historyRowHTML).join("") : emptyHTML("No completed downloads yet.");
}

function renderPlaylists(snap) {
  const items = (snap.items || []).filter((i) => i.is_playlist);
  const itemFiles = new Set();
  (snap.items || []).forEach((i) => (i.files || []).forEach((f) => itemFiles.add(String(f))));
  const entries = (snap.history || []).filter((e) => isPlaylistEntry(e) && !itemFiles.has(String(e.filepath || "")));
  const combined = { items, entries };
  if (!sigChanged("playlists", combined)) return;
  const html = items.map(itemRowHTML).join("") + entries.map(historyRowHTML).join("");
  $("playlistList").innerHTML = html || emptyHTML("No playlist downloads yet.");
}

function renderHistory(snap) {
  const entries = snap.history || [];
  if (!sigChanged("history", entries)) return;
  $("historyList").innerHTML = entries.length ? entries.map(historyRowHTML).join("") : emptyHTML("No downloads yet.");
}

function depPill(dep) {
  if (!dep) return '<span class="pill dep-pill checking">Checking</span>';
  if (dep.found === false) return '<span class="pill dep-pill missing">Missing</span>';
  const version = String(dep.version || "").trim();
  if (!dep.found || !version) return '<span class="pill dep-pill unverified">Unverified</span>';
  return '<span class="pill dep-pill ready">Ready</span>';
}

function depDetail(dep) {
  if (!dep) return "Checking…";
  if (!dep.found) return displayValue(dep.detail) || "Not found";
  const version = displayValue(dep.version).split("\n")[0];
  return shorten(version || displayValue(dep.detail) || dep.path || "", 80);
}

function renderDeps(snap) {
  const install = installStateOf(snap);
  const sigKey = {
    deps: snap.deps, checking: snap.deps_checking, webview2: snap.webview2,
    install: {
      running: install.running, percent: install.percent, error: install.error,
      done: install.done, message: install.message || "",
    },
  };
  if (sigChanged("depsinstall", sigKey)) {
    const deps = snap.deps;
    const rows = [];
    const addRow = (label, dep) => {
      rows.push(`<li class="dep-row"><span class="dep-name">${esc(label)}</span><span class="dep-detail" title="${esc(dep ? (displayValue(dep.version) || displayValue(dep.detail)) : "")}">${esc(depDetail(dep))}</span>${depPill(dep)}</li>`);
    };
    if (!deps) {
      rows.push('<li class="dep-row"><span class="dep-name">Tools</span><span class="dep-detail">Checking…</span><span class="pill dep-pill checking">Checking</span></li>');
    } else {
      addRow("Python", deps.python);
      addRow("WebView", deps.webview);
      if (snap.webview2 !== null && snap.webview2 !== undefined) {
        const wv2 = snap.webview2
          ? { found: true, version: "installed", detail: "Installed" }
          : { found: false, version: "", detail: "Not installed" };
        addRow("WebView2", wv2);
      }
      addRow("yt-dlp", deps.ytdlp);
      addRow("ffmpeg", deps.ffmpeg);
    }
    $("depList").innerHTML = rows.join("");

    const running = Boolean(install.running);
    $("installBtn").disabled = running;
    $("recheckBtn").disabled = running || Boolean(snap.deps_checking);
    $("cancelInstallBtn").classList.toggle("hidden", !running);
    const pct = install.percent;
    $("installBar").style.width = pct == null ? (running ? "100%" : "0%") : `${Math.max(0, Math.min(100, pct))}%`;
    let statusText = "";
    if (running) statusText = install.message || "Installing tools…";
    else if (install.error) statusText = `Error: ${install.error}`;
    else if (install.done) statusText = install.message || "All tools ready.";
    else if (snap.deps_checking) statusText = "Checking tools…";
    else if (deps && deps.ready) statusText = "All tools ready.";
    else if (deps) statusText = "Download the missing tools or check again.";
    $("installStatus").textContent = statusText;
  }

  const msg = install.message || "";
  if (msg && msg !== lastInstallMessage) {
    lastInstallMessage = msg;
    const logEl = $("installLog");
    logEl.textContent += (logEl.textContent ? "\n" : "") + msg;
    logEl.scrollTop = logEl.scrollHeight;
  }
}

/* ---------------- Advanced tools / install console ---------------- */

function currentInstallConsole(snap) {
  const ic = (snap && snap.install_console) || {};
  return {
    running: Boolean(ic.running),
    command: String(ic.command || ""),
    done: Boolean(ic.done),
    error: ic.error || null,
  };
}

function setAdvancedStatus(text, kind) {
  const el = $("advancedStatus");
  el.textContent = text || "";
  el.className = "dim advanced-status" + (kind ? " " + kind : "");
  el.title = text || "";
}

function renderAdvanced(snap) {
  const ic = currentInstallConsole(snap);
  const plat = currentInstallInfo(snap).platform;
  $("powershellRow").classList.toggle("hidden", !plat.startsWith("win"));
  if (demo && !consoleDemoCleared && snap && Array.isArray(snap.console_demo_lines)) {
    const el = $("installConsole");
    const text = snap.console_demo_lines.join("\n");
    if (el.textContent !== text) el.textContent = text;
  }
  if (!sigChanged("advanced", { ic, plat, busy: advancedBusy })) return;
  const running = ic.running || advancedBusy;
  $("repairToolsBtn").disabled = running;
  $("updateYtdlpBtn").disabled = running;
  $("updateFfmpegBtn").disabled = running;
  $("installPythonBtn").disabled = running;
  let pillState = "idle";
  if (ic.error) pillState = "error";
  else if (ic.running) pillState = "running";
  else if (ic.done) pillState = "done";
  const pill = $("consoleStatePill");
  pill.className = "pill console-pill " + pillState;
  pill.textContent = pillState;
  if (ic.error) setAdvancedStatus(String(ic.error), "err");
  else if (ic.done) setAdvancedStatus("Finished.", "ok");
  else if (ic.running) setAdvancedStatus("Running… (output below)", "warn");
  /* Idle with no snapshot signal: keep the last local status (e.g. an
     action error reported while the backend is idle). */
}

/* ---------------- Updates / Install StreamGet ---------------- */

const DEFAULT_UPDATE_URL = "https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/latest";
const OFFLINE_UPDATE_ERROR = "No internet connection.";

/* The backend reports a failed offline check with this exact error text;
   show it plainly (neutral toast / warning status) instead of failure styling. */
function isOfflineUpdateError(error) {
  return String(error || "").trim() === OFFLINE_UPDATE_ERROR;
}

function toastUpdateError(error) {
  if (isOfflineUpdateError(error)) {
    showToast(OFFLINE_UPDATE_ERROR);
  } else {
    showToast(shorten(`Update check failed: ${error}`, 90), true);
  }
}

/* snapshot.update.download progress block. Always present on the current
   backend; older builds omit it and any field may be null. */
function normalizeUpdateDownload(d) {
  const src = d && typeof d === "object" ? d : {};
  const pct = typeof src.percent === "number" && isFinite(src.percent) ? src.percent : null;
  return {
    running: Boolean(src.running),
    percent: pct,
    message: String(src.message == null ? "" : src.message),
    done: Boolean(src.done),
    error: src.error || null,
    path: String(src.path == null ? "" : src.path),
    restart_required: Boolean(src.restart_required),
  };
}

function normalizeUpdate(u, snap) {
  u = u || {};
  return {
    available: Boolean(u.available),
    checking: Boolean(u.checking),
    current: u.current || (snap && snap.app_version) || "3.1.0",
    latest: u.latest || null,
    url: u.url || DEFAULT_UPDATE_URL,
    notes: u.notes || "",
    assets: Array.isArray(u.assets) ? u.assets : [],
    error: u.error || null,
    download: normalizeUpdateDownload(u.download),
  };
}

function currentUpdate(snap) {
  const base = updateOverride
    ? normalizeUpdate(updateOverride, snap)
    : normalizeUpdate((snap && snap.update) || {}, snap);
  base.checking = base.checking || updateChecking;
  /* Download progress always comes from snapshot.update.download (the
     check_updates payload doesn't carry it and would mask live state). */
  if (snap && snap.update && snap.update.download !== undefined) {
    base.download = normalizeUpdateDownload(snap.update.download);
  }
  return base;
}

/* In-modal download progress: rendered straight from snapshot state on every
   render pass (the real app polls every 300 ms), so nothing is tracked here
   beyond updateInstallStarting, which only bridges the click → first snapshot
   gap with a "Starting download..." status. */
function renderUpdateDownload(u) {
  const wrap = $("updateDownloadWrap");
  if (!wrap) return;
  const d = (u && u.download) || normalizeUpdateDownload(null);
  if (d.running || d.done || d.error) updateInstallStarting = false;
  const starting = updateInstallStarting && !d.running && !d.done && !d.error;
  const active = Boolean(d.running || d.done || d.error);
  wrap.classList.toggle("hidden", !active && !updateInstallStarting);

  const bar = $("updateDownloadBar");
  if (d.running && d.percent == null) {
    /* No byte total yet: mark indeterminate (the scoped rule in styles.css
       slides it) and let the status line carry the message. */
    bar.classList.add("indeterminate");
    bar.style.width = "0%";
  } else {
    bar.classList.remove("indeterminate");
    bar.style.width = d.percent == null ? "0%" : `${Math.max(0, Math.min(100, d.percent))}%`;
  }

  const status = $("updateDownloadStatus");
  const text = d.error ? String(d.error) : starting ? "Starting download..." : d.message || "";
  status.textContent = text;
  status.className = "dim small" + (d.error ? " err" : "");

  /* Show the restart button only after a successful download that requires
     a restart; hide it otherwise (and on re-renders mid-download). */
  const restartBtn = $("updateRestartBtn");
  if (restartBtn) {
    restartBtn.classList.toggle("hidden", !(d.done && !d.error && d.restart_required));
  }

  /* Enabled again only for a retry: an error (or nothing started yet). */
  $("updateInstallBtn").disabled = Boolean(
    d.running || updateInstallStarting || (d.done && !d.error)
  );
}

function renderUpdates(snap) {
  const u = currentUpdate(snap);
  if (updateOpen) renderUpdateDownload(u);
  if (!sigChanged("updates", { u, done: updateCheckDone })) return;
  $("updateCurrent").textContent = `Current version: v${u.current}`;
  const checkBtn = $("sideCheckUpdatesBtn");
  checkBtn.disabled = u.checking;
  checkBtn.textContent = u.checking ? "Checking…" : "Check updates";
  $("openReleaseBtn").classList.toggle("hidden", !u.available);
  const status = $("updateStatus");
  let statusText = "";
  let statusClass = "dim update-status";
  if (u.error) {
    statusText = String(u.error);
    statusClass += isOfflineUpdateError(u.error) ? " warn" : " err";
  } else if (u.available && u.latest) {
    statusText = `Update available: v${u.latest} (you have v${u.current})`;
    statusClass += " warn";
  } else if (updateCheckDone && !u.checking) {
    statusText = `You are up to date (v${u.current}).`;
    statusClass += " ok";
  }
  status.textContent = statusText;
  status.className = statusClass;
  status.title = statusText;
}

function currentInstallInfo(snap) {
  const ii = (snap && snap.install_info) || {};
  return {
    platform: String(ii.platform || ""),
    installed: Boolean(ii.installed),
    can_install: Boolean(ii.can_install),
    auto: Boolean(ii.auto),
    location: String(ii.location || ""),
    running_from: String(ii.running_from || ""),
  };
}

function disarmUninstall() {
  uninstallArmed = false;
  if (uninstallTimer) clearTimeout(uninstallTimer);
  uninstallTimer = null;
  const btn = $("uninstallAppBtn");
  if (btn) {
    btn.textContent = "Uninstall";
    btn.classList.remove("btn-armed");
  }
}

function showInstallAppMsg(text) {
  const el = $("installAppMsg");
  el.textContent = text;
  el.classList.toggle("hidden", !text);
}

function renderInstallApp(snap) {
  const ii = currentInstallInfo(snap);
  /* Install happens automatically on Windows startup — this panel is
     status-only (plus Uninstall when already installed). */
  $("installAppPanel").classList.toggle("hidden", !ii.platform);
  if (!ii.platform) return;
  if (!sigChanged("installapp", ii)) return;
  disarmUninstall();
  const textEl = $("installAppText");
  const pathEl = $("installAppPath");
  const uninstallBtn = $("uninstallAppBtn");
  if (ii.installed) {
    textEl.textContent = "Installed for this user at:";
    textEl.classList.remove("dim");
    pathEl.textContent = ii.location;
    pathEl.title = ii.location;
    pathEl.classList.toggle("hidden", !ii.location);
    uninstallBtn.classList.remove("hidden");
  } else if (ii.platform.startsWith("win")) {
    textEl.textContent = "StreamGet installs automatically on next start.";
    textEl.classList.add("dim");
    pathEl.textContent = "";
    pathEl.classList.add("hidden");
    uninstallBtn.classList.add("hidden");
  } else {
    textEl.textContent = "Managed by your package manager (streamget).";
    textEl.classList.add("dim");
    pathEl.textContent = "";
    pathEl.classList.add("hidden");
    uninstallBtn.classList.add("hidden");
  }
}

/* ---------------- Welcome (first-run onboarding) ---------------- */

function depIsReady(dep) {
  return Boolean(dep && dep.found && String(dep.version || "").trim());
}

function welcomeDepsOf(snap) {
  const deps = (snap && snap.deps) || null;
  return [
    ["Python", deps && deps.python],
    ["Interface", deps && deps.webview],
    ["yt-dlp", deps && deps.ytdlp],
    ["ffmpeg", deps && deps.ffmpeg],
  ];
}

function renderWelcome(snap) {
  if (!welcomeOpen || !snap) return;
  const w = installStateOf(snap);
  const rows = welcomeDepsOf(snap);
  const allReady = rows.every(([, dep]) => depIsReady(dep));
  if (sigChanged("welcomedeeps", rows.map(([, dep]) => dep || null))) {
    $("welcomeChecklist").innerHTML = rows
      .map(
        ([label, dep]) =>
          `<li class="dep-row"><span class="dep-name">${esc(label)}</span><span class="dep-detail" title="${esc(dep ? (displayValue(dep.version) || displayValue(dep.detail)) : "")}">${esc(depDetail(dep))}</span>${depPill(dep)}</li>`
      )
      .join("");
  }
  const msg = w.message || "";
  if (msg && msg !== welcomeLastMessage) {
    welcomeLastMessage = msg;
    /* Once the run is producing output, a stale startup error must not
       outlive the failure that caused it. */
    if (w.running || w.percent != null || allReady) welcomeStartError = "";
    welcomeLogLines.push(msg);
    if (welcomeLogLines.length > 6) welcomeLogLines = welcomeLogLines.slice(-6);
    const logEl = $("welcomeLog");
    logEl.textContent = welcomeLogLines.join("\n");
    logEl.scrollTop = logEl.scrollHeight;
  }
  const bar = $("welcomeBar");
  if (w.percent == null) {
    bar.classList.toggle("indeterminate", Boolean(w.running));
    bar.style.width = w.done ? "100%" : "0%";
  } else {
    bar.classList.remove("indeterminate");
    bar.style.width = `${Math.max(0, Math.min(100, w.percent))}%`;
  }
  const statusEl = $("welcomeStatus");
  let statusText = "";
  let statusKind = "";
  if (w.error) {
    statusText = String(w.error);
    statusKind = "err";
  } else if (welcomeStartError) {
    statusText = welcomeStartError;
    statusKind = "err";
  } else if (w.running) {
    statusText = msg || "Installing…";
    statusKind = "warn";
  } else if (w.done || allReady) {
    statusText = "All set.";
    statusKind = "ok";
  } else if (msg) {
    statusText = msg;
  }
  statusEl.textContent = statusText;
  statusEl.className = "welcome-status dim" + (statusKind ? " " + statusKind : "");
  statusEl.title = statusText;
  $("welcomeCancelBtn").classList.toggle("hidden", !w.running);
  const canContinue = allReady || Boolean(w.error) || Boolean(w.done) || Boolean(welcomeStartError);
  $("welcomeContinueBtn").disabled = Boolean(w.running) || !canContinue;
  if (!welcomeInstallStarted && !demo && snap.deps && !w.running && !w.done && !w.error && !allReady) {
    welcomeInstallStarted = true;
    startWelcomeInstall();
  }
}

async function startWelcomeInstall() {
  const a = api();
  if (!a || typeof a.start_install !== "function") return;
  try {
    const res = await a.start_install();
    welcomeStartError = res && res.error ? String(res.error) : "";
  } catch (e) {
    welcomeStartError = String(e && e.message ? e.message : e);
  }
  if (snapshot) renderWelcome(snapshot);
}

function openWelcomeModal() {
  if (welcomeOpen) return;
  welcomeOpen = true;
  welcomeShown = true;
  welcomeInstallStarted = false;
  welcomeStartError = "";
  welcomeLastMessage = "";
  welcomeLogLines = [];
  $("welcomeLog").textContent = "";
  $("welcomeModal").classList.remove("hidden");
  if (snapshot) renderWelcome(snapshot);
  trapModalFocus($("welcomeModal"));
}

function closeWelcomeModal() {
  welcomeOpen = false;
  $("welcomeModal").classList.add("hidden");
  releaseModalFocus();
}

async function finishWelcome() {
  const a = api();
  if (a && !demo && typeof a.finish_onboarding === "function") {
    try {
      await a.finish_onboarding();
    } catch (e) { /* hide anyway; the flag re-checks next boot */ }
  }
  closeWelcomeModal();
  refreshNow();
}

async function cancelWelcomeInstall() {
  const a = api();
  if (!a || demo) return;
  try {
    await a.cancel_install();
  } catch (e) { /* poll refreshes */ }
}

function maybeShowWelcome() {
  if (welcomeShown || demo || !snapshot) return;
  if (snapshot.config && snapshot.config.onboarded === false) openWelcomeModal();
}

function syncSettingsInputs(snap) {
  const cfg = snap.config || {};
  const active = document.activeElement;
  const syncSelect = (id, value) => {
    const el = $(id);
    if (el && active !== el && value != null && el.value !== String(value)) el.value = String(value);
  };
  const syncCheck = (id, value) => {
    const el = $(id);
    if (el && active !== el) el.checked = Boolean(value);
  };
  syncSelect("settingsQuality", cfg.quality);
  syncSelect("settingsFormat", cfg.container);
  syncSelect("settingsCookies", cfg.cookies_browser);
  syncCheck("settingsEmbedSubs", cfg.embed_subtitles);
  syncCheck("settingsEmbedThumb", cfg.embed_thumbnail);
  syncCheck("settingsOpenAfter", cfg.open_after);
  const folderEl = $("settingsFolder");
  if (folderEl && active !== folderEl && folderEl.value !== String(cfg.last_folder || "")) {
    folderEl.value = String(cfg.last_folder || "");
  }
}

function renderDynamic(snap, force) {
  if (!snap) return;
  if (force) lastSigs = {};
  renderBadges(snap);
  renderStatusbar(snap);
  renderSavePath(snap);
  renderToolVersions(snap);
  renderDownloads(snap);
  renderCompleted(snap);
  renderPlaylists(snap);
  renderHistory(snap);
  renderDeps(snap);
  renderAdvanced(snap);
  renderWelcome(snap);
  renderUpdates(snap);
  renderInstallApp(snap);
  if (currentPage === "settings") syncSettingsInputs(snap);
}

async function refreshNow() {
  const a = api();
  if (!a || demo) {
    if (snapshot) renderDynamic(snapshot, true);
    return;
  }
  try {
    const snap = await a.get_state();
    if (snap) {
      snapshot = snap;
      renderDynamic(snap, true);
    }
  } catch (e) { /* next poll retries */ }
}

/* ---------------- Preview card / fetch ---------------- */

/* The Playlist Range controls are flat siblings inside .mode-row in
   index.html (divider, #rangeLabel, Start label/input, Stop label/input)
   with no wrapper element, so tag them once with .range-ctl and toggle
   their display instead of touching the HTML. */
function collectRangeControls() {
  if (document.querySelector(".range-ctl")) return;
  const start = $("rangeStart");
  const end = $("rangeEnd");
  const label = $("rangeLabel");
  const divider = label ? label.previousElementSibling : null;
  [
    divider,
    label,
    start ? start.previousElementSibling : null,
    start,
    end ? end.previousElementSibling : null,
    end,
  ]
    .filter(Boolean)
    .forEach((el) => el.classList.add("range-ctl"));
}

function updateModeVisibility() {
  collectRangeControls();
  const isVideo = $("modeSelect").value !== "playlist";
  document.querySelectorAll(".range-ctl").forEach((el) => {
    el.style.display = isVideo ? "none" : "";
  });
}

function syncMode() {
  const isPlaylist = $("modeSelect").value === "playlist";
  $("rangeStart").disabled = !isPlaylist;
  $("rangeEnd").disabled = !isPlaylist;
  updateModeVisibility();
  updateDownloadLabel();
}

function updateDownloadLabel() {
  const btn = $("downloadBtn");
  const isPlaylist = $("modeSelect").value === "playlist";
  if (isPlaylist) {
    btn.textContent = info && info.count ? `Download Playlist (${info.count} items)` : "Download Playlist";
  } else {
    btn.textContent = "Download Video";
  }
}

function showPreview(data) {
  $("previewCard").classList.remove("hidden");
  /* The preview now belongs to this URL: drop any range carried over from a
     previously previewed playlist so it can't silently apply here. */
  $("rangeStart").value = "1";
  $("rangeEnd").value = "";
  const fetchedUrl = displayValue(data.url) || $("urlInput").value.trim();
  info = data;
  info.url = fetchedUrl;
  $("previewTitle").textContent = displayValue(data.title) || "Untitled";
  const parts = [];
  const uploader = displayValue(data.uploader);
  if (uploader) parts.push(uploader);
  const duration = displayValue(data.duration_label);
  if (duration) parts.push(duration);
  const count = displayValue(data.count);
  if (data.count && count) parts.push(`${count} videos`);
  if (data.is_playlist) parts.push("Playlist");
  $("previewMeta").textContent = parts.join(" · ");
  const img = $("previewThumb");
  const ph = $("previewThumbPh");
  const thumbnail = displayValue(data.thumbnail);
  if (thumbnail) {
    img.src = thumbnail;
    img.hidden = false;
    ph.style.display = "none";
    img.onerror = () => {
      img.hidden = true;
      ph.style.display = "";
    };
  } else {
    img.hidden = true;
    img.removeAttribute("src");
    ph.style.display = "";
  }
  $("modeSelect").value = data.is_playlist ? "playlist" : "video";
  syncMode();
}

function hidePreview() {
  info = null;
  $("previewCard").classList.add("hidden");
}

/* The preview (and its playlist range) belongs to one URL — hide it as soon
   as the input no longer matches, so a stale preview can't be downloaded. */
function previewMatchesInput() {
  if (!info) return true;
  /* Empty/missing url (e.g. the demo sample) only matches an empty box. */
  return String(info.url == null ? "" : info.url) === $("urlInput").value.trim();
}

function invalidatePreview() {
  if (previewMatchesInput()) return;
  info = null;
  $("previewCard").classList.add("hidden");
}

async function doFetch() {
  const btn = $("fetchBtn");
  if (btn.disabled) return;
  const url = $("urlInput").value.trim();
  if (!url) {
    showToast("Enter a video or playlist link first.", true);
    return;
  }
  if (!/^https?:\/\//i.test(url)) {
    showToast("Link must start with http:// or https://.", true);
    return;
  }
  const original = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = "Fetching…";
  try {
    let result;
    const a = api();
    if (demo || !a) {
      result = {
        title: "Sample video title from URL",
        uploader: "Demo Channel",
        duration_label: "12:34",
        thumbnail: "",
        is_playlist: /[?&]list=/.test(url),
        count: /[?&]list=/.test(url) ? 12 : null,
        error: null,
      };
    } else {
      result = await a.fetch_info(url);
    }
    if (result && result.error) {
      showToast(result.error, true);
      hidePreview();
      return;
    }
    if (result) showPreview(result);
  } catch (err) {
    showToast(String(err && err.message ? err.message : err), true);
  } finally {
    btn.disabled = false;
    btn.innerHTML = original;
  }
}

async function doDownload() {
  const url = $("urlInput").value.trim();
  if (!url) {
    showToast("Enter a video or playlist link first.", true);
    return;
  }
  const a = api();
  if (demo || !a) {
    showToast("Demo mode — connect the app to download.");
    return;
  }
  /* Only send the previewed info/range when it still belongs to the URL in
     the box — otherwise playlist A's range would silently apply to B. */
  const previewOk = previewMatchesInput();
  const wantRange = $("modeSelect").value === "playlist" && previewOk;
  const btn = $("downloadBtn");
  btn.disabled = true;
  const payload = {
    url,
    quality: $("qualitySelect").value,
    container: $("formatSelect").value,
    mode: $("modeSelect").value,
    start: wantRange ? $("rangeStart").value || null : null,
    end: wantRange ? $("rangeEnd").value || null : null,
    save_dir: (snapshot && snapshot.config && snapshot.config.last_folder) || "",
    open_after: $("openAfter").checked,
    embed_thumbnail: $("embedThumb").checked,
    embed_subtitles: $("embedSubs").checked,
    info: previewOk && info
      ? { title: info.title, thumbnail: info.thumbnail, is_playlist: Boolean(info.is_playlist) }
      : null,
  };
  try {
    const result = await a.add_download(payload);
    if (result && result.error) {
      showToast(result.error, true);
      return;
    }
    await a.start_downloads();
    showToast("Added to the download list.");
    $("urlInput").value = "";
    $("rangeStart").value = "";
    $("rangeEnd").value = "";
    hidePreview();
    showPage("downloads");
    await refreshNow();
  } catch (err) {
    showToast(String(err && err.message ? err.message : err), true);
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- Modal focus management ---------------- */

const FOCUSABLE_SEL = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
let modalReturnFocus = null;
let modalTrapHandler = null;

function focusableIn(container) {
  if (!container || !container.querySelectorAll) return [];
  return Array.prototype.slice.call(container.querySelectorAll(FOCUSABLE_SEL));
}

/* Move focus into a dialog: remember the trigger, focus the first focusable
   element (or the dialog itself, which carries tabindex="-1"), and trap Tab. */
function trapModalFocus(container) {
  releaseModalFocus();
  const prev = document.activeElement;
  modalReturnFocus = prev && prev !== document.body ? prev : null;
  const first = focusableIn(container)[0];
  const target = first || container;
  if (target && typeof target.focus === "function") {
    try { target.focus(); } catch (e) { /* ignore */ }
  }
  modalTrapHandler = (e) => {
    if (e.key !== "Tab") return;
    const items = focusableIn(container);
    if (!items.length) {
      e.preventDefault();
      if (container.focus) container.focus();
      return;
    }
    const active = document.activeElement;
    const inside = container.contains ? container.contains(active) : false;
    if (!inside) {
      e.preventDefault();
      items[0].focus();
      return;
    }
    const firstEl = items[0];
    const lastEl = items[items.length - 1];
    if (e.shiftKey && active === firstEl) {
      e.preventDefault();
      lastEl.focus();
    } else if (!e.shiftKey && active === lastEl) {
      e.preventDefault();
      firstEl.focus();
    }
  };
  document.addEventListener("keydown", modalTrapHandler, true);
}

/* Remove the trap and hand focus back to whatever opened the dialog. */
function releaseModalFocus() {
  if (modalTrapHandler && document.removeEventListener) {
    document.removeEventListener("keydown", modalTrapHandler, true);
  }
  modalTrapHandler = null;
  const el = modalReturnFocus;
  modalReturnFocus = null;
  if (el && el !== document.body && typeof el.focus === "function") {
    try { el.focus(); } catch (e) { /* detached */ }
  }
}

/* ---------------- Logs modal ---------------- */

async function pollLogsOnce() {
  const a = api();
  if (!a) return;
  try {
    const res = await a.get_logs(logsOffset);
    if (!res) return;
    if (res.total < logsOffset) {
      $("logsPre").textContent = "";
      logsOffset = 0;
      const retry = await a.get_logs(0);
      if (retry && retry.lines && retry.lines.length) {
        $("logsPre").textContent = retry.lines.join("\n") + "\n";
      }
      logsOffset = retry ? retry.total : 0;
      $("logsPre").scrollTop = $("logsPre").scrollHeight;
      return;
    }
    if (res.lines && res.lines.length) {
      $("logsPre").textContent += res.lines.join("\n") + "\n";
      $("logsPre").scrollTop = $("logsPre").scrollHeight;
    }
    logsOffset = res.total;
  } catch (e) { /* keep polling */ }
}

async function openLogs() {
  $("logsModal").classList.remove("hidden");
  logsOpen = true;
  $("logsPre").textContent = "";
  logsOffset = 0;
  trapModalFocus($("logsModal"));
  if (demo || !api()) {
    $("logsPre").textContent = "Demo mode — the app log will appear here.\nDownload started: https://www.youtube.com/watch?v=demo1\nAll tools ready.";
    return;
  }
  await pollLogsOnce();
  if (!logsOpen) return; /* closed while the first fetch was in flight */
  if (logsTimer) clearInterval(logsTimer);
  logsTimer = setInterval(pollLogsOnce, 500);
}

function closeLogs() {
  logsOpen = false;
  $("logsModal").classList.add("hidden");
  if (logsTimer) {
    clearInterval(logsTimer);
    logsTimer = null;
  }
  releaseModalFocus();
}

/* ---------------- Updates modal / install app actions ---------------- */

function openUpdateModal(uOpt) {
  const u = uOpt || currentUpdate(snapshot);
  if (!u.latest) return;
  $("updateModalLine").textContent = `StreamGet v${displayValue(u.latest)} is available (you have v${displayValue(u.current)}).`;
  $("updateNotes").textContent = displayValue(u.notes);
  const assetsEl = $("updateAssets");
  if (u.assets && u.assets.length) {
    assetsEl.textContent = "Assets: " + u.assets.join(", ");
    assetsEl.classList.remove("hidden");
  } else {
    assetsEl.textContent = "";
    assetsEl.classList.add("hidden");
  }
  $("updateModal").classList.remove("hidden");
  updateOpen = true;
  renderUpdateDownload(currentUpdate(snapshot));
  trapModalFocus($("updateModal"));
}

function closeUpdateModal() {
  updateOpen = false;
  updateInstallStarting = false;
  $("updateModal").classList.add("hidden");
  releaseModalFocus();
}

function dismissUpdateModal() {
  const u = currentUpdate(snapshot);
  if (u.latest) {
    try {
      sessionStorage.setItem("updateDismissed", u.latest);
    } catch (e) { /* private mode */ }
  }
  closeUpdateModal();
}

async function openReleasePage(url) {
  const target = url || currentUpdate(snapshot).url;
  const a = api();
  if (!a || demo || typeof a.open_url !== "function") {
    showToast("Demo mode — the release page cannot be opened here.");
    return null;
  }
  try {
    const res = await a.open_url(target);
    if (res && res.error) showToast(res.error, true);
    return res;
  } catch (e) {
    showToast(String(e && e.message ? e.message : e), true);
    return null;
  }
}

/* Start the in-app download: snapshot.update.download drives all progress
   rendering from here on (see renderUpdateDownload). */
async function doInstallUpdate() {
  const a = api();
  if (demo || !a || typeof a.download_update !== "function") {
    showToast("Demo mode - updates cannot be installed here.");
    return;
  }
  const d = currentUpdate(snapshot).download;
  if (updateInstallStarting || (d && d.running)) return;
  try {
    const res = await a.download_update();
    if (res && res.error) {
      showToast(String(res.error), true);
      return;
    }
  } catch (e) {
    showToast(String(e && e.message ? e.message : e), true);
    return;
  }
  /* Accepted: show "Starting download..." right away; the next snapshot
     (polls every 300 ms) takes over with the real state. */
  updateInstallStarting = true;
  renderUpdateDownload(currentUpdate(snapshot));
}

async function doCheckUpdates() {
  if (updateChecking) return;
  if (snapshot && snapshot.update && snapshot.update.checking) return;
  const a = api();
  if (!a || demo || typeof a.check_updates !== "function") {
    showToast("Demo mode — update check is unavailable here.");
    return;
  }
  updateChecking = true;
  if (snapshot) renderUpdates(snapshot);
  try {
    const result = await a.check_updates();
    if (result) updateOverride = normalizeUpdate(result, snapshot);
    updateCheckDone = true;
    await refreshNow();
    if (result && result.available) {
      openUpdateModal(updateOverride || result);
    } else if (result && result.error) {
      toastUpdateError(result.error);
    } else if (result) {
      showToast(`You are up to date (v${currentUpdate(snapshot).current}).`);
    } else {
      showToast("Update check failed: no response.", true);
    }
  } catch (e) {
    const msg = String(e && e.message ? e.message : e) || "Could not check for updates.";
    updateOverride = normalizeUpdate({ available: false, error: msg }, snapshot);
    updateCheckDone = true;
    toastUpdateError(msg);
  } finally {
    updateChecking = false;
    if (snapshot) renderUpdates(snapshot);
  }
}

/* Silent once-per-session check after the first real snapshot: updates the
   Settings status and offers the modal unless this version was dismissed. */
async function bootUpdateCheck() {
  if (bootUpdateChecked || demo) return;
  bootUpdateChecked = true;
  const a = api();
  if (!a || typeof a.check_updates !== "function") return;
  updateChecking = true;
  if (snapshot) renderUpdates(snapshot);
  try {
    const result = await a.check_updates();
    if (!result) return;
    updateOverride = normalizeUpdate(result, snapshot);
    updateCheckDone = true;
    if (snapshot) renderUpdates(snapshot);
    if (updateOverride.available && updateOverride.latest) {
      let dismissed = null;
      try {
        dismissed = sessionStorage.getItem("updateDismissed");
      } catch (e) { /* private mode */ }
      if (dismissed !== updateOverride.latest) openUpdateModal(updateOverride);
    }
  } catch (e) {
    /* Offline etc.: status text only, no modal. */
    updateOverride = normalizeUpdate(
      { available: false, error: String(e && e.message ? e.message : e) || "Could not check for updates." },
      snapshot
    );
    updateCheckDone = true;
    if (snapshot) renderUpdates(snapshot);
  } finally {
    updateChecking = false;
    if (snapshot) renderUpdates(snapshot);
  }
}

async function doUninstallApp() {
  const btn = $("uninstallAppBtn");
  if (!uninstallArmed) {
    uninstallArmed = true;
    btn.textContent = "Click again to confirm";
    btn.classList.add("btn-armed");
    if (uninstallTimer) clearTimeout(uninstallTimer);
    uninstallTimer = setTimeout(() => {
      uninstallArmed = false;
      btn.textContent = "Uninstall";
      btn.classList.remove("btn-armed");
    }, 3000);
    return;
  }
  disarmUninstall();
  const a = api();
  if (!a || demo || typeof a.uninstall_from_apps !== "function") {
    showToast("Demo mode — uninstall is unavailable here.");
    return;
  }
  btn.disabled = true;
  try {
    const res = await a.uninstall_from_apps();
    if (res && res.ok) {
      showToast("StreamGet removed. Closing…");
      if (typeof a.close_app === "function") {
        try {
          await a.close_app();
        } catch (e) { /* closing is best-effort; the cleanup retries on exit */ }
        return;
      }
      showInstallAppMsg("You can close this window.");
    } else {
      showToast((res && res.error) || "Uninstall failed.", true);
    }
  } catch (e) {
    showToast(String(e && e.message ? e.message : e), true);
  }
  btn.disabled = false;
  refreshNow();
}

/* ---------------- Advanced tools actions / console polling ---------------- */

async function pollConsoleOnce() {
  if (consoleBusy || demo) return;
  const a = api();
  if (!a || typeof a.get_install_console !== "function") return;
  consoleBusy = true;
  try {
    const res = await a.get_install_console(consoleOffset);
    if (!res) return;
    const appendLines = (lines, total) => {
      if (lines.length) {
        const el = $("installConsole");
        el.textContent += (el.textContent ? "\n" : "") + lines.join("\n");
        el.scrollTop = el.scrollHeight;
      }
      if (typeof total === "number") consoleOffset = total;
    };
    if (typeof res.total === "number" && res.total < consoleOffset) {
      /* Console buffer was cleared/reset elsewhere: start over. */
      $("installConsole").textContent = "";
      consoleOffset = 0;
      const retry = await a.get_install_console(0);
      if (retry) appendLines(Array.isArray(retry.lines) ? retry.lines : [], retry.total);
      return;
    }
    appendLines(Array.isArray(res.lines) ? res.lines : [], res.total);
  } catch (e) { /* next tick retries */ } finally {
    consoleBusy = false;
  }
}

async function startAdvancedAction(fnName) {
  if (advancedBusy) return;
  const a = api();
  if (!a || demo || typeof a[fnName] !== "function") {
    showToast("Demo mode — this action is unavailable here.");
    return;
  }
  advancedBusy = true;
  if (snapshot) renderAdvanced(snapshot);
  try {
    const res = await a[fnName]();
    if (res && res.error) {
      setAdvancedStatus(String(res.error), "err");
    } else if (res && res.started) {
      setAdvancedStatus("Running… (output below)", "warn");
      consolePollUntil = Date.now() + 5000;
      pollConsoleOnce();
    } else if (res && res.ok && fnName === "open_powershell") {
      showToast("PowerShell opened.");
    }
  } catch (e) {
    setAdvancedStatus(String(e && e.message ? e.message : e), "err");
  } finally {
    advancedBusy = false;
    if (snapshot) renderAdvanced(snapshot);
  }
}

async function clearInstallConsole() {
  const el = $("installConsole");
  if (demo) {
    consoleDemoCleared = true;
    consoleOffset = 0;
    el.textContent = "";
    return;
  }
  const a = api();
  if (a && typeof a.clear_install_console === "function") {
    try {
      await a.clear_install_console();
    } catch (e) { /* local view still resets below */ }
  }
  consoleOffset = 0;
  el.textContent = "";
}

/* ---------------- Static control bindings ---------------- */

function bindControls() {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => showPage(btn.dataset.page));
  });
  $("settingsGearBtn").addEventListener("click", () => showPage("settings"));

  $("themeLight").addEventListener("click", async () => {
    applyTheme("light");
    const a = api();
    if (a && !demo) {
      try { await a.set_theme("light"); } catch (e) { /* local theme still applies */ }
      refreshNow();
    }
  });
  $("themeDark").addEventListener("click", async () => {
    applyTheme("dark");
    const a = api();
    if (a && !demo) {
      try { await a.set_theme("dark"); } catch (e) { /* local theme still applies */ }
      refreshNow();
    }
  });

  $("fetchBtn").addEventListener("click", doFetch);
  $("downloadBtn").addEventListener("click", doDownload);
  $("urlInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") doFetch();
  });
  $("urlInput").addEventListener("input", invalidatePreview);
  $("modeSelect").addEventListener("change", syncMode);

  $("pasteBtn").addEventListener("click", async () => {
    /* The backend exposes no paste_text method — clipboard API or hint only. */
    const fallback = async () => {
      showToast("Clipboard access is unavailable — press Ctrl+V in the URL box.", true);
    };
    if (navigator.clipboard && navigator.clipboard.readText) {
      try {
        const text = await navigator.clipboard.readText();
        if (text) {
          $("urlInput").value = text.trim();
          invalidatePreview();
          return;
        }
      } catch (e) {
        await fallback();
        return;
      }
    }
    await fallback();
  });

  $("pauseAllBtn").addEventListener("click", async () => {
    const a = api();
    if (!a || demo) return;
    try { await a.pause_all(); } catch (e) { /* refresh below */ }
    refreshNow();
  });
  $("cancelAllBtn").addEventListener("click", async () => {
    const a = api();
    if (!a || demo) return;
    try { await a.cancel_all(); } catch (e) { /* refresh below */ }
    refreshNow();
  });

  const doBrowse = async () => {
    const a = api();
    if (!a || demo) {
      showToast("Demo mode — folder browsing is unavailable here.");
      return;
    }
    try {
      const path = await a.browse_folder();
      if (path) {
        $("settingsFolder").value = path;
        await refreshNow();
      }
    } catch (e) {
      showToast(String(e && e.message ? e.message : e), true);
    }
  };
  $("browseBtn").addEventListener("click", doBrowse);
  $("settingsBrowse").addEventListener("click", doBrowse);

  const savePartial = async (payload) => {
    const a = api();
    if (!a || demo) return;
    try {
      await a.save_settings(payload);
    } catch (e) { /* config syncs on next poll */ }
  };
  $("settingsQuality").addEventListener("change", (e) => {
    $("qualitySelect").value = e.target.value;
    savePartial({ quality: e.target.value });
  });
  $("settingsFormat").addEventListener("change", (e) => {
    $("formatSelect").value = e.target.value;
    savePartial({ container: e.target.value });
  });
  $("qualitySelect").addEventListener("change", (e) => {
    $("settingsQuality").value = e.target.value;
    savePartial({ quality: e.target.value });
  });
  $("formatSelect").addEventListener("change", (e) => {
    $("settingsFormat").value = e.target.value;
    savePartial({ container: e.target.value });
  });
  $("settingsCookies").addEventListener("change", (e) => {
    savePartial({ cookies_browser: e.target.value });
  });
  $("settingsEmbedSubs").addEventListener("change", (e) => {
    $("embedSubs").checked = e.target.checked;
    savePartial({ embed_subtitles: e.target.checked });
  });
  $("settingsEmbedThumb").addEventListener("change", (e) => {
    $("embedThumb").checked = e.target.checked;
    savePartial({ embed_thumbnail: e.target.checked });
  });
  $("settingsOpenAfter").addEventListener("change", (e) => {
    $("openAfter").checked = e.target.checked;
    savePartial({ open_after: e.target.checked });
  });
  $("embedSubs").addEventListener("change", (e) => {
    $("settingsEmbedSubs").checked = e.target.checked;
    savePartial({ embed_subtitles: e.target.checked });
  });
  $("embedThumb").addEventListener("change", (e) => {
    $("settingsEmbedThumb").checked = e.target.checked;
    savePartial({ embed_thumbnail: e.target.checked });
  });
  $("openAfter").addEventListener("change", (e) => {
    $("settingsOpenAfter").checked = e.target.checked;
    savePartial({ open_after: e.target.checked });
  });
  $("settingsFolder").addEventListener("change", (e) => {
    const value = e.target.value.trim();
    if (value) savePartial({ last_folder: value });
  });

  $("recheckBtn").addEventListener("click", async () => {
    const a = api();
    if (a && !demo) {
      try { await a.start_dep_check(); } catch (e) { /* poll refreshes */ }
      setTimeout(refreshNow, 700);
    }
  });
  $("installBtn").addEventListener("click", async () => {
    const a = api();
    if (!a || demo) return;
    try { await a.start_install(); } catch (e) { /* poll refreshes */ }
    refreshNow();
  });
  $("cancelInstallBtn").addEventListener("click", async () => {
    const a = api();
    if (!a || demo) return;
    try { await a.cancel_install(); } catch (e) { /* poll refreshes */ }
    refreshNow();
  });

  $("openLogsBtn").addEventListener("click", openLogs);
  $("openLogsSideBtn").addEventListener("click", openLogs);
  $("logsCloseBtn").addEventListener("click", closeLogs);
  $("logsCloseX").addEventListener("click", closeLogs);
  $("sideCheckUpdatesBtn").addEventListener("click", doCheckUpdates);
  $("openReleaseBtn").addEventListener("click", () => openReleasePage());
  $("updateCloseX").addEventListener("click", closeUpdateModal);
  $("updateLaterBtn").addEventListener("click", dismissUpdateModal);
  $("updateOpenBtn").addEventListener("click", async () => {
    await openReleasePage();
    closeUpdateModal();
  });
  $("updateInstallBtn").addEventListener("click", doInstallUpdate);
  $("updateRestartBtn").addEventListener("click", async () => {
    const a = api();
    if (demo || !a || typeof a.restart_app !== "function") {
      showToast("Demo mode — restart is unavailable here.");
      return;
    }
    try {
      const res = await a.restart_app();
      if (res && res.error) {
        showToast(String(res.error), true);
        return;
      }
      $("updateRestartBtn").disabled = true;
      const status = $("updateDownloadStatus");
      if (status) status.textContent = "Restarting…";
    } catch (e) {
      showToast(String(e && e.message ? e.message : e), true);
    }
  });
  $("updateModal").addEventListener("click", (e) => {
    if (e.target === $("updateModal")) closeUpdateModal();
  });
  /* Welcome modal: Esc deliberately does not close it (onboarding) — only
     the Skip/Continue buttons dismiss it (see finishWelcome). */
  $("welcomeContinueBtn").addEventListener("click", finishWelcome);
  $("welcomeSkipBtn").addEventListener("click", finishWelcome);
  $("welcomeCancelBtn").addEventListener("click", cancelWelcomeInstall);
  $("uninstallAppBtn").addEventListener("click", doUninstallApp);
  $("repairToolsBtn").addEventListener("click", () => startAdvancedAction("repair_tools"));
  $("updateYtdlpBtn").addEventListener("click", () => startAdvancedAction("update_ytdlp"));
  $("updateFfmpegBtn").addEventListener("click", () => startAdvancedAction("update_ffmpeg"));
  $("installPythonBtn").addEventListener("click", () => startAdvancedAction("install_python"));
  $("openPowershellBtn").addEventListener("click", () => startAdvancedAction("open_powershell"));
  $("clearConsoleBtn").addEventListener("click", clearInstallConsole);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && logsOpen) closeLogs();
    if (e.key === "Escape" && updateOpen) closeUpdateModal();
  });

  $("clearHistoryBtn").addEventListener("click", async () => {
    const btn = $("clearHistoryBtn");
    if (!clearArmed) {
      clearArmed = true;
      btn.textContent = "Click again to confirm";
      btn.classList.add("btn-armed");
      if (clearTimer) clearTimeout(clearTimer);
      clearTimer = setTimeout(() => {
        clearArmed = false;
        btn.textContent = "Clear history";
        btn.classList.remove("btn-armed");
      }, 3000);
      return;
    }
    clearArmed = false;
    btn.textContent = "Clear history";
    btn.classList.remove("btn-armed");
    if (clearTimer) clearTimeout(clearTimer);
    const a = api();
    if (a && !demo) {
      try { await a.clear_history_api(); } catch (e) { /* poll refreshes */ }
    }
    $("historyMsg").textContent = "History cleared.";
    await refreshNow();
  });

  document.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn || btn.disabled) return;
    const action = btn.dataset.action;
    const a = api();
    if (!a || demo) {
      if (action.startsWith("hist-open") || action.startsWith("open-")) {
        showToast("Demo mode — files cannot be opened here.");
      }
      return;
    }
    try {
      if (action === "hist-open-file") {
        const res = await a.open_any(btn.dataset.path || "");
        if (res && res.error) {
          $("historyMsg").textContent = res.error;
          showToast(res.error, true);
        }
        return;
      }
      if (action === "hist-open-folder") {
        const res = await a.open_any(btn.dataset.folder || "");
        if (res && res.error) {
          $("historyMsg").textContent = res.error;
          showToast(res.error, true);
        }
        return;
      }
      const id = parseInt(btn.dataset.id, 10);
      if (action === "open-file") {
        const it = snapshot && (snapshot.items || []).find((i) => i.id === id);
        if (it && it.files && it.files[0]) {
          const res = await a.open_any(it.files[0]);
          if (res && res.error) showToast(res.error, true);
        }
        return;
      }
      if (action === "open-folder") {
        let folder = btn.dataset.folder || "";
        const it = snapshot && (snapshot.items || []).find((i) => i.id === id);
        if (it && it.files && it.files[0]) folder = parentOf(it.files[0]) || folder;
        if (folder) {
          const res = await a.open_any(folder);
          if (res && res.error) showToast(res.error, true);
        }
        return;
      }
      if (action === "pause") await a.pause_item(id);
      else if (action === "resume") await a.resume_item(id);
      else if (action === "cancel") await a.cancel_item(id);
      else if (action === "remove") await a.remove_item(id);
      else if (action === "retry") {
        await a.retry_item(id);
        showToast("Queued again.");
      }
    } catch (err) {
      showToast(String(err && err.message ? err.message : err), true);
    }
    refreshNow();
  });
}

/* ---------------- Boot ---------------- */

function syncPreviewDefaults(snap) {
  const cfg = (snap && snap.config) || {};
  if (cfg.quality) $("qualitySelect").value = String(cfg.quality);
  if (cfg.container) $("formatSelect").value = String(cfg.container);
  $("embedSubs").checked = Boolean(cfg.embed_subtitles);
  $("embedThumb").checked = Boolean(cfg.embed_thumbnail);
  $("openAfter").checked = Boolean(cfg.open_after);
}

async function startReal() {
  if (realStarted) return;
  realStarted = true;
  demo = false;
  let saved = null;
  try {
    saved = localStorage.getItem("streamget-theme");
  } catch (e) { /* ignore */ }
  try {
    snapshot = await api().get_state();
  } catch (e) {
    realStarted = false;
    setTimeout(startReal, 800);
    return;
  }
  if (queryTheme) applyThemeVisual(queryTheme);
  else if (saved) applyThemeSetting(saved);
  /* No explicit choice anywhere: adopt the backend/config theme ("system"
     resolves through the OS preference). Never persisted here. */
  else applyThemeSetting((snapshot && snapshot.config && snapshot.config.theme) || "system");
  syncPreviewDefaults(snapshot);
  renderDynamic(snapshot, true);
  maybeShowWelcome();
  bootUpdateCheck();
  setInterval(async () => {
    if (pollBusy || demo) return;
    pollBusy = true;
    try {
      const snap = await api().get_state();
      if (snap) {
        snapshot = snap;
        renderDynamic(snap);
        const ic = snap.install_console || {};
        if (ic.running || Date.now() < consolePollUntil) pollConsoleOnce();
      }
    } catch (e) { /* next tick retries */ }
    pollBusy = false;
  }, 300);
}

function startDemo() {
  if (demoStarted) return;
  demoStarted = true;
  demo = true;
  snapshot = demoSnapshot();
  let saved = null;
  try {
    saved = localStorage.getItem("streamget-theme");
  } catch (e) { /* ignore */ }
  if (queryTheme) applyThemeVisual(queryTheme);
  else applyThemeSetting(saved || (snapshot.config && snapshot.config.theme) || "system");
  syncPreviewDefaults(snapshot);
  renderDynamic(snapshot, true);
  showPreview({
    title: "Lo-fi beats to relax and study — 24/7 radio",
    uploader: "Demo Channel",
    duration_label: "12:34",
    thumbnail: "",
    is_playlist: false,
    count: null,
    error: null,
  });
  /* Demo-only QA hook for headless screenshots (startDemo never runs in the
     real app): ?page=settings opens that page, ?modal=update opens the
     update modal, ?welcome=1 opens the onboarding modal; the page may
     also be given as ?demo=settings. */
  try {
    const params = new URLSearchParams(location.search);
    const demoPage = params.get("demo");
    const page = params.get("page") || (demoPage && demoPage !== "1" ? demoPage : null);
    if (page && ["downloads", "completed", "playlists", "history", "settings"].includes(page)) {
      showPage(page);
    }
    if (params.get("modal") === "update") openUpdateModal();
    if (params.get("welcome") === "1") openWelcomeModal();
  } catch (e) { /* ignore */ }
}

function boot() {
  queryTheme = themeFromQuery();
  let saved = null;
  try {
    saved = localStorage.getItem("streamget-theme");
  } catch (e) { /* ignore */ }
  /* Visual-only during boot: never persist here, or the saved choice would be
     overwritten with "dark" before startReal/startDemo can read it back. */
  if (queryTheme) applyThemeVisual(queryTheme);
  else applyThemeSetting(saved || "system");
  watchSystemTheme();
  bindControls();
  syncMode();
  if (api()) {
    startReal();
  } else {
    window.addEventListener("pywebviewready", startReal, { once: true });
    setTimeout(() => {
      if (!api()) startDemo();
      else startReal();
    }, 1000);
  }
}

document.addEventListener("DOMContentLoaded", boot);
