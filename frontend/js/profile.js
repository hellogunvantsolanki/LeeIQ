/**
 * LeeIQ — profile.js
 * Loads real user profile stats, 53x7 GitHub-style Debugging Activity Heatmap,
 * Recent Patch Activity Feed, and Chart.js telemetry/difficulty charts.
 * Depends on: shared.js (API, supabaseClient, currentUser, currentSession, initAuth, escapeHtml, getDisplayUsername, getInitials)
 */

let activityChartInstance = null;
let difficultyChartInstance = null;
let cachedSolveDates = [];
let selectedHeatmapYear = "last365";
let activeShareUsername = "";

const HEATMAP_COLORS = [
  "#161b22", // 0 solves
  "#0e4429", // 1 solve
  "#006d32", // 2 solves
  "#26a641", // 3 solves
  "#39d353", // 4+ solves
];

function toLocalDateKey(dateObj) {
  const y = dateObj.getFullYear();
  const m = String(dateObj.getMonth() + 1).padStart(2, "0");
  const d = String(dateObj.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function getHeatmapColor(count) {
  if (!count || count <= 0) return HEATMAP_COLORS[0];
  if (count === 1) return HEATMAP_COLORS[1];
  if (count === 2) return HEATMAP_COLORS[2];
  if (count === 3) return HEATMAP_COLORS[3];
  return HEATMAP_COLORS[4];
}

function buildLocalDayCounts(solveDates) {
  const counts = {};
  (solveDates || []).forEach(ts => {
    if (!ts) return;
    const dt = new Date(ts);
    if (Number.isNaN(dt.getTime())) return;
    const key = toLocalDateKey(dt);
    counts[key] = (counts[key] || 0) + 1;
  });
  return counts;
}

function computeLocalStreaks(dayCounts) {
  const activeKeys = Object.keys(dayCounts).filter(k => dayCounts[k] > 0).sort();
  const totalActiveDays = activeKeys.length;

  let maxStreak = 0;
  let run = 0;
  let prevMs = null;
  activeKeys.forEach(k => {
    const [y, m, d] = k.split("-").map(Number);
    const ms = new Date(y, m - 1, d).getTime();
    if (prevMs !== null && Math.round((ms - prevMs) / 86400000) === 1) {
      run += 1;
    } else {
      run = 1;
    }
    if (run > maxStreak) maxStreak = run;
    prevMs = ms;
  });

  let currentStreak = 0;
  if (activeKeys.length > 0) {
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const yesterday = new Date(today);
    yesterday.setDate(today.getDate() - 1);

    let cursor = dayCounts[toLocalDateKey(today)] > 0 ? today : yesterday;
    while (dayCounts[toLocalDateKey(cursor)] > 0) {
      currentStreak += 1;
      cursor = new Date(cursor);
      cursor.setDate(cursor.getDate() - 1);
    }
  }

  return { totalActiveDays, currentStreak, maxStreak };
}

function populateHeatmapYearOptions(solveDates) {
  const selectEl = document.getElementById("heatmap-year-select");
  if (!selectEl) return;

  const currentYear = new Date().getFullYear();
  const years = new Set([currentYear, currentYear - 1]);
  (solveDates || []).forEach(ts => {
    const dt = new Date(ts);
    if (!Number.isNaN(dt.getTime())) years.add(dt.getFullYear());
  });

  const sortedYears = Array.from(years).sort((a, b) => b - a);
  const prevVal = selectedHeatmapYear;

  selectEl.innerHTML = `<option value="last365">Last 365 Days</option>` +
    sortedYears.map(y => `<option value="${y}">${y}</option>`).join("");

  if (prevVal && (prevVal === "last365" || sortedYears.includes(Number(prevVal)))) {
    selectEl.value = prevVal;
  } else {
    selectedHeatmapYear = "last365";
    selectEl.value = "last365";
  }
}

function renderActivityHeatmap(solveDates, yearSelection = "last365", backendStats = null) {
  const gridEl = document.getElementById("heatmap-grid");
  const monthsEl = document.getElementById("heatmap-months");
  const headlineEl = document.getElementById("heatmap-headline");
  const activeDaysEl = document.getElementById("heatmap-active-days");
  const maxStreakEl = document.getElementById("heatmap-max-streak");
  const currStreakEl = document.getElementById("heatmap-current-streak");
  if (!gridEl || !monthsEl) return;

  const dayCounts = buildLocalDayCounts(solveDates);
  const localStreaks = computeLocalStreaks(dayCounts);

  const today = new Date();
  today.setHours(0, 0, 0, 0);

  let rangeStart;
  let rangeEnd;
  if (yearSelection === "last365") {
    rangeEnd = new Date(today);
    rangeStart = new Date(today);
    rangeStart.setDate(rangeEnd.getDate() - 364);
  } else {
    const yr = parseInt(yearSelection, 10) || today.getFullYear();
    rangeStart = new Date(yr, 0, 1);
    rangeEnd = new Date(yr, 11, 31);
  }

  // Align grid columns Sunday -> Saturday
  const gridStart = new Date(rangeStart);
  gridStart.setDate(gridStart.getDate() - gridStart.getDay());

  const gridEnd = new Date(rangeEnd);
  gridEnd.setDate(gridEnd.getDate() + (6 - gridEnd.getDay()));

  const totalDaysInGrid = Math.round((gridEnd - gridStart) / 86400000) + 1;
  const totalWeeks = Math.ceil(totalDaysInGrid / 7);

  let rangeSolves = 0;
  let rangeActiveDays = 0;
  const monthNames = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const monthMarkers = new Array(totalWeeks).fill("");
  let lastLabeledCol = -3;

  const cellsHtml = [];
  const cursor = new Date(gridStart);

  for (let weekIdx = 0; weekIdx < totalWeeks; weekIdx++) {
    for (let dow = 0; dow < 7; dow++) {
      const inRange = cursor >= rangeStart && cursor <= rangeEnd;
      if (inRange) {
        const key = toLocalDateKey(cursor);
        const count = dayCounts[key] || 0;
        rangeSolves += count;
        if (count > 0) rangeActiveDays += 1;

        const isFirstOfMonth = cursor.getDate() === 1;
        const isFirstVisibleDay = cursor.getTime() === rangeStart.getTime();
        if ((isFirstOfMonth || isFirstVisibleDay) && weekIdx - lastLabeledCol >= 2) {
          monthMarkers[weekIdx] = monthNames[cursor.getMonth()];
          lastLabeledCol = weekIdx;
        }

        const formattedDate = cursor.toLocaleDateString(undefined, {
          month: "short",
          day: "numeric",
          year: "numeric",
        });
        const color = getHeatmapColor(count);
        cellsHtml.push(
          `<button type="button" data-date-label="${escapeHtml(formattedDate)}" data-count="${count}" ` +
          `class="heatmap-cell w-[11px] h-[11px] sm:w-3 sm:h-3 rounded-[2px] border border-white/5 transition-transform hover:scale-125 focus:outline-none" ` +
          `style="background-color: ${color};" aria-label="${count} bugs solved on ${escapeHtml(formattedDate)}"></button>`
        );
      } else {
        cellsHtml.push(`<span class="w-[11px] h-[11px] sm:w-3 sm:h-3 inline-block"></span>`);
      }
      cursor.setDate(cursor.getDate() + 1);
    }
  }

  monthsEl.innerHTML = monthMarkers
    .map(label => `<span class="w-[11px] sm:w-3 inline-block overflow-visible whitespace-nowrap">${label}</span>`)
    .join("");
  gridEl.innerHTML = cellsHtml.join("");

  const periodText = yearSelection === "last365" ? "in the last year" : `in ${yearSelection}`;
  if (headlineEl) {
    headlineEl.textContent = `${rangeSolves} ${rangeSolves === 1 ? "bug" : "bugs"} solved ${periodText}`;
  }

  const displayActiveDays = yearSelection === "last365"
    ? (solveDates.length > 0 ? Math.max(rangeActiveDays, localStreaks.totalActiveDays) : 0)
    : rangeActiveDays;
  const displayMaxStreak = solveDates.length > 0 || Number(backendStats?.max_streak || 0) > 0
    ? Math.max(localStreaks.maxStreak, Number(backendStats?.max_streak || 0))
    : 0;
  const displayCurrStreak = (backendStats && backendStats.current_streak !== undefined && backendStats.current_streak !== null)
    ? Number(backendStats.current_streak)
    : (solveDates.length > 0 ? localStreaks.currentStreak : 0);

  if (activeDaysEl) activeDaysEl.textContent = String(displayActiveDays);
  if (maxStreakEl) maxStreakEl.textContent = String(displayMaxStreak);
  if (currStreakEl) currStreakEl.textContent = String(displayCurrStreak);
}

function bindHeatmapTooltip() {
  const gridEl = document.getElementById("heatmap-grid");
  const tooltipEl = document.getElementById("heatmap-tooltip");
  if (!gridEl || !tooltipEl || gridEl.dataset.tooltipBound) return;
  gridEl.dataset.tooltipBound = "1";

  const showForCell = (cell) => {
    const count = parseInt(cell.getAttribute("data-count") || "0", 10);
    const dateLabel = cell.getAttribute("data-date-label") || "";
    tooltipEl.textContent = count > 0
      ? `${count} ${count === 1 ? "bug" : "bugs"} solved on ${dateLabel}`
      : `No bugs solved on ${dateLabel}`;
    tooltipEl.classList.remove("hidden");

    const rect = cell.getBoundingClientRect();
    const tipRect = tooltipEl.getBoundingClientRect();
    const left = Math.max(8, Math.min(window.innerWidth - tipRect.width - 8, rect.left + rect.width / 2 - tipRect.width / 2));
    const top = Math.max(8, rect.top - tipRect.height - 8);
    tooltipEl.style.left = `${left}px`;
    tooltipEl.style.top = `${top}px`;
  };

  gridEl.addEventListener("mouseover", (e) => {
    const cell = e.target.closest(".heatmap-cell");
    if (cell) showForCell(cell);
  });
  gridEl.addEventListener("mouseout", (e) => {
    if (e.target.closest(".heatmap-cell")) {
      tooltipEl.classList.add("hidden");
    }
  });
}

function onHeatmapYearChange(val) {
  selectedHeatmapYear = val || "last365";
  renderActivityHeatmap(cachedSolveDates, selectedHeatmapYear);
}
window.onHeatmapYearChange = onHeatmapYearChange;

function renderActivityChart(solveDates) {
  const canvas = document.getElementById("prof-activity-chart");
  if (!canvas || typeof Chart === "undefined") return;

  const dayCounts = buildLocalDayCounts(solveDates);
  const labels = [];
  const counts = [];
  for (let i = 6; i >= 0; i--) {
    const d = new Date();
    d.setDate(d.getDate() - i);
    const key = toLocalDateKey(d);
    labels.push(d.toLocaleDateString(undefined, { weekday: "short" }));
    counts.push(Number(dayCounts[key] || 0));
  }

  if (activityChartInstance) activityChartInstance.destroy();
  activityChartInstance = new Chart(canvas, {
    type: "bar",
    data: {
      labels,
      datasets: [{
        label: "Bugs Solved",
        data: counts,
        backgroundColor: "rgba(16, 185, 129, 0.55)",
        borderColor: "#10b981",
        borderWidth: 1.5,
        borderRadius: 6
      }]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { grid: { display: false }, ticks: { color: "#94a3b8", font: { size: 11 } } },
        y: { beginAtZero: true, ticks: { stepSize: 1, color: "#94a3b8", font: { size: 11 } }, grid: { color: "rgba(148, 163, 184, 0.1)" } }
      }
    }
  });
}

function renderDifficultyChart(solvedIds, catalogMap, explicitBreakdown = null) {
  const canvas = document.getElementById("prof-difficulty-chart");
  if (!canvas || typeof Chart === "undefined") return;

  const counts = { "Very Easy": 0, Easy: 0, Medium: 0, Hard: 0 };
  if (explicitBreakdown && typeof explicitBreakdown === "object") {
    ["Very Easy", "Easy", "Medium", "Hard"].forEach((tier) => {
      counts[tier] = Number(explicitBreakdown[tier]?.solved || 0);
    });
  } else {
    solvedIds.forEach((id) => {
      const prob = catalogMap.get(Number(id));
      const diff = prob?.difficulty || "Medium";
      if (counts[diff] !== undefined) counts[diff]++;
      else counts.Medium++;
    });
  }

  if (difficultyChartInstance) difficultyChartInstance.destroy();
  difficultyChartInstance = new Chart(canvas, {
    type: "doughnut",
    data: {
      labels: ["Very Easy", "Easy", "Medium", "Hard"],
      datasets: [{
        data: [counts["Very Easy"], counts.Easy, counts.Medium, counts.Hard],
        backgroundColor: ["rgba(34, 211, 238, 0.75)", "rgba(16, 185, 129, 0.75)", "rgba(245, 158, 11, 0.75)", "rgba(244, 63, 94, 0.75)"],
        borderColor: ["#22d3ee", "#10b981", "#f59e0b", "#f43f5e"],
        borderWidth: 1.5
      }]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {
          position: "right",
          labels: { color: "#cbd5e1", font: { size: 11 }, boxWidth: 12 }
        }
      }
    }
  });
}

