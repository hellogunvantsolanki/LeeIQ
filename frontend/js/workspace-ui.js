/**
 * LeeIQ — workspace-ui.js
 * All UI controller logic for the workspace page (workspace.html):
 *   - Left-pane tab switching (Description / Scratchpad)
 *   - Tray tab switching (Testcase / Sandbox Output) & collapse
 *   - Editor fullscreen toggle & code formatting
 *   - Settings dropdown & modal tab controller
 *   - Profile form load/save & summary UI
 *   - Editor preferences load/apply
 *   - Chart.js analytics graph renderer
 *   - Scratchpad auto-save
 *   - MutationObserver for console → auto-switch output tab
 *   - MutationObserver for streak mirror on mobile
 *   - ResizeObserver for Monaco layout
 *   - Export & reset helpers
 *
 * Depends on: shared.js (currentUser, getDisplayUsername), Chart.js (CDN), Monaco (workspace.js)
 */

const LINTIQ_PREFS_KEY = "lintiq_editor_prefs_v1";
const LINTIQ_NOTES_KEY = "lintiq_workspace_notes_v1";
let lintiqChartInstance = null;
let isTrayCollapsed = false;
let isEditorFullscreen = false;

// ─── LEFT-PANE TABS ──────────────────────────────────────────────────────────
function switchLeftTab(tab) {
  const descBtn = document.getElementById("left-tab-btn-desc");
  const notesBtn = document.getElementById("left-tab-btn-notes");
  const descPanel = document.getElementById("left-tab-panel-desc");
  const notesPanel = document.getElementById("left-tab-panel-notes");
  const popPanel = document.getElementById("solve-complexity-pop");

  const activeClasses = ["font-semibold", "text-white", "bg-surface", "border-accent"];
  const inactiveClasses = ["text-gray-400", "border-transparent"];

  if (tab === "notes") {
    descPanel?.classList.add("hidden");
    popPanel?.classList.add("hidden");
    notesPanel?.classList.remove("hidden");
    descBtn?.classList.remove(...activeClasses);
    descBtn?.classList.add(...inactiveClasses);
    notesBtn?.classList.remove(...inactiveClasses);
    notesBtn?.classList.add(...activeClasses);
  } else {
    notesPanel?.classList.add("hidden");
    popPanel?.classList.add("hidden");
    descPanel?.classList.remove("hidden");
    notesBtn?.classList.remove(...activeClasses);
    notesBtn?.classList.add(...inactiveClasses);
    descBtn?.classList.remove(...inactiveClasses);
    descBtn?.classList.add(...activeClasses);
  }
}


// ─── TRAY TABS & COLLAPSE ────────────────────────────────────────────────────
function switchTrayTab(tab) {
  if (isTrayCollapsed) toggleTrayCollapse(false);

  const tcBtn = document.getElementById("tray-tab-btn-testcase");
  const outBtn = document.getElementById("tray-tab-btn-output");
  const tcPanel = document.getElementById("tray-panel-testcase");
  const outPanel = document.getElementById("tray-panel-output");
  const stdinWrapper = document.getElementById("custom-stdin-wrapper");

  if (tab === "output") {
    tcPanel?.classList.add("hidden");
    outPanel?.classList.remove("hidden");
    tcBtn?.classList.remove("font-semibold", "text-white", "border-accent");
    tcBtn?.classList.add("text-gray-400", "border-transparent");
    outBtn?.classList.remove("text-gray-400", "border-transparent");
    outBtn?.classList.add("font-semibold", "text-white", "border-accent");
  } else {
    outPanel?.classList.add("hidden");
    tcPanel?.classList.remove("hidden");
    stdinWrapper?.classList.remove("hidden");
    outBtn?.classList.remove("font-semibold", "text-white", "border-accent");
    outBtn?.classList.add("text-gray-400", "border-transparent");
    tcBtn?.classList.remove("text-gray-400", "border-transparent");
    tcBtn?.classList.add("font-semibold", "text-white", "border-accent");
  }
}

let savedTrayHeightPx = (() => {
  try {
    const v = parseInt(localStorage.getItem("lintiq_tray_height") || "", 10);
    return Number.isFinite(v) && v >= 96 ? v : 184;
  } catch {
    return 184;
  }
})();

function applyTrayHeight(px) {
  const tray = document.getElementById("workspace-tray");
  if (!tray) return;
  tray.classList.remove("h-[184px]", "h-52", "h-20");
  tray.style.height = `${px}px`;
}

function toggleTrayCollapse(forceState) {
  const tray = document.getElementById("workspace-tray");
  const body = document.getElementById("workspace-tray-body");
  const btn = document.getElementById("btn-collapse-tray");
  isTrayCollapsed = typeof forceState === "boolean" ? forceState : !isTrayCollapsed;

  if (isTrayCollapsed) {
    body?.classList.add("hidden");
    tray?.classList.remove("h-[184px]", "h-52", "h-20");
    if (tray) tray.style.height = "67px";
    if (btn) btn.textContent = "▴";
  } else {
    body?.classList.remove("hidden");
    applyTrayHeight(savedTrayHeightPx);
    if (btn) btn.textContent = "▾";
  }
  requestAnimationFrame(() => window.editor?.layout?.());
}

