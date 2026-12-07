/**
 * LeeIQ — settings.js
 * Shared controller for settings-profile.html, settings-editor.html, and settings-dashboard.html.
 * Depends on: shared.js (API, supabaseClient, currentUser, initAuth, getDisplayUsername, getInitials, escapeHtml)
 */

const SETTINGS_PREFS_KEY = "lintiq_editor_prefs_v1";
const DEFAULT_EDITOR_PREFS = {
  fontSize: 14,
  tabSize: 4,
  minimap: false,
  wordWrap: "on",
  autoTimer: true,
  astWarn: true,
};

const RUNTIME_LABELS = {
  python: "Python 3.11",
  javascript: "JavaScript (Node)",
  cpp: "C++20",
};

let settingsChartInstance = null;
let lastLoadedCloudStats = null;

function getSettingsProfileKey() {
  const uid = currentUser?.id || "guest";
  return `lintiq_user_profile_${uid}`;
}

function getSettingsMetricsKey() {
  return currentUser?.id ? `lintiq_user_metrics_${currentUser.id}` : null;
}

function getDefaultProfile() {
  if (typeof window.buildDefaultProfileSettings === "function") {
    return window.buildDefaultProfileSettings(currentUser || null);
  }
  const user = currentUser || null;
  return {
    full_name: user && typeof getDisplayUsername === "function" ? getDisplayUsername(user) : "Guest Engineer",
    username: "",
    github: "",
    email: user?.email || "",
    location: "",
    bio: "LeeIQ Bug Hunter",
    website: "",
    language: "python",
  };
}