function renderRecentPatchesFeed(recentRows, catalogMap, isSignedIn) {
  const patchesEl = document.getElementById("prof-recent-patches");
  if (!patchesEl) return;

  if (!Array.isArray(recentRows) || recentRows.length === 0) {
    const signInHint = !isSignedIn
      ? `<button type="button" onclick="openAuthModal()" class="px-4 py-2 rounded-lg bg-surface-container hover:bg-surface-hover border border-surface-border text-gray-200 font-semibold transition cursor-pointer">Sign In</button>`
      : "";
    patchesEl.innerHTML = `
      <div class="py-10 px-4 text-center space-y-3 bg-surface-container/30 border border-surface-border/60 rounded-lg">
        <div class="text-sm font-semibold text-white">No submissions yet — solve your first bug!</div>
        <p class="text-xs text-gray-400 max-w-md mx-auto">Solve a bug in the Workspace to record server-verified submissions, XP, and streaks.</p>
        <div class="flex items-center justify-center gap-2 pt-1">
          ${signInHint}
          <a href="problem-directory.html" class="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-accent hover:bg-accent-hover text-black font-semibold transition">
            <span>Solve Your First Bug →</span>
          </a>
        </div>
      </div>
    `;
    return;
  }

  patchesEl.innerHTML = recentRows.map((row) => {
    const pid = Number(row.problem_id);
    const prob = catalogMap.get(pid);
    const title = row.problem_title || row.title || prob?.title || `Challenge #${pid}`;
    const diff = row.difficulty || prob?.difficulty || "";
    const rawMode = String(row.mode || "practice").toLowerCase();
    const isAiRow = rawMode === "ai" || pid >= 100000;
    const modeVal = isAiRow
      ? "ai"
      : rawMode === "interview"
        ? "interview"
        : rawMode === "real_world"
          ? "real_world"
          : "practice";
    const modeLabel = isAiRow
      ? "AI · Unranked"
      : modeVal === "interview"
        ? "Interview"
        : modeVal === "real_world"
          ? "Real World"
          : "Practice";
    const modeClass = isAiRow
      ? "bg-violet-500/15 text-violet-300 border-violet-500/30"
      : "bg-white/[0.05] text-zinc-300 border-white/[0.1]";
    const diffClass = diff === "Very Easy"
      ? "bg-white/[0.04] text-zinc-400 border-white/[0.08]"
      : diff === "Easy"
        ? "bg-white/[0.05] text-zinc-300 border-white/[0.1]"
        : diff === "Hard"
          ? "bg-white/[0.08] text-white border-white/[0.16]"
          : "bg-white/[0.06] text-zinc-200 border-white/[0.12]";

    const statusVal = String(row.status || "passed").toLowerCase();
    const statusLabel = statusVal === "passed"
      ? "Passed"
      : statusVal === "timed_out"
        ? "Timed Out"
        : statusVal === "rejected"
          ? "Rejected"
          : "Failed";
    const statusClass = statusVal === "passed"
      ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
      : statusVal === "timed_out"
        ? "bg-amber-500/15 text-amber-300 border-amber-500/30"
        : "bg-rose-500/15 text-rose-300 border-rose-500/30";

    const langLabel = row.language ? String(row.language) : "";
    const hasElapsed =
      row.elapsed_seconds !== undefined &&
      row.elapsed_seconds !== null &&
      Number.isFinite(Number(row.elapsed_seconds));
    const elapsedSec = hasElapsed
      ? (typeof window.formatDuration === "function"
          ? window.formatDuration(row.elapsed_seconds)
          : `${Math.max(0, Math.round(Number(row.elapsed_seconds)))}s`)
      : "";
    const ts = row.created_at || row.solved_at;
    const when = ts
      ? new Date(ts).toLocaleDateString(undefined, { month: "short", day: "numeric" })
      : "";
    const gradeLabel = row.patch_grade || row.best_grade || "";
    const xpVal = Number(row.xp_awarded || 0);

    return `
      <a href="workspace.html?mode=${encodeURIComponent(modeVal)}&id=${encodeURIComponent(pid)}" class="flex flex-col sm:flex-row sm:items-center justify-between gap-2 p-3.5 rounded-lg bg-white/[0.02] border border-white/[0.07] hover:border-white/20 transition">
        <div class="flex items-center gap-2 flex-wrap min-w-0">
          <span class="text-zinc-500 tabular-nums shrink-0">${escapeHtml(pid)}.</span>
          <span class="font-medium text-zinc-100 truncate">${escapeHtml(title)}</span>
          <span class="text-[11px] font-medium px-1.5 py-0.5 rounded border ${statusClass}">${statusLabel}</span>
          <span class="text-[11px] font-medium px-1.5 py-0.5 rounded border ${modeClass}">${modeLabel}</span>
          ${diff ? `<span class="text-[11px] font-medium px-1.5 py-0.5 rounded border ${diffClass}">${escapeHtml(diff)}</span>` : ""}
          ${langLabel ? `<span class="text-[11px] font-mono text-zinc-400">${escapeHtml(langLabel)}</span>` : ""}
          ${gradeLabel && statusVal === "passed" ? `<span class="px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-400 text-[11px] font-medium">${escapeHtml(gradeLabel)}</span>` : ""}
        </div>
        <div class="flex items-center gap-3 text-xs text-zinc-400 tabular-nums shrink-0">
          ${elapsedSec ? `<span>⏱ ${escapeHtml(elapsedSec)}</span>` : ""}
          ${isAiRow && statusVal === "passed" ? `<span class="text-violet-300/80 font-medium">0 XP</span>` : (xpVal > 0 ? `<span class="text-emerald-400 font-medium">+${xpVal} xp</span>` : "")}
          <span class="text-zinc-500">${escapeHtml(when)}</span>
        </div>
      </a>
    `;
  }).join("");
}