function initTrayVerticalResizer() {
  const handle = document.getElementById("tray-resize-handle");
  const tray = document.getElementById("workspace-tray");
  const rightPane = document.getElementById("workspace-right-pane");
  if (!handle || !tray || !rightPane) return;

  // Restore saved height on load
  if (!isTrayCollapsed && savedTrayHeightPx !== 184) {
    applyTrayHeight(savedTrayHeightPx);
  }

  let dragging = false;
  let startY = 0;
  let startHeight = 0;

  const updateDragHeight = (clientY) => {
    const paneRect = rightPane.getBoundingClientRect();
    const maxH = Math.max(220, Math.floor(paneRect.height * 0.72));
    const minH = 96;
    const nextH = Math.max(minH, Math.min(maxH, Math.round(startHeight + (startY - clientY))));

    if (isTrayCollapsed) {
      isTrayCollapsed = false;
      document.getElementById("workspace-tray-body")?.classList.remove("hidden");
      const btn = document.getElementById("btn-collapse-tray");
      if (btn) btn.textContent = "▾";
    }

    savedTrayHeightPx = nextH;
    applyTrayHeight(nextH);
    requestAnimationFrame(() => window.editor?.layout?.());
  };

  const onPointerMove = (e) => {
    if (!dragging) return;
    if (e.cancelable) e.preventDefault();
    updateDragHeight(e.clientY);
  };

  const onTouchMove = (e) => {
    if (!dragging) return;
    if (e.cancelable) e.preventDefault();
    const touch = e.touches?.[0];
    if (touch) updateDragHeight(touch.clientY);
  };

  const endDrag = () => {
    if (!dragging) return;
    dragging = false;
    tray.classList.remove("transition-none");
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
    window.removeEventListener("pointermove", onPointerMove);
    window.removeEventListener("pointerup", endDrag);
    window.removeEventListener("pointercancel", endDrag);
    window.removeEventListener("touchmove", onTouchMove, { passive: false });
    window.removeEventListener("touchend", endDrag);
    window.removeEventListener("touchcancel", endDrag);
    try {
      localStorage.setItem("lintiq_tray_height", String(savedTrayHeightPx));
    } catch {
      // Ignore storage errors
    }
    requestAnimationFrame(() => window.editor?.layout?.());
  };

  const beginDrag = (clientY) => {
    dragging = true;
    tray.classList.add("transition-none");
    startY = clientY;
    startHeight = tray.getBoundingClientRect().height;
    document.body.style.cursor = "ns-resize";
    document.body.style.userSelect = "none";
  };

  handle.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    beginDrag(e.clientY);
    window.addEventListener("pointermove", onPointerMove, { passive: false });
    window.addEventListener("pointerup", endDrag);
    window.addEventListener("pointercancel", endDrag);
  });

  handle.addEventListener(
    "touchstart",
    (e) => {
      if (e.cancelable) e.preventDefault();
      const touch = e.touches?.[0];
      if (!touch) return;
      beginDrag(touch.clientY);
      window.addEventListener("touchmove", onTouchMove, { passive: false });
      window.addEventListener("touchend", endDrag);
      window.addEventListener("touchcancel", endDrag);
    },
    { passive: false },
  );
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initTrayVerticalResizer);
} else {
  initTrayVerticalResizer();
}

// ─── EDITOR FULLSCREEN & FORMAT ──────────────────────────────────────────────
function toggleEditorFullscreen() {
  const leftPane = document.getElementById("workspace-left-pane");
  const rightPane = document.getElementById("workspace-right-pane");
  isEditorFullscreen = !isEditorFullscreen;

  if (isEditorFullscreen) {
    leftPane?.classList.add("lg:hidden");
    rightPane?.classList.remove("lg:w-[54%]", "xl:w-1/2");
    rightPane?.classList.add("lg:w-full");
  } else {
    leftPane?.classList.remove("lg:hidden");
    rightPane?.classList.remove("lg:w-full");
    rightPane?.classList.add("lg:w-[54%]", "xl:w-1/2");
  }
  requestAnimationFrame(() => window.editor?.layout?.());
}

function formatWorkspaceCode() {
  if (window.editor) {
    window.editor.getAction("editor.action.formatDocument")?.run();
  }
}

// ─── SCRATCHPAD ──────────────────────────────────────────────────────────────
const SCRATCHPAD_DEBOUNCE_MS = 500;
const SCRATCHPAD_SAVED_FLASH_MS = 2000;
let _scratchpadDebounceTimer = null;
let _scratchpadStatusResetTimer = null;
let _scratchpadBtnResetTimer = null;
let _activeScratchpadKey = null;
let _hasPendingScratchpadEdit = false;

function getWorkspaceScratchpadKey(problem = window.currentProblem) {
  let rawId = problem?.id;
  let urlMode = null;
  try {
    const params = new URLSearchParams(window.location.search);
    if (rawId === null || rawId === undefined || String(rawId).trim() === "") {
      rawId = params.get("id");
    }
    urlMode = params.get("mode");
  } catch (_) {}

  const idPart =
    rawId !== null && rawId !== undefined && String(rawId).trim() !== ""
      ? String(rawId).trim()
      : "default";

  let mode = "practice";
  if (typeof window.getWorkspaceMode === "function") {
    mode = window.getWorkspaceMode();
  } else {
    const rawMode = String(urlMode || sessionStorage.getItem("lintiq_mode") || "")
      .trim()
      .toLowerCase();
    if (rawMode === "interview") mode = "interview";
    else if (rawMode === "real_world" || rawMode === "real-world") mode = "real_world";
  }

  return mode === "practice"
    ? `leeiq_scratchpad_${idPart}`
    : `leeiq_scratchpad_${mode}_${idPart}`;
}

function setScratchpadStatus(state) {
  const statusEl = document.getElementById("workspace-notes-status");
  if (!statusEl) return;
  if (_scratchpadStatusResetTimer !== null) {
    clearTimeout(_scratchpadStatusResetTimer);
    _scratchpadStatusResetTimer = null;
  }

  if (state === "saving") {
    statusEl.textContent = "Saving...";
    statusEl.className = "text-[11px] font-mono text-gray-400 whitespace-nowrap";
  } else if (state === "saved") {
    statusEl.textContent = "✓ Saved";
    statusEl.className = "text-[11px] font-mono text-emerald-400 whitespace-nowrap";
    _scratchpadStatusResetTimer = setTimeout(() => {
      _scratchpadStatusResetTimer = null;
      setScratchpadStatus("idle");
    }, SCRATCHPAD_SAVED_FLASH_MS);
  } else {
    statusEl.textContent = "";
    statusEl.className = "text-[11px] font-mono text-gray-500 whitespace-nowrap";
  }
}

function resetSaveNotesButton() {
  if (_scratchpadBtnResetTimer !== null) {
    clearTimeout(_scratchpadBtnResetTimer);
    _scratchpadBtnResetTimer = null;
  }
  const btn = document.getElementById("btn-save-notes");
  if (!btn) return;
  btn.textContent = "Save";
  btn.className =
    "px-2 py-0.5 rounded bg-surface-container hover:bg-surface-hover border border-surface-border text-[11px] font-medium text-gray-300 hover:text-emerald-400 transition cursor-pointer";
}

function flashSaveButtonSaved() {
  if (_scratchpadBtnResetTimer !== null) {
    clearTimeout(_scratchpadBtnResetTimer);
    _scratchpadBtnResetTimer = null;
  }
  const btn = document.getElementById("btn-save-notes");
  if (!btn) return;
  btn.textContent = "✓ Saved";
  btn.className =
    "px-2 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/35 text-[11px] font-medium text-emerald-400 transition cursor-pointer";
  _scratchpadBtnResetTimer = setTimeout(() => {
    _scratchpadBtnResetTimer = null;
    resetSaveNotesButton();
  }, SCRATCHPAD_SAVED_FLASH_MS);
}