function clearSettingsValidationErrors() {
  const fieldMap = {
    full_name: ["input-fullname", "err-fullname"],
    username: ["input-username", "err-username"],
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

function showSettingsValidationErrors(errors) {
  const fieldMap = {
    full_name: ["input-fullname", "err-fullname"],
    username: ["input-username", "err-username"],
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

function getDefaultMetrics() {
  return {
    labels: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    patchesSolved: [0, 0, 0, 0, 0, 0, 0],
    avgLatencyMs: [0, 0, 0, 0, 0, 0, 0],
    totalAccepted: 0,
    totalAttempts: 0,
    passRate: 0,
    bestStreak: 0,
  };
}

function computeRankTier(score) {
  if (score >= 5000) return "Principal Auditor";
  if (score >= 2500) return "Staff Bug Hunter";
  if (score >= 1000) return "Bug Hunter III";
  if (score >= 300) return "Bug Hunter II";
  return "Bug Hunter I";
}

function readLocalJson(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch (_) {
    return fallback;
  }
}

// ─── PAGE 1: SETTINGS PROFILE ────────────────────────────────────────────────
function updateProfileCardUI(profile, cloudStats = null) {
  const el = (id) => document.getElementById(id);
  const cleanName = (profile.full_name || "Guest Engineer").trim();
  const initials = getInitials(cleanName);

  if (el("card-avatar-initials")) renderAvatarElement(el("card-avatar-initials"), initials);
  if (el("card-display-name")) el("card-display-name").textContent = cleanName;
  const cardHandleEl = el("card-username");
  if (cardHandleEl) {
    const formattedHandle =
      typeof window.formatUserHandle === "function"
        ? window.formatUserHandle(profile.username)
        : (profile.username ? `@${String(profile.username).trim()}` : "");
    if (formattedHandle) {
      cardHandleEl.textContent = formattedHandle;
      cardHandleEl.classList.remove("hidden");
    } else {
      cardHandleEl.textContent = "";
      cardHandleEl.classList.add("hidden");
    }
  }
  if (el("card-display-bio")) el("card-display-bio").textContent = (profile.bio || "LeeIQ Bug Hunter").trim();
  if (el("card-primary-stack")) el("card-primary-stack").textContent = RUNTIME_LABELS[profile.language] || "Python 3.11";
  if (el("card-location")) el("card-location").textContent = profile.location || "Not set";

  const rawScore = cloudStats?.total_xp ?? cloudStats?.score ?? localStorage.getItem("lintiq_score") ?? 0;
  const rawSolves = cloudStats?.total_solved ?? cloudStats?.solves ?? localStorage.getItem("lintiq_solves") ?? 0;
  const rawStreak = cloudStats?.current_streak ?? cloudStats?.streak ?? localStorage.getItem("lintiq_streak") ?? 0;
  const score = Number.isFinite(Number(rawScore)) ? Number(rawScore) : 0;
  const solves = Number.isFinite(Number(rawSolves)) ? Number(rawSolves) : 0;
  const streak = Number.isFinite(Number(rawStreak)) ? Number(rawStreak) : 0;

  if (el("card-rank-tier")) el("card-rank-tier").textContent = `★ ${computeRankTier(score)}`;
  if (el("card-solved-count")) el("card-solved-count").textContent = `${Number(solves)} bugs`;
  if (el("card-score-count")) el("card-score-count").textContent = `${Number(score).toLocaleString()} pts`;
  if (el("card-streak-count")) el("card-streak-count").textContent = `${Number(streak)} ${streak === 1 ? "day" : "days"}`;

  if (el("settings-footer-account")) {
    el("settings-footer-account").textContent = currentUser?.id
      ? `Account: ${currentUser.id.slice(0, 8)}… · LeeIQ`
      : "Session: Local Guest · Sign in to sync cloud progress";
  }

  const headerAvatar = el("header-user-avatar");
  if (headerAvatar && currentUser) renderAvatarElement(headerAvatar, initials);
  const headerName = el("user-display-name");
  if (headerName && currentUser) headerName.textContent = cleanName;
}

async function initProfileSettingsPage() {
  const el = (id) => document.getElementById(id);
  const avatarInput = el("settings-avatar-file-input");
  if (avatarInput && !avatarInput.dataset.bound) {
    avatarInput.dataset.bound = "1";
    avatarInput.addEventListener("change", (e) => {
      const file = e.target?.files?.[0];
      if (file && typeof saveCustomAvatarFromFile === "function") {
        saveCustomAvatarFromFile(file);
      }
      e.target.value = "";
    });
  }

  const defaults = getDefaultProfile();
  const saved = readLocalJson(getSettingsProfileKey(), null);
  const profile = saved ? { ...defaults, ...saved, email: defaults.email || saved.email || "" } : defaults;

  const populateInputs = (p) => {
    if (el("input-fullname")) el("input-fullname").value = p.full_name || "";
    if (el("input-username")) el("input-username").value = p.username || "";
    if (el("input-github")) el("input-github").value = p.github || "";
    if (el("input-email")) {
      el("input-email").value = defaults.email || p.email || "";
      el("input-email").readOnly = true;
      el("input-email").disabled = true;
    }
    if (el("input-location")) el("input-location").value = p.location || "";
    if (el("input-bio")) el("input-bio").value = p.bio || "";
    if (el("input-website")) el("input-website").value = p.website || "";
    if (el("input-lang")) el("input-lang").value = RUNTIME_LABELS[p.language] ? p.language : "python";
  };

  clearSettingsValidationErrors();
  populateInputs(profile);
  updateProfileCardUI(profile);

  if (currentUser?.id && currentSession?.access_token) {
    try {
      const doFetch =
        typeof window.authenticatedFetch === "function"
          ? window.authenticatedFetch
          : fetch;
      const res = await doFetch(`${API}/api/profile/me`, {
        cache: "no-store",
        headers: { Authorization: `Bearer ${currentSession.access_token}` },
      });
      if (res.ok) {
        const cloudProfile = await res.json();
        lastLoadedCloudStats = cloudProfile;
        try {
          localStorage.setItem("lintiq_score", String(Number(cloudProfile.total_xp ?? cloudProfile.score ?? 0)));
          localStorage.setItem("lintiq_solves", String(Number(cloudProfile.total_solved ?? cloudProfile.solves ?? 0)));
          localStorage.setItem("lintiq_streak", String(Number(cloudProfile.current_streak ?? cloudProfile.streak ?? 0)));
          localStorage.setItem("lintiq_active_user_id", String(currentUser.id));
        } catch (_) {}
        const mergedProfile = {
          ...profile,
          full_name: cloudProfile.full_name || cloudProfile.display_name || profile.full_name,
          username: cloudProfile.username || "",
          email: cloudProfile.email || defaults.email || "",
          github: cloudProfile.github_username ?? profile.github ?? "",
          location: cloudProfile.location ?? profile.location ?? "",
          bio: cloudProfile.bio || profile.bio || "LeeIQ Bug Hunter",
          website: cloudProfile.portfolio_url ?? profile.website ?? "",
          language: cloudProfile.preferred_language || profile.language || "python",
        };
        try {
          localStorage.setItem(getSettingsProfileKey(), JSON.stringify(mergedProfile));
        } catch (_) {}
        populateInputs(mergedProfile);
        updateProfileCardUI(mergedProfile, cloudProfile);
      }
    } catch (err) {
      console.warn("Profile cloud stats lookup skipped:", err);
    }
  }
}

async function saveSettingsProfile(event) {
  if (event) event.preventDefault();
  const el = (id) => document.getElementById(id);
  const statusEl = el("profile-save-status");
  clearSettingsValidationErrors();

  const rawInput = {
    full_name: el("input-fullname")?.value,
    username: el("input-username")?.value,
    github: el("input-github")?.value,
    location: el("input-location")?.value,
    bio: el("input-bio")?.value,
    website: el("input-website")?.value,
    language: el("input-lang")?.value || "python",
  };

  const validation =
    typeof window.validateProfileSettingsInput === "function"
      ? window.validateProfileSettingsInput(rawInput)
      : { valid: true, errors: {}, cleaned: rawInput };

  if (!validation.valid) {
    showSettingsValidationErrors(validation.errors);
    if (statusEl) {
      statusEl.textContent = Object.values(validation.errors)[0] || "Please check highlighted fields.";
      statusEl.className = "text-xs text-rose-400";
    }
    return;
  }

  const verifiedEmail = currentUser?.email || "";
  const payload = {
    ...validation.cleaned,
    email: verifiedEmail,
  };

  if (currentUser?.id && currentSession?.access_token) {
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
          username: payload.username,
          github_username: payload.github,
          location: payload.location,
          bio: payload.bio,
          portfolio_url: payload.website,
          preferred_language: payload.language,
        }),
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => null);
        const msg = errBody?.detail || `Could not save profile (HTTP ${res.status})`;
        if (res.status === 409 || msg.toLowerCase().includes("username")) {
          showSettingsValidationErrors({ username: msg });
        }
        if (statusEl) {
          statusEl.textContent = msg;
          statusEl.className = "text-xs text-rose-400";
        }
        return;
      }
      const savedData = await res.json().catch(() => null);
      if (savedData?.profile) {
        const srv = savedData.profile;
        payload.full_name = srv.full_name || payload.full_name;
        payload.username = srv.username ?? payload.username ?? "";
        if (srv.email) payload.email = srv.email;
      }
    } catch (err) {
      console.warn("Cloud profile save failed:", err);
      if (statusEl) {
        statusEl.textContent = "Could not reach server to save profile. Please retry.";
        statusEl.className = "text-xs text-rose-400";
      }
      return;
    }
  }

  // Sync verified/trimmed values into controls and localStorage cache after save succeeds
  if (el("input-fullname")) el("input-fullname").value = payload.full_name;
  if (el("input-username")) el("input-username").value = payload.username || "";
  if (el("input-github")) el("input-github").value = payload.github;
  if (el("input-email")) el("input-email").value = verifiedEmail;
  if (el("input-location")) el("input-location").value = payload.location;
  if (el("input-bio")) el("input-bio").value = payload.bio;
  if (el("input-website")) el("input-website").value = payload.website;

  localStorage.setItem(getSettingsProfileKey(), JSON.stringify(payload));
  updateProfileCardUI(payload, lastLoadedCloudStats);

  if (statusEl) {
    statusEl.textContent = "Saved!";
    statusEl.className = "text-xs text-emerald-400";
    setTimeout(() => {
      statusEl.textContent = "";
    }, 2500);
  }
}