function computeClientRankTier(scoreVal) {
  if (scoreVal >= 5000) return "Principal Auditor";
  if (scoreVal >= 2500) return "Staff Bug Hunter";
  if (scoreVal >= 1000) return "Bug Hunter III";
  if (scoreVal >= 300) return "Bug Hunter II";
  return "Bug Hunter I";
}

async function copyTextWithFallback(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  document.execCommand("copy");
  ta.remove();
}

async function copyPublicProfileLink() {
  if (!activeShareUsername) return;
  const isLocal = window.location.hostname === "127.0.0.1" || window.location.hostname === "localhost";
  const baseUrl = isLocal ? window.location.origin : "https://leeiq.com";
  const url = `${baseUrl}/profile.html?u=${encodeURIComponent(activeShareUsername)}`;
  try {
    await copyTextWithFallback(url);
    if (typeof showToast === "function") showToast("Copied!", "success");
  } catch (_) {
    if (typeof showToast === "function") showToast("Could not copy link.", "error");
  }
}

async function copyGitHubBadgeMarkdown() {
  if (!activeShareUsername) return;
  const encodedUser = encodeURIComponent(activeShareUsername);
  const md = `[![LeeIQ Profile](https://api.leeiq.com/badge/${encodedUser}.svg)](https://leeiq.com/profile.html?u=${encodedUser})`;
  try {
    await copyTextWithFallback(md);
    if (typeof showToast === "function") showToast("Badge Markdown Copied!", "success");
  } catch (_) {
    if (typeof showToast === "function") showToast("Could not copy badge markdown.", "error");
  }
}