function saveWorkspaceNotes(manual = false) {
  if (_scratchpadDebounceTimer !== null) {
    clearTimeout(_scratchpadDebounceTimer);
    _scratchpadDebounceTimer = null;
  }
  _hasPendingScratchpadEdit = false;

  const el = document.getElementById("workspace-notes-input");
  if (!el) return;

  const key = _activeScratchpadKey || getWorkspaceScratchpadKey();
  _activeScratchpadKey = key;
  const val = el.value;
  try {
    if (val.length === 0) {
      localStorage.removeItem(key);
    } else {
      localStorage.setItem(key, val);
    }
  } catch (_) {}

  setScratchpadStatus("saved");
  if (manual) {
    flashSaveButtonSaved();
  }
}

function loadWorkspaceNotesForProblem(problem = window.currentProblem) {
  const el = document.getElementById("workspace-notes-input");
  if (_hasPendingScratchpadEdit || _scratchpadDebounceTimer !== null) {
    if (_scratchpadDebounceTimer !== null) {
      clearTimeout(_scratchpadDebounceTimer);
      _scratchpadDebounceTimer = null;
    }
    _hasPendingScratchpadEdit = false;
    if (el && _activeScratchpadKey) {
      try {
        if (el.value.length === 0) {
          localStorage.removeItem(_activeScratchpadKey);
        } else {
          localStorage.setItem(_activeScratchpadKey, el.value);
        }
      } catch (_) {}
    }
  }

  const nextKey = getWorkspaceScratchpadKey(problem);
  _activeScratchpadKey = nextKey;
  setScratchpadStatus("idle");
  resetSaveNotesButton();

  if (el) {
    try {
      el.value = localStorage.getItem(nextKey) || "";
    } catch (_) {
      el.value = "";
    }
  }
}

function clearWorkspaceNotes() {
  if (_scratchpadDebounceTimer !== null) {
    clearTimeout(_scratchpadDebounceTimer);
    _scratchpadDebounceTimer = null;
  }
  _hasPendingScratchpadEdit = false;

  const el = document.getElementById("workspace-notes-input");
  const key = _activeScratchpadKey || getWorkspaceScratchpadKey();
  _activeScratchpadKey = key;
  if (el) {
    el.value = "";
  }
  try {
    localStorage.removeItem(key);
  } catch (_) {}
  setScratchpadStatus("idle");
  resetSaveNotesButton();
}

// ─── SETTINGS DROPDOWN HELPERS PROVIDED BY shared.js ────────────────────────
function openSettingsAtTab(tabName) {
  closeSettingsDropdown();
  openSettingsModal();
  switchSettingsTab(tabName);
}

// ─── SETTINGS MODAL TABS ─────────────────────────────────────────────────────
function switchSettingsTab(tabName) {
  document.querySelectorAll(".settings-tab-panel").forEach(p => p.classList.add("hidden"));
  document.querySelectorAll(".settings-tab-btn").forEach(b => {
    b.classList.remove("border-emerald-500", "text-emerald-400", "font-semibold");
    b.classList.add("border-transparent", "text-zinc-400");
  });

  document.getElementById(`settings-panel-${tabName}`)?.classList.remove("hidden");
  const activeBtn = document.getElementById(`tab-btn-${tabName}`);
  if (activeBtn) {
    activeBtn.classList.remove("border-transparent", "text-zinc-400");
    activeBtn.classList.add("border-emerald-500", "text-emerald-400", "font-semibold");
  }

  if (tabName === "analytics") {
    requestAnimationFrame(() => renderLintIQActivityChart());
  }
}

function openSettingsModal() {
  document.getElementById("settings-modal")?.classList.remove("hidden");
  loadLocalProfile();
  loadEditorPrefs();
}

function closeSettingsModal() {
  document.getElementById("settings-modal")?.classList.add("hidden");
}

// ─── PROFILE FORM & SUMMARY ─────────────────────────────────────────────────
function getProfileStorageKey() {
  const uid = currentUser?.id || "guest";
  return `lintiq_user_profile_${uid}`;
}

function getMetricsStorageKey() {
  const uid = currentUser?.id || null;
  return uid ? `lintiq_user_metrics_${uid}` : null;
}

function getDefaultProfileFromAuth() {
  if (typeof window.buildDefaultProfileSettings === "function") {
    return window.buildDefaultProfileSettings(currentUser || null);
  }
  const user = currentUser || null;
  const fullName = user && typeof getDisplayUsername === "function"
    ? getDisplayUsername(user)
    : "Guest Engineer";
  return {
    full_name: fullName,
    github: "",
    email: user?.email || "",
    location: "",
    bio: "LeeIQ Bug Hunter",
    website: "",
    language: "python"
  };
}

function getDefaultLintIQMetrics() {
  return {
    labels: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    patchesSolved: [0, 0, 0, 0, 0, 0, 0],
    avgLatencyMs: [0, 0, 0, 0, 0, 0, 0],
    totalAccepted: 0,
    totalAttempts: 0,
    passRate: 0,
    bestStreak: 0
  };
}

function updateProfileSummaryUI(p) {
  const cleanName = (p.full_name || "Guest Engineer").trim();
  const el = (id) => document.getElementById(id);
  el("profile-display-name") && (el("profile-display-name").textContent = cleanName);
  el("profile-display-role") && (el("profile-display-role").textContent = (p.bio || "LeeIQ Bug Hunter").trim());
  el("profile-display-github") && (el("profile-display-github").textContent = p.github ? `@${p.github.replace(/^@/, "")}` : "");
  el("summary-location") && (el("summary-location").textContent = p.location || "Not set");

  const langMap = { python: "Python 3.11", javascript: "JavaScript (Node.js)", cpp: "C++20" };
  el("summary-lang") && (el("summary-lang").textContent = langMap[p.language] || "Python 3.11");

  const initials = cleanName.split(/\s+/).filter(Boolean).map(part => part[0]).join("").toUpperCase().slice(0, 2) || "LQ";
  el("profile-initials") && (el("profile-initials").textContent = initials);
  const headerAvatar = el("header-user-avatar");
  if (headerAvatar && currentUser) {
    if (typeof renderAvatarElement === "function") {
      renderAvatarElement(headerAvatar, initials);
    } else {
      headerAvatar.textContent = initials;
    }
  }
}

function clearModalProfileValidationErrors() {
  const fieldMap = {
    full_name: ["input-fullname", "err-fullname"],
    github: ["input-github", "err-github"],
    location: ["input-location", "err-location"],
    bio: ["input-bio", "err-bio"],
    website: ["input-website", "err-website"],
  };
  Object.values(fieldMap).forEach(([inputId, errId]) => {
    const inputEl = document.getElementById(inputId);
    const errEl = document.getElementById(errId);
    if (inputEl) inputEl.classList.remove("border-rose-500/70", "focus:border-rose-400");
    if (errEl) {
      errEl.textContent = "";
      errEl.classList.add("hidden");
    }
  });
}