// ─── PAGE 2: SETTINGS EDITOR ─────────────────────────────────────────────────
function readEditorPrefsFromStorage() {
  const saved = readLocalJson(SETTINGS_PREFS_KEY, null);
  return saved ? { ...DEFAULT_EDITOR_PREFS, ...saved } : { ...DEFAULT_EDITOR_PREFS };
}

function syncEditorControlsFromPrefs(prefs) {
  const el = (id) => document.getElementById(id);
  const fontSize = Math.min(20, Math.max(12, parseInt(prefs.fontSize, 10) || 14));
  const tabSize = parseInt(prefs.tabSize, 10) === 2 ? 2 : 4;

  if (el("pref-fontsize")) el("pref-fontsize").value = String(fontSize);
  if (el("font-size-val")) el("font-size-val").textContent = `${fontSize}px`;
  if (el("pref-tabsize")) el("pref-tabsize").value = String(tabSize);
  if (el("pref-minimap")) el("pref-minimap").checked = Boolean(prefs.minimap);
  if (el("pref-wordwrap")) el("pref-wordwrap").checked = prefs.wordWrap !== "off";
  if (el("pref-autotimer")) el("pref-autotimer").checked = prefs.autoTimer !== false;
  if (el("pref-astwarn")) el("pref-astwarn").checked = prefs.astWarn !== false;
}