window.copyPublicProfileLink = copyPublicProfileLink;
window.copyGitHubBadgeMarkdown = copyGitHubBadgeMarkdown;

function renderProfileIdentityHeader(nameEl, handleEl, fullName, rawHandle) {
  const safeName = String(fullName || "Engineer").trim() || "Engineer";
  if (nameEl) nameEl.textContent = safeName;
  if (handleEl) {
    const formatted =
      typeof window.formatUserHandle === "function"
        ? window.formatUserHandle(rawHandle)
        : "";
    if (formatted) {
      handleEl.textContent = formatted;
      handleEl.classList.remove("hidden");
    } else {
      handleEl.textContent = "";
      handleEl.classList.add("hidden");
    }
  }
}

async function loadPublicProfileMode(publicUsername, catalogMap) {
  const notFoundEl = document.getElementById("prof-not-found");
  const contentWrapper = document.getElementById("prof-content-wrapper");
  const nameEl = document.getElementById("prof-name");
  const handleEl = document.getElementById("prof-username");
  const bioEl = document.getElementById("prof-bio");
  const avatarBox = document.getElementById("prof-avatar-box");
  const tierBadge = document.getElementById("prof-tier-badge");
  const publicBadge = document.getElementById("prof-public-badge");
  const shareActions = document.getElementById("prof-share-actions");
  const scoreEl = document.getElementById("prof-score");
  const solvesEl = document.getElementById("prof-solves");
  const streakEl = document.getElementById("prof-streak");
  const langEl = document.getElementById("prof-lang");
  const joinedEl = document.getElementById("prof-joined");

  const rankEl = document.getElementById("prof-rank");
  const modeSplitEl = document.getElementById("prof-mode-split");
  const passRateEl = document.getElementById("prof-pass-rate");

  shareActions?.classList.add("hidden");
  publicBadge?.classList.remove("hidden");

  try {
    const res = await fetch(`${API}/api/profile/${encodeURIComponent(publicUsername)}`);
    if (res.status === 404) {
      contentWrapper?.classList.add("hidden");
      notFoundEl?.classList.remove("hidden");
      return;
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);

    const raw = await res.json();
    const prof = raw.profile || raw;
    notFoundEl?.classList.add("hidden");
    contentWrapper?.classList.remove("hidden");

    const uname = prof.full_name || prof.display_name || prof.username || publicUsername;
    const uhandle = prof.username || "";
    activeShareUsername = uhandle || uname;
    document.title = `${uname} — LeeIQ Public Profile`;

    renderProfileIdentityHeader(nameEl, handleEl, uname, uhandle);
    if (avatarBox) avatarBox.textContent = getInitials(uname);
    document.getElementById("prof-avatar-controls")?.classList.add("hidden");
    document.getElementById("prof-avatar-overlay-btn")?.classList.add("hidden");
    const unifiedXp = Number(prof.total_xp ?? prof.score ?? 0);
    if (tierBadge) tierBadge.textContent = `★ ${prof.tier || computeClientRankTier(unifiedXp)}`;
    if (bioEl) bioEl.textContent = `Public LeeIQ Developer Profile • ${Number(prof.total_active_days || 0)} active debugging days`;

    const unifiedStreak = Number(prof.current_streak ?? prof.streak ?? 0);
    if (rankEl) rankEl.textContent = prof.rank ? `#${prof.rank}` : "Unranked";
    if (scoreEl) scoreEl.textContent = unifiedXp.toLocaleString();
    if (solvesEl) solvesEl.textContent = String(Number(prof.solved_count ?? prof.total_solved ?? prof.solves ?? 0));
    if (modeSplitEl) modeSplitEl.textContent = "Verified Public Stats";
    if (passRateEl) passRateEl.textContent = "-";
    if (streakEl) streakEl.textContent = String(unifiedStreak);
    if (langEl) langEl.textContent = "Multi-Lang";
    if (joinedEl) joinedEl.textContent = "Public";

    cachedSolveDates = Array.isArray(raw.solve_dates) ? raw.solve_dates : [];
    const recentSolves = Array.isArray(raw.solved_challenges)
      ? raw.solved_challenges.map((c) => ({ ...c, problem_id: c.id, status: "passed" }))
      : (Array.isArray(raw.recent_solves) ? raw.recent_solves : []);
    const solvedIdSet = new Set(recentSolves.map((r) => Number(r.problem_id || r.id)).filter(Number.isFinite));

    populateHeatmapYearOptions(cachedSolveDates);
    renderActivityHeatmap(cachedSolveDates, selectedHeatmapYear, {
      total_active_days: prof.total_active_days || 0,
      current_streak: unifiedStreak,
      max_streak: prof.best_streak || prof.max_streak || unifiedStreak,
    });
    renderActivityChart(cachedSolveDates);
    renderDifficultyChart(solvedIdSet, catalogMap, raw.breakdown?.difficulty || null);
    renderRecentPatchesFeed(recentSolves, catalogMap, true);
  } catch (err) {
    console.error("Failed to load public profile:", err);
    contentWrapper?.classList.add("hidden");
    notFoundEl?.classList.remove("hidden");
  }
}