function showModalProfileValidationErrors(errors) {
  const fieldMap = {
    full_name: ["input-fullname", "err-fullname"],
    github: ["input-github", "err-github"],
    location: ["input-location", "err-location"],
    bio: ["input-bio", "err-bio"],
    website: ["input-website", "err-website"],
  };
  let firstInvalid = null;
  Object.entries(errors || {}).forEach(([field, message]) => {
    const pair = fieldMap[field];
    if (!pair) return;
    const inputEl = document.getElementById(pair[0]);
    const errEl = document.getElementById(pair[1]);
    if (inputEl) {
      inputEl.classList.add("border-rose-500/70", "focus:border-rose-400");
      if (!firstInvalid) firstInvalid = inputEl;
    }
    if (errEl) {
      errEl.textContent = message;
      errEl.classList.remove("hidden");
    }
  });
  if (firstInvalid && typeof firstInvalid.focus === "function") {
    firstInvalid.focus();
  }
}

function loadLocalProfile() {
  const defaults = getDefaultProfileFromAuth();
  const saved = JSON.parse(localStorage.getItem(getProfileStorageKey()) || "null");
  const profile = saved ? { ...defaults, ...saved, email: defaults.email || saved.email || "" } : defaults;

  clearModalProfileValidationErrors();
  const el = (id) => document.getElementById(id);
  if (el("input-fullname")) el("input-fullname").value = profile.full_name || "";
  if (el("input-github")) el("input-github").value = profile.github || "";
  if (el("input-email")) {
    el("input-email").value = defaults.email || profile.email || "";
    el("input-email").readOnly = true;
    el("input-email").disabled = true;
  }
  if (el("input-location")) el("input-location").value = profile.location || "";
  if (el("input-bio")) el("input-bio").value = profile.bio || "";
  if (el("input-website")) el("input-website").value = profile.website || "";
  if (el("input-lang")) el("input-lang").value = profile.language || "python";
  updateProfileSummaryUI(profile);
}