function saveEditorPrefsFromControls() {
  const el = (id) => document.getElementById(id);
  const fontSize = Math.min(20, Math.max(12, parseInt(el("pref-fontsize")?.value, 10) || 14));
  const tabSize = parseInt(el("pref-tabsize")?.value, 10) === 2 ? 2 : 4;
  const minimap = Boolean(el("pref-minimap")?.checked);
  const wordWrap = el("pref-wordwrap")?.checked ? "on" : "off";
  const autoTimer = el("pref-autotimer")?.checked ?? true;
  const astWarn = el("pref-astwarn")?.checked ?? true;

  if (el("font-size-val")) el("font-size-val").textContent = `${fontSize}px`;

  const prefs = { fontSize, tabSize, minimap, wordWrap, autoTimer, astWarn };
  localStorage.setItem(SETTINGS_PREFS_KEY, JSON.stringify(prefs));

  const statusEl = el("editor-pref-status");
  if (statusEl) {
    statusEl.textContent = "● Saved to browser preferences";
    setTimeout(() => {
      statusEl.textContent = "● Preferences applied live";
    }, 1500);
  }
}

function resetEditorDefaults() {
  localStorage.setItem(SETTINGS_PREFS_KEY, JSON.stringify(DEFAULT_EDITOR_PREFS));
  syncEditorControlsFromPrefs(DEFAULT_EDITOR_PREFS);
  const statusEl = document.getElementById("editor-pref-status");
  if (statusEl) {
    statusEl.textContent = "● Defaults restored (14px, 4 spaces)";
  }
}

function initEditorSettingsPage() {
  const prefs = readEditorPrefsFromStorage();
  syncEditorControlsFromPrefs(prefs);

  const sessionBadge = document.getElementById("editor-session-badge");
  if (sessionBadge) {
    sessionBadge.textContent = currentUser ? "Synced account" : "Local session";
  }
  const footerMeta = document.getElementById("settings-footer-account");
  if (footerMeta) {
    footerMeta.textContent = currentUser?.id
      ? `Account: ${currentUser.id.slice(0, 8)}… · LeeIQ`
      : "Session: Local Guest · Preferences saved locally";
  }
}