async function loadProfilePage() {
  const notFoundEl = document.getElementById("prof-not-found");
  const loggedOutGateEl = document.getElementById("prof-logged-out-gate");
  const contentWrapper = document.getElementById("prof-content-wrapper");
  const nameEl = document.getElementById("prof-name");
  const handleEl = document.getElementById("prof-username");
  const bioEl = document.getElementById("prof-bio");
  const avatarBox = document.getElementById("prof-avatar-box");
  const tierBadge = document.getElementById("prof-tier-badge");
  const publicBadge = document.getElementById("prof-public-badge");
  const shareActions = document.getElementById("prof-share-actions");
  const rankEl = document.getElementById("prof-rank");
  const scoreEl = document.getElementById("prof-score");
  const solvesEl = document.getElementById("prof-solves");
  const modeSplitEl = document.getElementById("prof-mode-split");
  const passRateEl = document.getElementById("prof-pass-rate");
  const streakEl = document.getElementById("prof-streak");
  const langEl = document.getElementById("prof-lang");
  const joinedEl = document.getElementById("prof-joined");
  const catalogTotalEl = document.getElementById("prof-catalog-total");

  const rawPublicUsername = new URLSearchParams(window.location.search).get("u") || "";
  const publicUsername = rawPublicUsername.replace(/[\x00-\x1f\x7f<>\"'`;/\\]/g, "").trim().slice(0, 64);

  if (!publicUsername && (!currentUser || !currentSession?.access_token)) {
    activeShareUsername = "";
    notFoundEl?.classList.add("hidden");
    contentWrapper?.classList.add("hidden");
    loggedOutGateEl?.classList.remove("hidden");
    return;
  }

  loggedOutGateEl?.classList.add("hidden");
  bindHeatmapTooltip();

  const headers = {};
  if (currentSession?.access_token) {
    headers["Authorization"] = `Bearer ${currentSession.access_token}`;
  }
  const coldBanner = typeof scheduleColdStartBanner === "function"
    ? scheduleColdStartBanner("Waking up debugging sandbox...", 3000)
    : null;

  const doFetch =
    typeof window.authenticatedFetch === "function"
      ? window.authenticatedFetch
      : fetch;
  const catalogPromise = doFetch(`${API}/problems?category=All&difficulty=All&limit=5000`, { headers })
    .then((r) => (r.ok ? r.json() : null))
    .catch((err) => {
      console.warn("Catalog lookup fallback:", err);
      return null;
    });

  if (publicUsername) {
    try {
      const catData = await catalogPromise;
      const catalogMap = new Map();
      (catData?.problems || []).forEach((p) => catalogMap.set(Number(p.id), p));
      if (catalogTotalEl && catalogMap.size > 0) {
        catalogTotalEl.textContent = `${catalogMap.size.toLocaleString()} Challenges`;
      }
      await loadPublicProfileMode(publicUsername, catalogMap);
    } finally {
      coldBanner?.cancel();
    }
    return;
  }

  notFoundEl?.classList.add("hidden");
  contentWrapper?.classList.remove("hidden");
  publicBadge?.classList.add("hidden");

  const uid = currentUser?.id || "guest";
  let userSettingsProfile = {};
  try {
    userSettingsProfile = JSON.parse(localStorage.getItem(`lintiq_user_profile_${uid}`) || "{}") || {};
  } catch (_) {}

  let editorPrefs = {};
  try {
    editorPrefs = JSON.parse(localStorage.getItem("lintiq_editor_prefs_v1") || "{}") || {};
  } catch (_) {}

  const langMap = { python: "Python", java: "Java 21", cpp: "C++20", javascript: "JavaScript", typescript: "TypeScript", go: "Go 1.22" };
  const activeLang = userSettingsProfile.language || editorPrefs.defaultLanguage;
  if (langEl) langEl.textContent = langMap[activeLang] || "Python";

  if (!currentUser || !currentSession?.access_token) {
    coldBanner?.cancel();
    activeShareUsername = "";
    shareActions?.classList.add("hidden");
    const guestName = userSettingsProfile.full_name || "Guest Engineer";
    if (nameEl) nameEl.textContent = guestName;
    if (avatarBox) renderAvatarElement(avatarBox, getInitials(guestName));
    if (tierBadge) tierBadge.textContent = "★ Unranked";
    if (bioEl) bioEl.textContent = "Sign in to record verified submissions, XP, global rank, and interview performance.";
    if (rankEl) rankEl.textContent = "Unranked";
    if (scoreEl) scoreEl.textContent = "0";
    if (solvesEl) solvesEl.textContent = "0";
    if (modeSplitEl) modeSplitEl.textContent = "0 Practice · 0 Interview · 0 Real World";
    if (passRateEl) passRateEl.textContent = "0%";
    if (streakEl) streakEl.textContent = "0";
    if (joinedEl) joinedEl.textContent = "Guest";

    const catData = await catalogPromise;
    const catalogMap = new Map();
    (catData?.problems || []).forEach((p) => catalogMap.set(Number(p.id), p));
    if (catalogTotalEl && catalogMap.size > 0) {
      catalogTotalEl.textContent = `${catalogMap.size.toLocaleString()} Challenges`;
    }

    cachedSolveDates = [];
    populateHeatmapYearOptions(cachedSolveDates);
    renderActivityHeatmap(cachedSolveDates, selectedHeatmapYear);
    renderActivityChart(cachedSolveDates);
    renderDifficultyChart(new Set(), catalogMap);
    renderRecentPatchesFeed([], catalogMap, false);
    return;
  }

  const fallbackDisplayName = userSettingsProfile.full_name || getDisplayUsername(currentUser);
  const fallbackHandle = userSettingsProfile.username || "";
  activeShareUsername = fallbackHandle || fallbackDisplayName;
  shareActions?.classList.remove("hidden");
  renderProfileIdentityHeader(nameEl, handleEl, fallbackDisplayName, fallbackHandle);
  if (avatarBox) renderAvatarElement(avatarBox, getInitials(fallbackDisplayName));
  if (bioEl) bioEl.textContent = userSettingsProfile.bio || "Verified LeeIQ Engineer";

  if (joinedEl && currentUser.created_at) {
    const dt = new Date(currentUser.created_at);
    joinedEl.textContent = dt.toLocaleDateString(undefined, { month: "short", year: "numeric" });
  }

  let score = 0;
  let streak = 0;
  let solves = 0;
  let practiceSolved = 0;
  let interviewSolved = 0;
  let realWorldSolved = 0;
  let passRate = 0;
  let globalRank = null;
  let tierLabel = "Bug Hunter I";
  let diffBreakdown = null;
  let recentSubmissions = [];
  let backendActivityStats = { total_active_days: 0, current_streak: 0, max_streak: 0 };
  const solvedIdSet = new Set();
  cachedSolveDates = [];

  const profilePromise = doFetch(`${API}/api/profile/me`, {
    cache: "no-store",
    headers: { Authorization: `Bearer ${currentSession.access_token}` },
  })
    .then((r) => (r.ok ? r.json() : null))
    .catch((err) => {
      console.warn("Live /api/profile/me load failed:", err);
      return null;
    });

  let catData = null;
  let data = null;
  try {
    [catData, data] = await Promise.all([catalogPromise, profilePromise]);
  } finally {
    coldBanner?.cancel();
  }

  const catalogMap = new Map();
  (catData?.problems || []).forEach((p) => catalogMap.set(Number(p.id), p));
  if (catalogTotalEl && catalogMap.size > 0) {
    catalogTotalEl.textContent = `${catalogMap.size.toLocaleString()} Challenges`;
  }

  if (data) {
    const ident = data.identity || {};
    const resolvedName =
      ident.full_name ||
      data.full_name ||
      ident.display_name ||
      data.display_name ||
      userSettingsProfile.full_name ||
      fallbackDisplayName;
    const resolvedHandle = ident.username || data.username || "";
    renderProfileIdentityHeader(nameEl, handleEl, resolvedName, resolvedHandle);
    if (avatarBox) renderAvatarElement(avatarBox, ident.initials || getInitials(resolvedName));
    if (bioEl && data.bio) bioEl.textContent = data.bio;
    activeShareUsername = resolvedHandle || activeShareUsername;

    if (currentUser?.id) {
      try {
        const synced = {
          ...userSettingsProfile,
          full_name: resolvedName,
          username: resolvedHandle,
          bio: data.bio || userSettingsProfile.bio || "LeeIQ Bug Hunter",
        };
        localStorage.setItem(`lintiq_user_profile_${currentUser.id}`, JSON.stringify(synced));
      } catch (_) {}
      const navName = document.getElementById("user-display-name");
      if (navName) navName.textContent = resolvedName;
    }

    score = Number(data.total_xp ?? data.score ?? 0);
    streak = Number(data.current_streak ?? data.streak ?? 0);
    solves = Number(data.total_solved ?? data.solves ?? 0);
    try {
      localStorage.setItem("lintiq_score", String(score));
      localStorage.setItem("lintiq_solves", String(solves));
      localStorage.setItem("lintiq_streak", String(streak));
      if (currentUser?.id) localStorage.setItem("lintiq_active_user_id", String(currentUser.id));
    } catch (_) {}
    practiceSolved = Number(data.practice_solved ?? 0);
    interviewSolved = Number(data.interview_solved ?? 0);
    realWorldSolved = Number(data.real_world_solved ?? 0);
    passRate = Number(data.pass_rate ?? 0);
    globalRank = ident.rank ?? data.rank ?? null;
    tierLabel = ident.tier || data.tier || computeClientRankTier(score);
    diffBreakdown = data.difficulty_breakdown || null;
    cachedSolveDates = Array.isArray(data.solve_dates) ? data.solve_dates : [];
    recentSubmissions = Array.isArray(data.recent_submissions) && data.recent_submissions.length > 0
      ? data.recent_submissions
      : (Array.isArray(data.recent_solves) ? data.recent_solves.map((s) => ({ ...s, status: "passed" })) : []);

    backendActivityStats = {
      total_active_days: Number(data.total_active_days || 0),
      current_streak: streak,
      max_streak: Math.max(Number(data.max_streak || 0), streak),
    };

    (data.recent_solves || []).forEach((r) => {
      const n = Number(r.problem_id);
      if (Number.isFinite(n)) solvedIdSet.add(n);
    });
  }

  populateHeatmapYearOptions(cachedSolveDates);
  renderActivityHeatmap(cachedSolveDates, selectedHeatmapYear, backendActivityStats);
  renderActivityChart(cachedSolveDates);
  renderDifficultyChart(solvedIdSet, catalogMap, diffBreakdown);
  renderRecentPatchesFeed(recentSubmissions, catalogMap, true);

  if (rankEl) rankEl.textContent = globalRank ? `#${globalRank}` : "Unranked";
  if (tierBadge) tierBadge.textContent = `★ ${tierLabel}`;
  if (scoreEl) scoreEl.textContent = score.toLocaleString();
  if (solvesEl) solvesEl.textContent = String(solves);
  if (modeSplitEl) modeSplitEl.textContent = `${practiceSolved} Practice · ${interviewSolved} Interview · ${realWorldSolved} Real World`;
  if (passRateEl) passRateEl.textContent = `${passRate}%`;
  if (streakEl) streakEl.textContent = String(streak);
}

window.loadProfilePage = loadProfilePage;

function syncProfileAvatarButtons() {
  const hasPhoto = typeof getSavedCustomAvatar === "function" && Boolean(getSavedCustomAvatar());
  document.getElementById("prof-avatar-remove-btn")?.classList.toggle("hidden", !hasPhoto);
}

window.openProfilePhotoPicker = function () {
  document.getElementById("prof-avatar-file-input")?.click();
};

window.removeProfilePhoto = function () {
  if (typeof removeCustomAvatar === "function") {
    removeCustomAvatar(syncProfileAvatarButtons);
  }
};

window.addEventListener("DOMContentLoaded", async () => {
  const fileInput = document.getElementById("prof-avatar-file-input");
  if (fileInput) {
    fileInput.addEventListener("change", (e) => {
      const file = e.target?.files?.[0];
      if (file && typeof saveCustomAvatarFromFile === "function") {
        saveCustomAvatarFromFile(file, syncProfileAvatarButtons);
      }
      e.target.value = "";
    });
  }
  syncProfileAvatarButtons();
  await initAuth();
  await loadProfilePage();
  supabaseClient.auth.onAuthStateChange(() => {
    loadProfilePage();
    syncProfileAvatarButtons();
  });
});