async function saveUserProfile(event) {
  event.preventDefault();
  clearModalProfileValidationErrors();
  const statusEl = document.getElementById("profile-save-status");
  const el = (id) => document.getElementById(id);

  const rawInput = {
    full_name: el("input-fullname")?.value,
    github: el("input-github")?.value,
    location: el("input-location")?.value,
    bio: el("input-bio")?.value,
    website: el("input-website")?.value,
    language: el("input-lang")?.value || "python"
  };

  const validation =
    typeof window.validateProfileSettingsInput === "function"
      ? window.validateProfileSettingsInput(rawInput)
      : { valid: true, errors: {}, cleaned: rawInput };

  if (!validation.valid) {
    showModalProfileValidationErrors(validation.errors);
    if (statusEl) {
      statusEl.textContent = Object.values(validation.errors)[0] || "Invalid profile input.";
      statusEl.className = "text-xs font-mono text-rose-400";
    }
    return;
  }

  const verifiedEmail = currentUser?.email || "";
  let cachedUsername = "";
  try {
    const existingSaved = JSON.parse(localStorage.getItem(getProfileStorageKey()) || "null");
    if (existingSaved && typeof existingSaved.username === "string") {
      cachedUsername = existingSaved.username;
    }
  } catch (_) {}
  const payload = {
    ...validation.cleaned,
    username: validation.cleaned.username || cachedUsername || "",
    email: verifiedEmail
  };

  if (el("input-fullname")) el("input-fullname").value = payload.full_name;
  if (el("input-github")) el("input-github").value = payload.github;
  if (el("input-email")) el("input-email").value = verifiedEmail;
  if (el("input-location")) el("input-location").value = payload.location;
  if (el("input-bio")) el("input-bio").value = payload.bio;
  if (el("input-website")) el("input-website").value = payload.website;

  if (currentUser?.id && currentSession?.access_token && typeof API === "string") {
    try {
      const doFetch =
        typeof window.authenticatedFetch === "function"
          ? window.authenticatedFetch
          : fetch;
      const res = await doFetch(`${API}/api/profile/me`, {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${currentSession.access_token}`,
        },
        body: JSON.stringify({
          full_name: payload.full_name,
          ...(payload.username ? { username: payload.username } : {}),
          github_username: payload.github,
          location: payload.location,
          bio: payload.bio,
          portfolio_url: payload.website,
          preferred_language: payload.language,
        }),
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => null);
        if (statusEl) {
          statusEl.textContent = errBody?.detail || `Save failed (HTTP ${res.status})`;
          statusEl.className = "text-xs font-mono text-rose-400";
        }
        return;
      }
      const savedData = await res.json().catch(() => null);
      if (savedData?.profile?.email) {
        payload.email = savedData.profile.email;
      }
    } catch (err) {
      console.warn("Modal cloud profile save skipped:", err);
    }
  }

  localStorage.setItem(getProfileStorageKey(), JSON.stringify(payload));
  updateProfileSummaryUI(payload);

  if (statusEl) {
    statusEl.textContent = "Saved!";
    statusEl.className = "text-xs font-mono text-emerald-400";
    setTimeout(() => { statusEl.textContent = ""; }, 2000);
  }
}

// ─── EDITOR PREFERENCES ─────────────────────────────────────────────────────
function applyEditorPrefs() {
  const fontSize = parseInt(document.getElementById("pref-fontsize")?.value, 10) || 13;
  const lineHeight = Math.round(fontSize * 1.46);
  const tabSize = parseInt(document.getElementById("pref-tabsize")?.value, 10) || 4;
  const minimap = document.getElementById("pref-minimap")?.checked || false;
  const wordWrap = document.getElementById("pref-wordwrap")?.checked ? "on" : "off";
  const autoTimer = document.getElementById("pref-autotimer")?.checked ?? true;
  const astWarn = document.getElementById("pref-astwarn")?.checked ?? true;

  const valEl = document.getElementById("editor-fontsize-val");
  if (valEl) valEl.textContent = `${fontSize}px`;

  const prefs = { fontSize, tabSize, minimap, wordWrap, autoTimer, astWarn };
  localStorage.setItem(LINTIQ_PREFS_KEY, JSON.stringify(prefs));

  if (window.editor && typeof window.editor.updateOptions === "function") {
    window.editor.updateOptions({ fontSize, lineHeight, tabSize, minimap: { enabled: minimap }, wordWrap });
  }
}

function loadEditorPrefs() {
  const prefs = JSON.parse(localStorage.getItem(LINTIQ_PREFS_KEY) || "null");
  const el = (id) => document.getElementById(id);
  if (!prefs) {
    if (el("pref-fontsize")) el("pref-fontsize").value = 13;
    if (el("editor-fontsize-val")) el("editor-fontsize-val").textContent = "13px";
    return;
  }
  if (el("pref-fontsize")) el("pref-fontsize").value = prefs.fontSize || 13;
  if (el("pref-tabsize")) el("pref-tabsize").value = prefs.tabSize || 4;
  if (el("pref-minimap")) el("pref-minimap").checked = Boolean(prefs.minimap);
  if (el("pref-wordwrap")) el("pref-wordwrap").checked = prefs.wordWrap === "on";
  if (el("pref-autotimer")) el("pref-autotimer").checked = prefs.autoTimer !== false;
  if (el("pref-astwarn")) el("pref-astwarn").checked = prefs.astWarn !== false;
  applyEditorPrefs();
}

// ─── CHART.JS ANALYTICS (LAZY LOADED) ─────────────────────────────────────────
let chartJsLoadPromise = null;
function loadChartJsOnce() {
  if (typeof Chart !== "undefined") return Promise.resolve();
  if (chartJsLoadPromise) return chartJsLoadPromise;
  chartJsLoadPromise = new Promise((resolve) => {
    const prevDefine = window.define;
    const hadAmd = Boolean(prevDefine && prevDefine.amd);
    if (hadAmd) {
      try {
        window._lintiqSavedAmd = prevDefine.amd;
        prevDefine.amd = null;
      } catch (_) {}
    }
    const script = document.createElement("script");
    script.src = "https://cdn.jsdelivr.net/npm/chart.js";
    script.async = true;
    const restoreAmd = () => {
      if (hadAmd && prevDefine) {
        try {
          prevDefine.amd = window._lintiqSavedAmd;
          delete window._lintiqSavedAmd;
        } catch (_) {}
      }
      resolve();
    };
    script.onload = restoreAmd;
    script.onerror = restoreAmd;
    document.head.appendChild(script);
  });
  return chartJsLoadPromise;
}

function renderLintIQActivityChart() {
  const loggedOutEl = document.getElementById("analytics-logged-out");
  const authContentEl = document.getElementById("analytics-auth-content");
  const metricsKey = getMetricsStorageKey();

  if (!metricsKey) {
    loggedOutEl?.classList.remove("hidden");
    authContentEl?.classList.add("hidden");
    if (lintiqChartInstance) { lintiqChartInstance.destroy(); lintiqChartInstance = null; }
    return;
  }

  loggedOutEl?.classList.add("hidden");
  authContentEl?.classList.remove("hidden");

  const accountNameEl = document.getElementById("analytics-account-name");
  if (accountNameEl && typeof getDisplayUsername === "function" && currentUser) {
    accountNameEl.textContent = getDisplayUsername(currentUser);
  }

  const metrics = JSON.parse(localStorage.getItem(metricsKey) || "null") || getDefaultLintIQMetrics();
  const totalSolves = Math.max(metrics.totalAccepted || 0, typeof solves === "number" ? solves : 0);
  const bestStreak = Math.max(metrics.bestStreak || 0, typeof streak === "number" ? streak : 0);
  const latestMs = metrics.avgLatencyMs[metrics.avgLatencyMs.length - 1] || 0;

  const el = (id) => document.getElementById(id);
  if (el("stat-patches")) el("stat-patches").textContent = totalSolves;
  if (el("stat-runtime")) el("stat-runtime").textContent = `${latestMs} ms`;
  if (el("stat-accuracy")) el("stat-accuracy").textContent = `${metrics.passRate || 0}%`;
  if (el("stat-best-streak")) el("stat-best-streak").textContent = bestStreak;

  const canvas = document.getElementById("lintiq-activity-chart");
  if (!canvas) return;
  if (typeof Chart === "undefined") {
    loadChartJsOnce().then(() => {
      if (typeof Chart !== "undefined") renderLintIQActivityChart();
    });
    return;
  }
  if (lintiqChartInstance) lintiqChartInstance.destroy();

  lintiqChartInstance = new Chart(canvas.getContext("2d"), {
    type: "line",
    data: {
      labels: metrics.labels,
      datasets: [
        { label: "Bugs Patched", data: metrics.patchesSolved, borderColor: "#34d399", backgroundColor: "rgba(52, 211, 153, 0.16)", borderWidth: 2, tension: 0.35, fill: true, yAxisID: "y" },
        { label: "Exec Latency (ms)", data: metrics.avgLatencyMs, borderColor: "#38bdf8", backgroundColor: "rgba(56, 189, 248, 0.1)", borderWidth: 2, borderDash: [4, 4], tension: 0.35, fill: false, yAxisID: "y1" }
      ]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: { legend: { labels: { color: "#d4d4d8", font: { size: 11 } } } },
      scales: {
        x: { ticks: { color: "#a1a1aa", font: { size: 11 } }, grid: { color: "rgba(63, 63, 70, 0.4)" } },
        y: { type: "linear", position: "left", beginAtZero: true, ticks: { color: "#34d399", stepSize: 1, font: { size: 11 } }, grid: { color: "rgba(63, 63, 70, 0.4)" } },
        y1: { type: "linear", position: "right", beginAtZero: true, ticks: { color: "#38bdf8", font: { size: 11 } }, grid: { drawOnChartArea: false } }
      }
    }
  });
}

// ─── RESET METRICS (exportLintIQData provided by shared.js) ───────────────────
function resetLintIQMetrics() {
  const metricsKey = getMetricsStorageKey();
  if (!metricsKey) return;
  localStorage.setItem(metricsKey, JSON.stringify(getDefaultLintIQMetrics()));
  renderLintIQActivityChart();
}

// ─── SYNC HOOK ───────────────────────────────────────────────────────────────
window.syncSettingsModalAuth = function () {
  loadLocalProfile();
  const modal = document.getElementById("settings-modal");
  if (modal && !modal.classList.contains("hidden")) {
    const analyticsPanel = document.getElementById("settings-panel-analytics");
    if (analyticsPanel && !analyticsPanel.classList.contains("hidden")) {
      renderLintIQActivityChart();
    }
  }
};

// ─── DOM-READY BOOTSTRAP ─────────────────────────────────────────────────────
window.addEventListener("DOMContentLoaded", () => {
  loadEditorPrefs();

  // Scratchpad hybrid auto-save (debounced 500ms) + per-problem scoping
  const notesEl = document.getElementById("workspace-notes-input");
  if (notesEl) {
    loadWorkspaceNotesForProblem(window.currentProblem);
    notesEl.addEventListener("input", () => {
      if (!_activeScratchpadKey) {
        _activeScratchpadKey = getWorkspaceScratchpadKey();
      }
      _hasPendingScratchpadEdit = true;
      setScratchpadStatus("saving");
      if (_scratchpadDebounceTimer !== null) {
        clearTimeout(_scratchpadDebounceTimer);
      }
      _scratchpadDebounceTimer = setTimeout(() => {
        _scratchpadDebounceTimer = null;
        saveWorkspaceNotes(false);
      }, SCRATCHPAD_DEBOUNCE_MS);
    });
    const flushOnLeave = () => {
      if (_hasPendingScratchpadEdit || _scratchpadDebounceTimer !== null) {
        saveWorkspaceNotes(false);
      }
    };
    window.addEventListener("beforeunload", flushOnLeave);
    window.addEventListener("pagehide", flushOnLeave);
  }

  // Auto-switch to output tab when console content changes
  const consoleEl = document.getElementById("console-output");
  if (consoleEl && typeof MutationObserver !== "undefined") {
    let initialSkip = true;
    new MutationObserver(() => {
      if (initialSkip) { initialSkip = false; return; }
      switchTrayTab("output");
    }).observe(consoleEl, { childList: true, characterData: true, subtree: true });
  }

  // Mirror streak count to mobile badge
  const streakEl = document.getElementById("streak-count");
  const mobileStreakEl = document.getElementById("mobile-streak-mirror");
  if (streakEl && mobileStreakEl && typeof MutationObserver !== "undefined") {
    new MutationObserver(() => {
      mobileStreakEl.textContent = streakEl.textContent;
    }).observe(streakEl, { childList: true, characterData: true, subtree: true });
  }

  // Auto-layout Monaco on resize
  const editorEl = document.getElementById("editor-container");
  if (editorEl && typeof ResizeObserver !== "undefined") {
    new ResizeObserver(() => {
      if (window.editor && typeof window.editor.layout === "function") {
        window.editor.layout();
      }
    }).observe(editorEl);
  }
});

// ─── SOLVE TIME COMPLEXITY ANALYZER & POP SCREEN ────────────────────────────
let lastSolveComplexityPayload = null;

function analyzeTimeComplexity(code, language) {
  const src = String(code || "");
  const lang = String(language || "python").toLowerCase();

  // Strip comments and string literals to avoid false positives
  const cleaned = src
    .replace(/\/\*[\s\S]*?\*\//g, " ")
    .replace(/\/\/.*$/gm, " ")
    .replace(/#.*$/gm, " ")
    .replace(/(["'`])(?:\\.|(?!\1).)*\1/g, " ");

  const hasSort =
    /\.(sort|sorted)\s*\(|Arrays\.sort\s*\(|Collections\.sort\s*\(|std::sort\s*\(|sort\.Slice\s*\(|sorted\s*\(/.test(
      cleaned,
    );
  const hasBinarySearch =
    /\bbisect\b|binary_search|\bmid\s*=/.test(cleaned) &&
    />>\s*1|\/\/\s*2|\/\s*2/.test(cleaned);

  // Estimate loop nesting depth
  let maxLoopDepth = 0;
  if (lang === "python" || lang === "python3") {
    const loopStack = [];
    const lines = cleaned.split(/\r?\n/);
    for (const rawLine of lines) {
      if (!rawLine.trim()) continue;
      const indent = rawLine.match(/^(\s*)/)[1].length;
      while (loopStack.length > 0 && indent <= loopStack[loopStack.length - 1]) {
        loopStack.pop();
      }
      if (/^\s*(for|while)\b/.test(rawLine)) {
        loopStack.push(indent);
        if (loopStack.length > maxLoopDepth) maxLoopDepth = loopStack.length;
      }
    }
    if (maxLoopDepth === 0 && /\b(for\s+\w+\s+in\b)/.test(cleaned)) {
      maxLoopDepth = 1; // list/generator comprehension
    }
  } else {
    let braceDepth = 0;
    const loopBraceDepths = [];
    const lines = cleaned.split(/\r?\n/);
    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      const isLoop = /\b(for|while)\s*\(/.test(trimmed) || /\bfor\b.*\{/.test(trimmed);
      if (isLoop) {
        loopBraceDepths.push(braceDepth);
        if (loopBraceDepths.length > maxLoopDepth) maxLoopDepth = loopBraceDepths.length;
      }
      for (const ch of trimmed) {
        if (ch === "{") braceDepth += 1;
        else if (ch === "}") {
          braceDepth = Math.max(0, braceDepth - 1);
          while (
            loopBraceDepths.length > 0 &&
            braceDepth <= loopBraceDepths[loopBraceDepths.length - 1]
          ) {
            loopBraceDepths.pop();
          }
        }
      }
    }
  }

  // Detect recursion
  let recursiveCalls = 0;
  const fnMatch =
    cleaned.match(/\bdef\s+([A-Za-z_]\w*)\s*\(/) ||
    cleaned.match(/\bfunction\s+([A-Za-z_]\w*)\s*\(/) ||
    cleaned.match(/\bfunc\s+([A-Za-z_]\w*)\s*\(/);
  if (fnMatch && fnMatch[1]) {
    const fnName = fnMatch[1];
    const callMatches = cleaned.match(new RegExp(`\\b${fnName}\\s*\\(`, "g")) || [];
    recursiveCalls = Math.max(0, callMatches.length - 1);
  }

  // Space complexity heuristic
  const allocatesCollection =
    /\b(dict|set|list|map|unordered_map|HashMap|HashSet|ArrayList|vector|new\s+Array|make\s*\()\b/.test(
      cleaned,
    ) || /=\s*(\[\s*\]|\{\s*\})/.test(cleaned);
  const spaceBigO = allocatesCollection || recursiveCalls > 0 ? "O(N)" : "O(1)";

  // Choose Big-O tier
  if (recursiveCalls >= 2 && maxLoopDepth === 0) {
    return {
      bigO: "O(2^N)",
      rating: "Exponential",
      pct: 28,
      gradStart: "#f43f5e",
      gradEnd: "#fb7185",
      glowClass: "bg-rose-500",
      pillClass: "bg-rose-500/15 text-rose-300 border-rose-500/30",
      curvePath: "M 26 95 Q 175 90, 255 12",
      explanation: "Branching recursion detected — consider memoization if inputs grow.",
      spaceBigO,
    };
  }
  if (maxLoopDepth >= 3) {
    return {
      bigO: "O(N³)",
      rating: "Cubic",
      pct: 32,
      gradStart: "#f43f5e",
      gradEnd: "#f97316",
      glowClass: "bg-rose-500",
      pillClass: "bg-rose-500/15 text-rose-300 border-rose-500/30",
      curvePath: "M 26 95 Q 175 90, 255 12",
      explanation: "Triple-nested iteration detected across input elements.",
      spaceBigO,
    };
  }
  if (maxLoopDepth === 2) {
    return {
      bigO: "O(N²)",
      rating: "Quadratic",
      pct: 52,
      gradStart: "#f59e0b",
      gradEnd: "#fbbf24",
      glowClass: "bg-amber-500",
      pillClass: "bg-amber-500/15 text-amber-300 border-amber-500/30",
      curvePath: "M 26 95 Q 175 90, 255 12",
      explanation: "Nested loop structure — pairs or 2D traversal over the input.",
      spaceBigO,
    };
  }
  if (hasSort) {
    return {
      bigO: "O(N log N)",
      rating: "Linearithmic",
      pct: 74,
      gradStart: "#38bdf8",
      gradEnd: "#818cf8",
      glowClass: "bg-sky-500",
      pillClass: "bg-sky-500/15 text-sky-300 border-sky-500/30",
      curvePath: "M 26 95 Q 160 70, 306 18",
      explanation: "Sorting-dominated runtime — efficient for general ordering tasks.",
      spaceBigO,
    };
  }
  if (hasBinarySearch && maxLoopDepth <= 1) {
    return {
      bigO: "O(log N)",
      rating: "Logarithmic",
      pct: 92,
      gradStart: "#14b8a6",
      gradEnd: "#10b981",
      glowClass: "bg-teal-500",
      pillClass: "bg-teal-500/15 text-teal-300 border-teal-500/30",
      curvePath: "M 26 94 Q 90 74, 306 68",
      explanation: "Search space halves each step — scales effortlessly to huge inputs.",
      spaceBigO,
    };
  }
  if (maxLoopDepth === 1 || recursiveCalls === 1) {
    return {
      bigO: "O(N)",
      rating: "Linear · Fast",
      pct: 85,
      gradStart: "#10b981",
      gradEnd: "#06b6d4",
      glowClass: "bg-emerald-500",
      pillClass: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
      curvePath: "M 26 95 L 306 34",
      explanation: "Single-pass linear execution — clean and proportional to input size.",
      spaceBigO,
    };
  }
  return {
    bigO: "O(1)",
    rating: "Constant · Optimal",
    pct: 98,
    gradStart: "#10b981",
    gradEnd: "#34d399",
    glowClass: "bg-emerald-500",
    pillClass: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
    curvePath: "M 26 88 L 306 88",
    explanation: "Constant-time operations — independent of input size.",
    spaceBigO,
  };
}

function runComplexityAnimations(analysis) {
  const popPanel = document.getElementById("solve-complexity-pop");
  const arcEl = document.getElementById("complexity-ring-arc");
  const curveEl = document.getElementById("complexity-active-curve");
  const bigOEl = document.getElementById("complexity-big-o");
  if (!popPanel || !arcEl || !curveEl) return;

  const circumference = 2 * Math.PI * 70; // r = 70 -> 439.82
  const targetOffset = circumference * (1 - Math.max(0.08, Math.min(1, analysis.pct / 100)));

  // Reset animations so they replay cleanly
  popPanel.classList.remove("solve-pop-enter");
  bigOEl?.classList.remove("complexity-badge-pop");
  curveEl.classList.remove("complexity-curve-active");
  arcEl.style.transition = "none";
  arcEl.style.strokeDasharray = `${circumference}`;
  arcEl.style.strokeDashoffset = `${circumference}`;

  void popPanel.offsetWidth; // force reflow

  popPanel.classList.add("solve-pop-enter");
  bigOEl?.classList.add("complexity-badge-pop");
  curveEl.setAttribute("d", analysis.curvePath);
  curveEl.setAttribute("stroke", analysis.gradStart);
  curveEl.classList.add("complexity-curve-active");

  requestAnimationFrame(() => {
    arcEl.style.transition = "stroke-dashoffset 5000ms cubic-bezier(0.22, 1, 0.36, 1)";
    arcEl.style.strokeDashoffset = `${targetOffset}`;
  });
}

function showSolveComplexityPop(payload) {
  if (payload) {
    lastSolveComplexityPayload = payload;
  }
  const data = lastSolveComplexityPayload;
  if (!data) return;

  const popPanel = document.getElementById("solve-complexity-pop");
  const descPanel = document.getElementById("left-tab-panel-desc");
  const notesPanel = document.getElementById("left-tab-panel-notes");
  const reopenBtn = document.getElementById("reopen-complexity-btn");
  if (!popPanel || !descPanel) return;

  // Ensure Description tab is active visually, then swap question out for pop screen
  notesPanel?.classList.add("hidden");
  descPanel.classList.add("hidden");
  popPanel.classList.remove("hidden");
  reopenBtn?.classList.remove("hidden");

  const descBtn = document.getElementById("left-tab-btn-desc");
  const notesBtn = document.getElementById("left-tab-btn-notes");
  const activeClasses = ["font-semibold", "text-white", "bg-surface", "border-accent"];
  const inactiveClasses = ["text-gray-400", "border-transparent"];
  notesBtn?.classList.remove(...activeClasses);
  notesBtn?.classList.add(...inactiveClasses);
  descBtn?.classList.remove(...inactiveClasses);
  descBtn?.classList.add(...activeClasses);

  const analysis = analyzeTimeComplexity(data.code, data.language);

  const labelEl = document.getElementById("complexity-problem-label");
  if (labelEl && data.problem) {
    labelEl.textContent = `#${data.problem.id} ${data.problem.title || ""}`;
  }

  const bigOEl = document.getElementById("complexity-big-o");
  if (bigOEl) {
    bigOEl.textContent = analysis.bigO;
    bigOEl.classList.toggle(
      "complexity-big-o-compact",
      String(analysis.bigO || "").trim().length > 6,
    );
  }

  const ratingEl = document.getElementById("complexity-rating-pill");
  if (ratingEl) {
    ratingEl.textContent = analysis.rating;
    ratingEl.className = `px-2.5 py-0.5 rounded-full text-[9.5px] font-semibold leading-none whitespace-nowrap border ${analysis.pillClass}`;
  }

  const expEl = document.getElementById("complexity-explanation");
  if (expEl) expEl.textContent = analysis.explanation;

  const legendEl = document.getElementById("complexity-curve-legend");
  if (legendEl) {
    legendEl.textContent = `${analysis.bigO} Active`;
    legendEl.style.color = analysis.gradStart;
  }

  const glowEl = document.getElementById("complexity-circle-glow");
  if (glowEl) {
    glowEl.className = `absolute inset-3 rounded-full blur-xl opacity-35 transition-colors duration-500 ${analysis.glowClass}`;
  }

  document.getElementById("complexity-grad-start")?.setAttribute("stop-color", analysis.gradStart);
  document.getElementById("complexity-grad-end")?.setAttribute("stop-color", analysis.gradEnd);

  const runtimeEl = document.getElementById("complexity-stat-runtime");
  if (runtimeEl) {
    runtimeEl.textContent =
      typeof data.runtimeMs === "number" && data.runtimeMs > 0 ? `${data.runtimeMs}ms` : "<1ms";
  }

  const solveTimeEl = document.getElementById("complexity-solve-time");
  if (solveTimeEl) {
    const secs = Number(data.solveSeconds);
    if (Number.isFinite(secs) && secs > 0) {
      const formatted =
        typeof window.formatDuration === "function"
          ? window.formatDuration(secs)
          : `${Math.round(secs)}s`;
      solveTimeEl.textContent = `Solved in ${formatted}`;
      solveTimeEl.classList.remove("hidden");
    } else {
      solveTimeEl.textContent = "";
      solveTimeEl.classList.add("hidden");
    }
  }

  const spaceEl = document.getElementById("complexity-stat-space");
  if (spaceEl) spaceEl.textContent = analysis.spaceBigO;

  const gradeEl = document.getElementById("complexity-stat-grade");
  if (gradeEl) gradeEl.textContent = data.grade || "Passed";

  const xpEl = document.getElementById("complexity-stat-xp");
  if (xpEl) xpEl.textContent = `+${Number(data.pointsEarned || 0)}`;

  runComplexityAnimations(analysis);
}

function hideSolveComplexityPop(resetSolveState = false) {
  const popPanel = document.getElementById("solve-complexity-pop");
  const descPanel = document.getElementById("left-tab-panel-desc");
  const reopenBtn = document.getElementById("reopen-complexity-btn");

  popPanel?.classList.add("hidden");
  descPanel?.classList.remove("hidden");

  if (resetSolveState) {
    lastSolveComplexityPayload = null;
    reopenBtn?.classList.add("hidden");
    document.getElementById("inline-patch-review")?.classList.add("hidden");
  }
}

function replayComplexityAnimation() {
  if (!lastSolveComplexityPayload) return;
  const analysis = analyzeTimeComplexity(
    lastSolveComplexityPayload.code,
    lastSolveComplexityPayload.language,
  );
  runComplexityAnimations(analysis);
}

// ─── FROSTED BLUR LANGUAGE DROPDOWN ─────────────────────────────────────────
const LANG_DROPDOWN_LABELS = {
  python: "Python 3.11",
  java: "Java 21",
  cpp: "C++20",
  javascript: "JavaScript",
  typescript: "TypeScript",
  go: "Go 1.22",
};

function syncLanguageDropdownUI(lang) {
  const norm = String(lang || "python").trim().toLowerCase();
  const labelEl = document.getElementById("lang-dropdown-label");
  if (labelEl) {
    labelEl.textContent = LANG_DROPDOWN_LABELS[norm] || norm;
  }
  document.querySelectorAll("#lang-dropdown-menu .lang-opt-btn").forEach((btn) => {
    const isMatch = btn.getAttribute("data-lang") === norm;
    const check = btn.querySelector(".lang-opt-check");
    if (isMatch) {
      btn.classList.add("bg-white/[0.08]");
      check?.classList.remove("hidden");
    } else {
      btn.classList.remove("bg-white/[0.08]");
      check?.classList.add("hidden");
    }
  });
}

function closeLanguageDropdown() {
  const menu = document.getElementById("lang-dropdown-menu");
  const btn = document.getElementById("lang-dropdown-btn");
  const chevron = document.getElementById("lang-dropdown-chevron");
  menu?.classList.add("hidden");
  btn?.setAttribute("aria-expanded", "false");
  chevron?.classList.remove("rotate-180");
}

function toggleLanguageDropdown() {
  const menu = document.getElementById("lang-dropdown-menu");
  const btn = document.getElementById("lang-dropdown-btn");
  const chevron = document.getElementById("lang-dropdown-chevron");
  if (!menu) return;
  const isOpen = !menu.classList.contains("hidden");
  if (isOpen) {
    closeLanguageDropdown();
  } else {
    menu.classList.remove("hidden");
    btn?.setAttribute("aria-expanded", "true");
    chevron?.classList.add("rotate-180");
  }
}

function selectLanguageOption(lang) {
  const norm = String(lang || "python").trim().toLowerCase();
  const selectEl = document.getElementById("language-select");
  if (selectEl) {
    selectEl.value = norm;
  }
  syncLanguageDropdownUI(norm);
  closeLanguageDropdown();
  if (typeof window.switchLanguage === "function") {
    window.switchLanguage(norm);
  }
}

document.addEventListener("click", (e) => {
  const wrapper = document.getElementById("lang-dropdown-wrapper");
  if (wrapper && !wrapper.contains(e.target)) {
    closeLanguageDropdown();
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closeLanguageDropdown();
  }
});

// ─── EXPOSE GLOBALS ──────────────────────────────────────────────────────────
window.switchLeftTab = switchLeftTab;
window.toggleLanguageDropdown = toggleLanguageDropdown;
window.selectLanguageOption = selectLanguageOption;
window.syncLanguageDropdownUI = syncLanguageDropdownUI;
window.showSolveComplexityPop = showSolveComplexityPop;
window.hideSolveComplexityPop = hideSolveComplexityPop;
window.replayComplexityAnimation = replayComplexityAnimation;
window.switchTrayTab = switchTrayTab;
window.toggleTrayCollapse = toggleTrayCollapse;
window.toggleEditorFullscreen = toggleEditorFullscreen;
window.formatWorkspaceCode = formatWorkspaceCode;
window.saveWorkspaceNotes = saveWorkspaceNotes;
window.loadWorkspaceNotesForProblem = loadWorkspaceNotesForProblem;
window.clearWorkspaceNotes = clearWorkspaceNotes;
window.openSettingsAtTab = openSettingsAtTab;
window.switchSettingsTab = switchSettingsTab;
window.openSettingsModal = openSettingsModal;
window.closeSettingsModal = closeSettingsModal;
window.saveUserProfile = saveUserProfile;
window.applyEditorPrefs = applyEditorPrefs;
window.resetLintIQMetrics = resetLintIQMetrics;
window.fillSampleInput = typeof fillSampleInput !== "undefined" ? fillSampleInput : function() {};
window.clearCustomInput = typeof clearCustomInput !== "undefined" ? clearCustomInput : function() {};