// ─── PAGE 3: SETTINGS DASHBOARD ──────────────────────────────────────────────
function renderDashboardChart(metrics) {
  const canvas = document.getElementById("settings-activity-chart");
  if (!canvas || typeof Chart === "undefined") return;

  if (settingsChartInstance) {
    settingsChartInstance.destroy();
    settingsChartInstance = null;
  }

  settingsChartInstance = new Chart(canvas.getContext("2d"), {
    type: "line",
    data: {
      labels: metrics.labels || ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
      datasets: [
        {
          label: "Bugs Patched",
          data: metrics.patchesSolved || [0, 0, 0, 0, 0, 0, 0],
          borderColor: "#10b981",
          backgroundColor: "rgba(16, 185, 129, 0.16)",
          borderWidth: 2.5,
          tension: 0.35,
          fill: true,
          yAxisID: "y",
        },
        {
          label: "Exec Latency (ms)",
          data: metrics.avgLatencyMs || [0, 0, 0, 0, 0, 0, 0],
          borderColor: "#38bdf8",
          backgroundColor: "rgba(56, 189, 248, 0.1)",
          borderWidth: 2,
          borderDash: [4, 4],
          tension: 0.35,
          fill: false,
          yAxisID: "y1",
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: {
          labels: { color: "#cbd5e1", font: { size: 11 } },
        },
      },
      scales: {
        x: {
          ticks: { color: "#94a3b8", font: { size: 11 } },
          grid: { color: "rgba(35, 41, 56, 0.6)" },
        },
        y: {
          type: "linear",
          position: "left",
          beginAtZero: true,
          ticks: { color: "#10b981", stepSize: 1, font: { size: 11 } },
          grid: { color: "rgba(35, 41, 56, 0.6)" },
        },
        y1: {
          type: "linear",
          position: "right",
          beginAtZero: true,
          ticks: { color: "#38bdf8", font: { size: 11 } },
          grid: { drawOnChartArea: false },
        },
      },
    },
  });
}

async function initDashboardSettingsPage() {
  const loggedOutEl = document.getElementById("dashboard-logged-out");
  const authContentEl = document.getElementById("dashboard-auth-content");
  const sessionBadge = document.getElementById("dashboard-session-badge");
  const footerMeta = document.getElementById("settings-footer-account");

  if (!currentUser?.id) {
    loggedOutEl?.classList.remove("hidden");
    authContentEl?.classList.add("hidden");
    authContentEl?.classList.remove("flex");
    if (sessionBadge) sessionBadge.textContent = "Guest — Sign in required";
    if (footerMeta) footerMeta.textContent = "Sign in to view account telemetry";
    if (settingsChartInstance) {
      settingsChartInstance.destroy();
      settingsChartInstance = null;
    }
    return;
  }

  loggedOutEl?.classList.add("hidden");
  authContentEl?.classList.remove("hidden");
  authContentEl?.classList.add("flex");
  if (sessionBadge) sessionBadge.textContent = "Live telemetry";
  if (footerMeta) footerMeta.textContent = `Account: ${currentUser.id.slice(0, 8)}… · LeeIQ`;

  const displayName = getDisplayUsername(currentUser);
  const acctNameEl = document.getElementById("dashboard-account-name");
  if (acctNameEl) acctNameEl.textContent = displayName;

  const profile = readLocalJson(getSettingsProfileKey(), getDefaultProfile());
  const trackEl = document.getElementById("dashboard-active-track");
  if (trackEl) trackEl.textContent = RUNTIME_LABELS[profile.language] || "Python 3.11";

  const metricsKey = getSettingsMetricsKey();
  const metrics = (metricsKey && readLocalJson(metricsKey, null)) || getDefaultMetrics();

  let cloudSolves = 0;
  let cloudStreak = 0;
  let cloudScore = 0;

  if (currentSession?.access_token) {
    try {
      const doFetch =
        typeof window.authenticatedFetch === "function"
          ? window.authenticatedFetch
          : fetch;
      const res = await doFetch(`${API}/api/profile/me`, {
        cache: "no-store",
        headers: { Authorization: `Bearer ${currentSession.access_token}` },
      });
      if (res.ok) {
        const cloudProfile = await res.json();
        lastLoadedCloudStats = cloudProfile;
        cloudSolves = Number(cloudProfile.total_solved ?? cloudProfile.solves ?? 0);
        cloudStreak = Number(cloudProfile.current_streak ?? cloudProfile.streak ?? 0);
        cloudScore = Number(cloudProfile.total_xp ?? cloudProfile.score ?? 0);
        try {
          localStorage.setItem("lintiq_score", String(cloudScore));
          localStorage.setItem("lintiq_solves", String(cloudSolves));
          localStorage.setItem("lintiq_streak", String(cloudStreak));
        } catch (_) {}
      }
    } catch (err) {
      console.warn("Dashboard cloud profile read failed:", err);
    }
  }

  const totalSolves = cloudSolves;
  const bestStreak = Math.max(Number(metrics.bestStreak || 0), cloudStreak);
  const nonZeroLatencies = (metrics.avgLatencyMs || []).filter(v => Number(v) > 0);
  const avgMs = nonZeroLatencies.length > 0
    ? Math.round(nonZeroLatencies.reduce((a, b) => a + b, 0) / nonZeroLatencies.length)
    : 0;
  const attempts = metrics.totalAttempts || 0;
  const accepted = metrics.totalAccepted || 0;
  const passRate = metrics.passRate || (attempts > 0 ? Math.round((accepted / attempts) * 100) : 0);

  const el = (id) => document.getElementById(id);
  if (el("stat-patches")) el("stat-patches").textContent = String(totalSolves);
  if (el("stat-patches-sub")) el("stat-patches-sub").textContent = `${cloudScore.toLocaleString()} pts`;
  if (el("stat-runtime")) el("stat-runtime").innerHTML = `${avgMs} <span class="text-xs text-gray-400 font-normal">ms</span>`;
  if (el("stat-accuracy")) el("stat-accuracy").textContent = `${passRate}%`;
  if (el("stat-accuracy-sub")) el("stat-accuracy-sub").textContent = `${accepted} of ${attempts} local runs`;
  if (el("stat-best-streak")) el("stat-best-streak").textContent = String(bestStreak);

  // Peak day summary
  const solvedArr = metrics.patchesSolved || [0, 0, 0, 0, 0, 0, 0];
  const labels = metrics.labels || ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  let peakVal = 0;
  let peakDay = "—";
  solvedArr.forEach((v, idx) => {
    if (Number(v) >= peakVal && Number(v) > 0) {
      peakVal = Number(v);
      peakDay = labels[idx] || "Today";
    }
  });
  if (el("dashboard-peak-summary")) {
    el("dashboard-peak-summary").innerHTML = peakVal > 0
      ? `Peak: <strong class="text-emerald-400">+${peakVal} Patches</strong> on ${escapeHtml(peakDay)}`
      : `Peak: <span class="text-gray-400">No patches logged this week</span>`;
  }

  renderDashboardChart(metrics);
}

function exportSettingsBackup() {
  const metricsKey = getSettingsMetricsKey();
  const bundle = {
    exported_at: new Date().toISOString(),
    user_id: currentUser?.id || "guest",
    profile: readLocalJson(getSettingsProfileKey(), null) || getDefaultProfile(),
    preferences: readEditorPrefsFromStorage(),
    metrics: metricsKey ? (readLocalJson(metricsKey, null) || getDefaultMetrics()) : null,
  };

  const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "leeiq-profile-backup.json";
  a.click();
  URL.revokeObjectURL(url);
}

function resetSettingsTelemetry() {
  const metricsKey = getSettingsMetricsKey();
  if (!metricsKey) return;
  localStorage.removeItem(metricsKey);
  initDashboardSettingsPage();
}

// ─── PAGE ROUTER / BOOTSTRAP ─────────────────────────────────────────────────
function syncSettingsResumeIdeLinks() {
  if (typeof getResumeWorkspaceHref !== "function") return;
  const resumeHref = getResumeWorkspaceHref();
  document.querySelectorAll('a[href="workspace.html"]').forEach((anchor) => {
    anchor.setAttribute("href", resumeHref);
  });
}

async function bootstrapSettingsPage() {
  syncSettingsResumeIdeLinks();
  const pageType = document.body.getAttribute("data-settings-page");
  await initAuth();

  const runPageInit = () => {
    const pageLogoutBtn = document.getElementById("settings-page-logout-btn");
    if (pageLogoutBtn) {
      pageLogoutBtn.classList.toggle("hidden", !currentUser);
    }
    if (pageType === "profile") initProfileSettingsPage();
    else if (pageType === "editor") initEditorSettingsPage();
    else if (pageType === "dashboard") initDashboardSettingsPage();
  };

  runPageInit();
  supabaseClient.auth.onAuthStateChange(() => {
    runPageInit();
  });
}

window.saveSettingsProfile = saveSettingsProfile;
window.saveEditorPrefsFromControls = saveEditorPrefsFromControls;
window.resetEditorDefaults = resetEditorDefaults;
window.exportSettingsBackup = exportSettingsBackup;
window.resetSettingsTelemetry = resetSettingsTelemetry;

window.addEventListener("DOMContentLoaded", bootstrapSettingsPage);
