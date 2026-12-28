// --- 1. DIRECTORY STATE (API, supabaseClient, auth & helpers provided by shared.js) ---
let allProblems = [];
let filteredProblems = [];
let solvedIdSet = new Set();
let dailyCountdownInterval = null;

let activeCategory = "All";
let activeDifficulty = "All";
let activeStatus = "All";
let searchQuery = "";
let currentPage = 1;
let pageSize = 25;
let hasPlayedInitialRowCascade = false;

let dirAuthListenerRegistered = false;
let lastDirAuthUserId = undefined;
const dirInFlightRequests = new Map();
const dirLastLoadedKeys = {
  categories: null,
  stats: null,
  daily: null,
  problems: null,
};
const dirRequestSeq = {
  categories: 0,
  stats: 0,
  daily: 0,
  problems: 0,
};

function getDirStateKey(mode = getDirectoryMode(), userId = currentUser?.id || null) {
  return `${mode}::${userId || "guest"}`;
}

function runCoalescedDirTask(slot, requestKey, options, taskFn) {
  const force = Boolean(options && options.force);
  const existing = dirInFlightRequests.get(slot);
  if (!force && existing && existing.key === requestKey) {
    return existing.promise;
  }
  if (!force && dirLastLoadedKeys[slot] === requestKey) {
    return Promise.resolve();
  }

  const seq = (dirRequestSeq[slot] = (dirRequestSeq[slot] || 0) + 1);
  const promise = (async () => {
    const ok = await taskFn(() => seq === dirRequestSeq[slot]);
    if (ok && seq === dirRequestSeq[slot]) {
      dirLastLoadedKeys[slot] = requestKey;
    }
  })().finally(() => {
    const active = dirInFlightRequests.get(slot);
    if (active && active.promise === promise) {
      dirInFlightRequests.delete(slot);
    }
  });

  dirInFlightRequests.set(slot, { key: requestKey, promise });
  return promise;
}

// --- 2. UTILITIES ---
function syncDirModeSwitcher() {
  const active = getDirectoryMode();
  document.querySelectorAll(".dir-mode-pill").forEach((el) => {
    const isMatch = el.getAttribute("data-dir-mode") === active;
    el.classList.toggle("border-emerald-500/50", isMatch);
    el.classList.toggle("border-white/[0.08]", !isMatch);
    el.classList.toggle("hover:border-white/20", !isMatch);
    const statusEl = el.querySelector(".dir-mode-status");
    if (statusEl) {
      statusEl.textContent = isMatch ? "Active" : "Select";
      statusEl.classList.toggle("text-emerald-400", isMatch);
      statusEl.classList.toggle("text-zinc-500", !isMatch);
    }
  });
}

function getDirectoryMode() {
  if (typeof window.getActiveMode === "function") {
    return window.getActiveMode();
  }
  try {
    const rawUrl = new URLSearchParams(window.location.search).get("mode");
    const normUrl = String(rawUrl || "").trim().toLowerCase();
    if (normUrl === "interview" || normUrl === "practice" || normUrl === "real_world" || normUrl === "real-world") {
      const m = normUrl === "real-world" ? "real_world" : normUrl;
      sessionStorage.setItem("lintiq_mode", m);
      return m;
    }
    const saved = String(sessionStorage.getItem("lintiq_mode") || "").trim().toLowerCase();
    if (saved === "interview" || saved === "practice" || saved === "real_world") return saved;
  } catch (_) {}
  return "practice";
}

function buildWorkspaceProblemUrl(problemId = null) {
  const mode = encodeURIComponent(getDirectoryMode());
  if (problemId !== null && problemId !== undefined && problemId !== "") {
    return `workspace.html?mode=${mode}&id=${encodeURIComponent(problemId)}`;
  }
  return `workspace.html?mode=${mode}`;
}

function formatTimeAgo(timestampMs) {
  if (!timestampMs) return "Ready";
  const diffSec = Math.max(0, Math.floor((Date.now() - timestampMs) / 1000));
  if (diffSec < 60) return "Updated just now";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `Updated ${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `Updated ${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  return `Updated ${days}d ago`;
}

function getLastActiveProblem() {
  const mode = getDirectoryMode();
  try {
    const scoped = localStorage.getItem(`lintiq_last_active_problem_${mode}`);
    if (scoped) return JSON.parse(scoped);
    if (mode === "practice") {
      return JSON.parse(
        localStorage.getItem("lintiq_last_active_problem") || "null",
      );
    }
  } catch (_) {}
  return null;
}

function getLocalSolvedIds() {
  const uid = currentUser?.id || "guest";
  const mode = getDirectoryMode();
  const ids = new Set();
  try {
    const map =
      JSON.parse(
        localStorage.getItem(`lintiq_solved_map_${mode}_${uid}`) || "{}",
      ) || {};
    Object.keys(map).forEach((k) => {
      const n = Number(k);
      if (Number.isFinite(n)) ids.add(n);
    });
  } catch (_) {}
  return ids;
}

// --- 3. USER STATS (Auth modals & navbar state handled by shared.js) ---
async function syncDirUserStats(options = {}) {
  const mode = getDirectoryMode();
  const uid = currentUser?.id || null;
  const requestKey = getDirStateKey(mode, uid);

  return runCoalescedDirTask("stats", requestKey, options, async (isCurrent) => {
    let streak =
      typeof getEffectiveLocalStreak === "function"
        ? getEffectiveLocalStreak()
        : 0;
    let score = parseInt(localStorage.getItem("lintiq_score") || "0", 10);
    let solves = parseInt(localStorage.getItem("lintiq_solves") || "0", 10);
    let loadedCleanly = true;

    if (uid) {
      let usedBackendProfile = false;
      try {
        if (currentSession?.access_token) {
          const doFetch =
            typeof window.authenticatedFetch === "function"
              ? window.authenticatedFetch
              : fetch;
          const res = await doFetch(
            `${API}/profile/${encodeURIComponent(uid)}`,
            {
              headers: { Authorization: `Bearer ${currentSession.access_token}` },
            },
          );
          if (!isCurrent()) return false;
          if (res.ok) {
            const backendProfile = await res.json();
            if (!isCurrent()) return false;
            score = Math.max(score, Number(backendProfile.total_xp ?? backendProfile.score ?? 0));
            streak = Number(
              backendProfile.current_streak ?? backendProfile.streak ?? 0,
            );
            solves = Math.max(solves, Number(backendProfile.total_solved ?? backendProfile.solves ?? 0));
            usedBackendProfile = true;
          }
        }

        if (!usedBackendProfile) {
          const { data: profile } = await supabaseClient
            .from("user_profiles")
            .select("score, streak, solves")
            .eq("id", uid)
            .maybeSingle();
          if (!isCurrent()) return false;

          if (profile) {
            score = Math.max(score, profile.score || 0);
            solves = Math.max(solves, profile.solves || 0);
          }
        }

        // Also pull cloud solved problem IDs & fallback IST streak if backend wasn't reached
        let cloudSolves = null;
        const cloudResWithMode = await supabaseClient
          .from("user_solves")
          .select("problem_id, mode, solved_at")
          .eq("user_id", uid);
        if (!isCurrent()) return false;
        if (!cloudResWithMode.error && Array.isArray(cloudResWithMode.data)) {
          cloudSolves = cloudResWithMode.data;
        } else {
          const legacyRes = await supabaseClient
            .from("user_solves")
            .select("problem_id, solved_at")
            .eq("user_id", uid);
          if (!isCurrent()) return false;
          cloudSolves = legacyRes.data;
        }

        if (Array.isArray(cloudSolves)) {
          if (mode === "practice" || mode === "real_world") {
            _filterCloudSolvesForMode(cloudSolves, mode).forEach((row) => {
              const n = Number(row.problem_id);
              if (Number.isFinite(n)) solvedIdSet.add(n);
            });
          }
          if (
            !usedBackendProfile &&
            typeof computeIstStreakFromSolveDates === "function"
          ) {
            streak = computeIstStreakFromSolveDates(
              cloudSolves.map((r) => r.solved_at),
            ).currentStreak;
          }
        }
      } catch (err) {
        loadedCleanly = false;
        console.warn("Cloud stats read fallback:", err);
      }
    }

    if (!isCurrent()) return false;

    const dirStreakEl = document.getElementById("dir-streak");
    if (dirStreakEl) dirStreakEl.textContent = streak;
    const statStreakEl = document.getElementById("stat-streak");
    if (statStreakEl) {
      statStreakEl.textContent = `${streak} ${streak === 1 ? "Day" : "Days"}`;
    }
    const statScoreEl = document.getElementById("stat-score");
    if (statScoreEl) {
      statScoreEl.textContent = `${score.toLocaleString()} pts`;
    }
    const statSolvesEl = document.getElementById("stat-solves");
    if (statSolvesEl) {
      statSolvesEl.textContent = `${Math.max(solves, solvedIdSet.size)} Bugs`;
    }
    return loadedCleanly;
  });
}

const DEFAULT_REAL_WORLD_SECTORS = [
  "Fintech",
  "E-Commerce",
  "SaaS Security",
  "Logistics",
  "Healthcare",
  "Cloud & Infra",
];

function renderRealWorldSectorPills(extraSectorNames = [], countsMap = null, totalCount = null) {
  const mode = getDirectoryMode();
  if (mode !== "real_world") return;
  const catBar = document.getElementById("dir-category-bar");
  const sectorSelect = document.getElementById("dir-sector");

  const mergedNames = [...DEFAULT_REAL_WORLD_SECTORS];
  const seenLower = new Set(mergedNames.map((n) => n.toLowerCase()));
  (extraSectorNames || []).forEach((raw) => {
    const clean = String(raw || "").trim();
    if (!clean || clean.toLowerCase() === "all" || clean.toLowerCase() === "general") return;
    if (!seenLower.has(clean.toLowerCase())) {
      seenLower.add(clean.toLowerCase());
      mergedNames.push(clean);
    }
  });

  if (sectorSelect) {
    const prevVal = sectorSelect.value || activeCategory || "All";
    sectorSelect.innerHTML = "";
    const allOpt = document.createElement("option");
    allOpt.value = "All";
    allOpt.textContent = "Sector: All Sectors";
    sectorSelect.appendChild(allOpt);
    mergedNames.forEach((name) => {
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      sectorSelect.appendChild(opt);
    });
    sectorSelect.value = mergedNames.includes(prevVal) || prevVal === "All" ? prevVal : "All";
  }

  if (!catBar) return;
  const items = [{ key: "All", label: "All Sectors" }].concat(
    mergedNames.map((name) => ({ key: name, label: name })),
  );

  catBar.innerHTML = "";
  items.forEach((s, idx) => {
    const isActive =
      (activeCategory || "All").toLowerCase() === s.key.toLowerCase();
    const btn = document.createElement("button");
    btn.type = "button";
    btn.setAttribute("data-cat", s.key);
    btn.className = isActive
      ? "dir-cat-pill px-3 py-1.5 rounded-lg font-medium bg-white/[0.08] text-white border border-white/[0.1] shrink-0 cursor-pointer transition"
      : "dir-cat-pill px-3 py-1.5 rounded-lg font-normal bg-transparent border border-transparent text-zinc-400 hover:text-zinc-100 hover:bg-white/[0.04] shrink-0 cursor-pointer transition";
    btn.addEventListener("click", () => setDirCategory(s.key));

    btn.appendChild(document.createTextNode(`${s.label} `));
    const badge = document.createElement("span");
    badge.className = "ml-1 opacity-65 tabular-nums";
    badge.id = `cat-count-${s.key}`;
    if (s.key === "All") {
      badge.textContent =
        totalCount !== null ? Number(totalCount).toLocaleString() : "...";
    } else if (countsMap && countsMap.has(s.key)) {
      badge.textContent = Number(countsMap.get(s.key) || 0).toLocaleString();
    } else {
      badge.textContent = "";
    }
    btn.appendChild(badge);
    catBar.appendChild(btn);
  });
}

function setupRealWorldDirectoryControls() {
  const mode = getDirectoryMode();
  const sectorSelect = document.getElementById("dir-sector");
  const headerSubtitle = document.getElementById("dir-header-subtitle");
  if (sectorSelect) {
    sectorSelect.classList.toggle("hidden", mode !== "real_world");
  }
  if (mode === "real_world") {
    renderRealWorldSectorPills();
  }
  if (headerSubtitle && mode === "real_world") {
    headerSubtitle.textContent =
      "Production incidents, security flaws & real-world service bugs.";
  }
}

function handleDirSectorChange(sectorValue) {
  setDirCategory(sectorValue || "All");
}
window.handleDirSectorChange = handleDirSectorChange;

function syncDirActiveUIState() {}

// Also filter per mode when syncing solved IDs from Supabase
function _filterCloudSolvesForMode(cloudSolves, mode) {
  if (!Array.isArray(cloudSolves)) return [];
  if (mode === "interview") return [];
  return cloudSolves.filter((row) => {
    const rowMode = row.mode ? String(row.mode).trim().toLowerCase() : "practice";
    return rowMode === mode;
  });
}
async function loadCategories(options = {}) {
  const mode = getDirectoryMode();
  return runCoalescedDirTask("categories", mode, options, async (isCurrent) => {
    try {
      const res = await fetch(
        `${API}/categories?mode=${encodeURIComponent(mode)}`,
      );
      if (!res.ok || !isCurrent()) return false;
      const data = await res.json();
      if (!isCurrent()) return false;

      if (mode === "real_world") {
        const countsMap = new Map();
        const extraNames = [];
        (data.categories || []).forEach((c) => {
          const name = String(c.name || "").trim();
          if (!name) return;
          countsMap.set(name, Number(c.count || 0));
          extraNames.push(name);
        });
        renderRealWorldSectorPills(extraNames, countsMap, Number(data.total || 0));
      } else {
        const allBadge = document.getElementById("cat-count-All");
        if (allBadge)
          allBadge.textContent = Number(data.total || 0).toLocaleString();

        (data.categories || []).forEach((c) => {
          const badge = document.getElementById(`cat-count-${c.name}`);
          if (badge) badge.textContent = Number(c.count || 0).toLocaleString();
        });
      }
      return true;
    } catch (err) {
      console.warn("Could not load category counts:", err);
      return false;
    }
  });
}

async function loadAllProblems(options = {}) {
  const tbody = document.getElementById("directory-rows");
  const footerStatus = document.getElementById("dir-sync-footer");
  const mode = getDirectoryMode();
  const uid = currentUser?.id || null;
  const requestKey = getDirStateKey(mode, uid);

  return runCoalescedDirTask("problems", requestKey, options, async (isCurrent) => {
    try {
      const headers = {};
      if (currentSession?.access_token) {
        headers["Authorization"] = `Bearer ${currentSession.access_token}`;
      }

      const doFetch =
        typeof window.authenticatedFetch === "function"
          ? window.authenticatedFetch
          : fetch;
      const res = await doFetch(
        `${API}/problems?mode=${encodeURIComponent(mode)}&category=All&difficulty=All&limit=5000`,
        { headers },
      );
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (!isCurrent()) return false;

      const localSolved = getLocalSolvedIds();
      localSolved.forEach((id) => solvedIdSet.add(id));

      allProblems = (data.problems || []).map((p) => {
        if (p.solved) solvedIdSet.add(Number(p.id));
        return {
          ...p,
          solved: Boolean(p.solved) || solvedIdSet.has(Number(p.id)),
        };
      });

      // Update category badges from exact deduplicated catalog if /categories hasn't filled yet
      if (mode === "real_world") {
        const sectorCounts = new Map();
        const sectorNames = [];
        allProblems.forEach((p) => {
          const sec = String(p.sector || p.category || "").trim();
          if (!sec || sec.toLowerCase() === "general") return;
          if (!sectorCounts.has(sec)) sectorNames.push(sec);
          sectorCounts.set(sec, (sectorCounts.get(sec) || 0) + 1);
        });
        renderRealWorldSectorPills(sectorNames, sectorCounts, allProblems.length);
      } else {
        const allCountEl = document.getElementById("cat-count-All");
        if (allCountEl && allCountEl.textContent === "...") {
          allCountEl.textContent = allProblems.length.toLocaleString();
        }
      }

      if (footerStatus) {
        footerStatus.textContent = `${allProblems.length.toLocaleString()} Catalog Bugs Loaded`;
      }
      if (typeof window.syncTrackCountBadges === "function" && allProblems.length > 0) {
        window.syncTrackCountBadges({ [mode]: allProblems.length });
      }

      renderActiveSessionCard();
      applyFiltersAndRender();
      return true;
    } catch (err) {
      if (!isCurrent()) return false;
      console.error("Failed to fetch problems:", err);
      if (footerStatus) footerStatus.textContent = "Backend unreachable";
      if (tbody) {
        tbody.innerHTML = `
        <tr>
          <td colspan="6" class="py-12 text-center space-y-3">
            <div class="text-rose-400 font-mono">Could not load problems from ${escapeHtml(API)}</div>
            <div class="text-xs text-gray-500">Make sure your FastAPI server is running (or Render has finished waking up).</div>
            <button onclick="loadAllProblems({ force: true })" class="px-4 py-1.5 bg-accent hover:bg-accent-hover text-black font-semibold rounded-lg text-xs cursor-pointer">
              Retry Connection
            </button>
          </td>
        </tr>
      `;
      }
      return false;
    }
  });
}

// --- 5. FILTERING, PROGRESS STATS & ACTIVE SESSION ---
function setDirCategory(cat) {
  activeCategory = cat;
  currentPage = 1;

  const sectorSelect = document.getElementById("dir-sector");
  if (sectorSelect && getDirectoryMode() === "real_world") {
    sectorSelect.value = cat || "All";
  }

  document.querySelectorAll(".dir-cat-pill").forEach((btn) => {
    const pillCat = btn.getAttribute("data-cat") || "";
    const isMatch =
      cat === "Edge Cases & Off-by-One"
        ? pillCat === "Edge Cases" || pillCat === "Off-by-One"
        : pillCat === cat;
    if (isMatch) {
      btn.className =
        "dir-cat-pill px-3 py-1.5 rounded-lg font-medium bg-white/[0.08] text-white border border-white/[0.1] shrink-0 cursor-pointer transition";
    } else {
      btn.className =
        "dir-cat-pill px-3 py-1.5 rounded-lg font-normal bg-transparent border border-transparent text-zinc-400 hover:text-zinc-100 hover:bg-white/[0.04] shrink-0 cursor-pointer transition";
    }
  });

  applyFiltersAndRender();
}
window.setDirCategory = setDirCategory;

function handleDirFilterChange() {
  searchQuery = (document.getElementById("dir-search")?.value || "")
    .trim()
    .toLowerCase();
  activeDifficulty = document.getElementById("dir-difficulty")?.value || "All";
  activeStatus = document.getElementById("dir-status")?.value || "All";
  currentPage = 1;
  applyFiltersAndRender();
}
window.handleDirFilterChange = handleDirFilterChange;

function syncDirLevelCards(selected) {
  document.querySelectorAll(".dir-level-btn").forEach((btn) => {
    const isSel = selected !== "All" && btn.getAttribute("data-level") === selected;
    btn.classList.toggle("is-selected", isSel);
    btn.classList.toggle("border-emerald-500/60", isSel);
    btn.classList.toggle("bg-emerald-500/[0.07]", isSel);
    btn.classList.toggle("border-white/[0.08]", !isSel);
    btn.classList.toggle("bg-[#141922]", !isSel);
    const check = btn.querySelector(".dir-level-check");
    if (check) check.classList.toggle("hidden", !isSel);
  });
}

function selectDirDifficulty(level) {
  const diffEl = document.getElementById("dir-difficulty");
  const current = diffEl ? diffEl.value : "All";
  const next = current === level ? "All" : level;
  if (diffEl) diffEl.value = next;
  syncDirLevelCards(next);
  handleDirFilterChange();
}
window.selectDirDifficulty = selectDirDifficulty;

function resetDirFilters() {
  const searchEl = document.getElementById("dir-search");
  const diffEl = document.getElementById("dir-difficulty");
  const statusEl = document.getElementById("dir-status");
  const sectorEl = document.getElementById("dir-sector");
  if (searchEl) searchEl.value = "";
  if (diffEl) diffEl.value = "All";
  if (statusEl) statusEl.value = "All";
  if (sectorEl) sectorEl.value = "All";
  syncDirLevelCards("All");
  searchQuery = "";
  activeDifficulty = "All";
  activeStatus = "All";
  setDirCategory("All");
}
window.resetDirFilters = resetDirFilters;

function getDirDifficultyMeta(rawDiff) {
  const norm = String(rawDiff || "Medium").trim().toLowerCase();
  if (norm === "very easy") {
    return {
      label: "Very Easy",
      rank: 0,
      pillClass: "bg-white/[0.04] text-zinc-400 border-white/[0.08]",
      tableBadgeClass: "bg-white/[0.04] text-zinc-400 border border-white/[0.08]",
    };
  }
  if (norm === "easy") {
    return {
      label: "Easy",
      rank: 1,
      pillClass: "bg-white/[0.05] text-zinc-300 border-white/[0.1]",
      tableBadgeClass: "bg-white/[0.05] text-zinc-300 border border-white/[0.1]",
    };
  }
  if (norm === "hard") {
    return {
      label: "Hard",
      rank: 3,
      pillClass: "bg-white/[0.08] text-white border-white/[0.16]",
      tableBadgeClass: "bg-white/[0.08] text-white border border-white/[0.16]",
    };
  }
  return {
    label: "Medium",
    rank: 2,
    pillClass: "bg-white/[0.06] text-zinc-200 border-white/[0.12]",
    tableBadgeClass: "bg-white/[0.06] text-zinc-200 border border-white/[0.12]",
  };
}

function updateProficiencyCard(trackProblems) {
  const total = trackProblems.length;
  const isInterviewMode = getDirectoryMode() === "interview";
  let veryEasyTotal = 0,
    veryEasySolved = 0;
  let easyTotal = 0,
    easySolved = 0;
  let medTotal = 0,
    medSolved = 0;
  let hardTotal = 0,
    hardSolved = 0;

  trackProblems.forEach((p) => {
    const isSolved = p.solved || solvedIdSet.has(Number(p.id));
    const d = (p.difficulty || "").toLowerCase();
    if (d === "very easy") {
      veryEasyTotal++;
      if (isSolved) veryEasySolved++;
    } else if (d === "easy") {
      easyTotal++;
      if (isSolved) easySolved++;
    } else if (d === "hard") {
      hardTotal++;
      if (isSolved) hardSolved++;
    } else {
      medTotal++;
      if (isSolved) medSolved++;
    }
  });

  const totalSolved = veryEasySolved + easySolved + medSolved + hardSolved;
  const pct = total > 0 ? ((totalSolved / total) * 100).toFixed(1) : "0.0";

  const showVeryEasy = getDirectoryMode() === "practice";
  const veryEasyOpt = document.getElementById("dir-opt-very-easy");
  if (veryEasyOpt) veryEasyOpt.hidden = !showVeryEasy;

  const levelVeryEasyBtn = document.getElementById("dir-level-btn-Very Easy");
  if (levelVeryEasyBtn) levelVeryEasyBtn.classList.toggle("hidden", !showVeryEasy);
  const levelMetaEl = document.getElementById("level-summary-meta");
  if (levelMetaEl) {
    const levelCount = showVeryEasy ? 4 : 3;
    levelMetaEl.textContent = `(${levelCount} levels, ${total.toLocaleString()} bugs)`;
  }
  const lvlVeryEasyCount = document.getElementById("level-count-veryeasy");
  if (lvlVeryEasyCount) lvlVeryEasyCount.textContent = `${veryEasyTotal.toLocaleString()} problems`;
  const lvlEasyCount = document.getElementById("level-count-easy");
  if (lvlEasyCount) lvlEasyCount.textContent = `${easyTotal.toLocaleString()} problems`;
  const lvlMedCount = document.getElementById("level-count-medium");
  if (lvlMedCount) lvlMedCount.textContent = `${medTotal.toLocaleString()} problems`;
  const lvlHardCount = document.getElementById("level-count-hard");
  if (lvlHardCount) lvlHardCount.textContent = `${hardTotal.toLocaleString()} problems`;
  const lvlSolvedEl = document.getElementById("level-solved-summary");
  if (lvlSolvedEl) {
    lvlSolvedEl.textContent = `All levels unlocked · ${totalSolved.toLocaleString()} solved`;
  }

  const progSolvedEl = document.getElementById("prog-solved");
  if (!progSolvedEl) return;

  const trackLabelEl = document.getElementById("prog-track-label");
  if (trackLabelEl) {
    trackLabelEl.textContent =
      activeCategory === "All" ? "ALL TRACKS" : activeCategory.toUpperCase();
  }
  progSolvedEl.textContent = totalSolved.toLocaleString();
  const progTotalEl = document.getElementById("prog-total");
  if (progTotalEl) progTotalEl.textContent = total.toLocaleString();
  const progPctEl = document.getElementById("prog-pct");
  if (progPctEl) progPctEl.textContent = `${pct}%`;

  const veryEasyWrap = document.getElementById("prog-very-easy-wrap");
  if (veryEasyWrap) veryEasyWrap.classList.toggle("hidden", !showVeryEasy);
  const barVeryEasy = document.getElementById("bar-very-easy");
  if (barVeryEasy) {
    barVeryEasy.classList.toggle("hidden", !showVeryEasy);
    barVeryEasy.style.width =
      total > 0 ? `${(veryEasySolved / total) * 100}%` : "0%";
  }
  const progVeryEasy = document.getElementById("prog-very-easy");
  if (progVeryEasy) {
    progVeryEasy.textContent = `Very Easy: ${veryEasySolved}/${veryEasyTotal}`;
  }

  const barEasy = document.getElementById("bar-easy");
  if (barEasy) barEasy.style.width = total > 0 ? `${(easySolved / total) * 100}%` : "0%";
  const barMed = document.getElementById("bar-med");
  if (barMed) barMed.style.width = total > 0 ? `${(medSolved / total) * 100}%` : "0%";
  const barHard = document.getElementById("bar-hard");
  if (barHard) barHard.style.width = total > 0 ? `${(hardSolved / total) * 100}%` : "0%";

  const progEasy = document.getElementById("prog-easy");
  if (progEasy) progEasy.textContent = `Easy: ${easySolved}/${easyTotal}`;
  const progMed = document.getElementById("prog-med");
  if (progMed) progMed.textContent = `Medium: ${medSolved}/${medTotal}`;
  const progHard = document.getElementById("prog-hard");
  if (progHard) progHard.textContent = `Hard: ${hardSolved}/${hardTotal}`;
  const progRemaining = document.getElementById("prog-remaining");
  if (progRemaining) {
    progRemaining.textContent = `${(total - totalSolved).toLocaleString()} Remaining in Track`;
  }
}

function renderActiveSessionCard() {
  const diffEl = document.getElementById("active-diff");
  if (!diffEl) return;

  const saved = getLastActiveProblem();
  const fallback =
    allProblems.find((p) => !p.solved && !solvedIdSet.has(Number(p.id))) ||
    allProblems[0];
  const target = saved && saved.id ? saved : fallback;
  if (!target) return;

  const diffMeta = getDirDifficultyMeta(target.difficulty || "Easy");
  diffEl.textContent = diffMeta.label;
  diffEl.className = `px-2 py-0.5 text-[11px] font-medium border rounded ${diffMeta.pillClass}`;

  document.getElementById("active-badge-text").textContent = saved
    ? "ACTIVE SESSION"
    : "NEXT RECOMMENDED";
  document.getElementById("active-updated").textContent = saved
    ? formatTimeAgo(saved.updatedAt)
    : "Ready to start";
  document.getElementById("active-meta").textContent =
    `${target.id} • ${target.category || "General"}`;
  document.getElementById("active-title").textContent =
    target.title || `Problem ${target.id}`;
  document.getElementById("active-desc").textContent =
    target.description ||
    target.description_preview ||
    "Inspect the buggy implementation and patch all edge cases.";

  const resumeBtn = document.getElementById("active-resume-btn");
  resumeBtn.href = buildWorkspaceProblemUrl(target.id);
  resumeBtn.textContent = saved
    ? `▶ Resume Problem ${target.id}`
    : `▶ Start Problem ${target.id}`;
}

function applyFiltersAndRender() {
  // Refresh solved flag from merged set
  allProblems.forEach((p) => {
    p.solved = Boolean(p.solved) || solvedIdSet.has(Number(p.id));
  });

  const trackScoped =
    activeCategory === "All"
      ? allProblems
      : activeCategory === "Edge Cases & Off-by-One"
        ? allProblems.filter((p) => {
            const c = (p.category || "").toLowerCase();
            return c === "edge cases" || c === "off-by-one";
          })
        : allProblems.filter((p) => {
            const c = (p.category || "").toLowerCase();
            const s = (p.sector || "").toLowerCase();
            const target = activeCategory.toLowerCase();
            return c === target || s === target;
          });

  updateProficiencyCard(trackScoped);

  filteredProblems = trackScoped.filter((p) => {
    if (
      activeDifficulty !== "All" &&
      (p.difficulty || "").toLowerCase() !== activeDifficulty.toLowerCase()
    ) {
      return false;
    }
    if (activeStatus === "Solved" && !p.solved) return false;
    if (activeStatus === "Todo" && p.solved) return false;

    if (searchQuery) {
      const cleanQ = searchQuery.replace(/^#/, "");
      const inId = String(p.id) === cleanQ;
      const inTitle = (p.title || "").toLowerCase().includes(searchQuery);
      const inCat = (p.category || "").toLowerCase().includes(searchQuery);
      const inSector = (p.sector || "").toLowerCase().includes(searchQuery);
      const inBugCat = (p.bug_category || "").toLowerCase().includes(searchQuery);
      const inTags =
        Array.isArray(p.tags) &&
        p.tags.some((t) => String(t).toLowerCase().includes(cleanQ));
      if (!inId && !inTitle && !inCat && !inSector && !inBugCat && !inTags) return false;
    }
    return true;
  });

  const totalPages = Math.max(1, Math.ceil(filteredProblems.length / pageSize));
  if (currentPage > totalPages) currentPage = totalPages;

  renderTablePage();
  renderPagination(totalPages);
}

// --- 6. TABLE & PAGINATION RENDERING ---
function renderTablePage() {
  const tbody = document.getElementById("directory-rows");
  const matchBadge = document.getElementById("table-match-badge");
  const rangeInfo = document.getElementById("page-range-info");

  if (matchBadge) {
    matchBadge.textContent = `${filteredProblems.length.toLocaleString()} problems`;
  }

  if (filteredProblems.length === 0) {
    if (rangeInfo) rangeInfo.textContent = "Showing 0 of 0 problems";
    tbody.innerHTML = `
      <tr>
        <td colspan="5" class="py-12 text-center text-gray-400">
          No challenges match your current filter.
          <button onclick="resetDirFilters()" class="text-emerald-400 hover:underline ml-1 cursor-pointer">Reset filters</button>
        </td>
      </tr>
    `;
    return;
  }

  const startIdx = (currentPage - 1) * pageSize;
  const endIdx = Math.min(startIdx + pageSize, filteredProblems.length);
  const pageItems = filteredProblems.slice(startIdx, endIdx);
  const lastActiveId = getLastActiveProblem()?.id;

  if (rangeInfo) {
    rangeInfo.textContent = `Showing ${startIdx + 1}–${endIdx} of ${filteredProblems.length.toLocaleString()} problems`;
  }

  const shouldCascadeRows = !hasPlayedInitialRowCascade && pageItems.length > 0;
  if (shouldCascadeRows) {
    hasPlayedInitialRowCascade = true;
  }

  tbody.innerHTML = pageItems
    .map((p, idx) => {
      const isActive = lastActiveId && Number(lastActiveId) === Number(p.id);
      const statusCell = p.solved
        ? `<span class="text-emerald-400 font-medium" title="Solved">✓</span>`
        : isActive
          ? `<span class="text-amber-400 font-medium" title="Active Session">✎</span>`
          : `<span class="text-zinc-600" title="Todo">•</span>`;

      const diffMeta = getDirDifficultyMeta(p.difficulty || "Medium");
      const diffBadge = `<span class="inline-flex items-center justify-center px-2 py-0.5 text-[11px] font-medium rounded whitespace-nowrap ${diffMeta.tableBadgeClass}">${escapeHtml(diffMeta.label)}</span>`;

      const sectorChipHtml = p.sector
        ? `<span class="text-[11px] bg-sky-500/10 border border-sky-500/20 px-1.5 py-0.5 rounded text-sky-300">${escapeHtml(p.sector)}</span>`
        : "";
      const bugCatChipHtml = p.bug_category
        ? `<span class="text-[11px] bg-violet-500/10 border border-violet-500/20 px-1.5 py-0.5 rounded text-violet-300">${escapeHtml(p.bug_category)}</span>`
        : "";

      const tagsHtml = (Array.isArray(p.tags) ? p.tags.slice(0, 3) : [])
        .map((tag) => {
          const clean = String(tag).replace(/^#+/, "").trim();
          return `<span class="text-[11px] bg-white/[0.04] border border-white/[0.07] px-1.5 py-0.5 rounded text-zinc-400">${escapeHtml(clean)}</span>`;
        })
        .join(" ");

      const assertsText =
        p.test_count > 0
          ? `${p.test_count} Assertion${p.test_count === 1 ? "" : "s"}`
          : "Sandbox Suite";

      const pid = Number(p.id);
      const problemHref = buildWorkspaceProblemUrl(pid);
      const actionHtml =
        isActive && !p.solved
          ? `<a href="${problemHref}" class="inline-flex items-center justify-center text-xs font-medium text-amber-400 hover:text-amber-300 whitespace-nowrap">Resume →</a>`
          : p.solved
            ? `<a href="${problemHref}" class="inline-flex items-center justify-center text-xs font-medium text-zinc-400 hover:text-white whitespace-nowrap">Review</a>`
            : `<a href="${problemHref}" class="inline-flex items-center justify-center px-2.5 py-1 text-xs font-medium text-zinc-200 bg-white/[0.06] hover:bg-white/[0.12] border border-white/[0.08] rounded-md transition whitespace-nowrap">Solve</a>`;

      const rowBg = isActive ? "bg-amber-500/[0.03]" : "";
      const rowEnterClass = shouldCascadeRows && idx < 12 ? " dir-row-enter" : "";
      const rowEnterStyle =
        shouldCascadeRows && idx < 12
          ? ` style="animation-delay: ${idx * 25}ms;"`
          : "";

      return `
      <tr class="hover:bg-white/[0.03] transition ${rowBg}${rowEnterClass}"${rowEnterStyle}>
        <td class="py-3.5 pl-6 pr-3 w-20 text-center">${statusCell}</td>
        <td class="py-3.5 text-left pl-4 pr-4">
          <div class="flex items-center gap-2 flex-wrap">
            <a href="${problemHref}" class="inline-flex items-baseline gap-4 font-medium text-zinc-100 hover:text-emerald-400 transition">
              <span class="text-zinc-500 tabular-nums shrink-0">${pid}.</span><span>${escapeHtml(p.title)}</span>
            </a>
            ${sectorChipHtml}${bugCatChipHtml}${tagsHtml}
          </div>
        </td>
        <td class="py-3.5 px-4 text-center text-zinc-400 text-xs whitespace-nowrap">${escapeHtml(p.category || "General")}</td>
        <td class="py-3.5 px-4 text-center text-zinc-400 text-xs tabular-nums whitespace-nowrap">${assertsText}</td>
        <td class="py-3.5 pl-4 pr-6 text-center">${actionHtml}</td>
      </tr>
    `;
    })
    .join("");
}

function renderPagination(totalPages) {
  const container = document.getElementById("pagination-controls");
  if (!container) return;

  const pages = [];
  const addPage = (p) => {
    if (!pages.includes(p)) pages.push(p);
  };

  addPage(1);
  for (
    let p = Math.max(2, currentPage - 1);
    p <= Math.min(totalPages - 1, currentPage + 1);
    p++
  ) {
    addPage(p);
  }
  if (totalPages > 1) addPage(totalPages);

  let html = `
    <button onclick="goToPage(${currentPage - 1})" ${currentPage <= 1 ? "disabled" : ""}
      class="px-2 py-1 rounded border border-surface-border bg-surface hover:bg-surface-hover disabled:opacity-35 cursor-pointer disabled:cursor-not-allowed">
      ‹
    </button>
  `;

  let prev = 0;
  pages.forEach((p) => {
    if (prev && p - prev > 1) {
      html += `<span class="px-1.5 text-gray-600">…</span>`;
    }
    const activeClass =
      p === currentPage
        ? "bg-white/[0.1] text-white font-medium border-white/[0.16]"
        : "bg-surface text-zinc-400 border-white/[0.08] hover:bg-white/[0.05] hover:text-white";
    html += `
      <button onclick="goToPage(${p})" class="px-2.5 py-1 rounded border text-xs transition cursor-pointer ${activeClass}">
        ${p}
      </button>
    `;
    prev = p;
  });

  html += `
    <button onclick="goToPage(${currentPage + 1})" ${currentPage >= totalPages ? "disabled" : ""}
      class="px-2 py-1 rounded border border-surface-border bg-surface hover:bg-surface-hover disabled:opacity-35 cursor-pointer disabled:cursor-not-allowed">
      ›
    </button>
  `;

  container.innerHTML = html;
}

function goToPage(page) {
  const totalPages = Math.max(1, Math.ceil(filteredProblems.length / pageSize));
  currentPage = Math.min(Math.max(1, page), totalPages);
  renderTablePage();
  renderPagination(totalPages);
  window.scrollTo({ top: 0, behavior: "smooth" });
}
window.goToPage = goToPage;

function changePageSize(size) {
  pageSize = parseInt(size, 10) || 25;
  currentPage = 1;
  applyFiltersAndRender();
}
window.changePageSize = changePageSize;

function jumpToProblemNumber(event) {
  event.preventDefault();
  const input = document.getElementById("goto-problem-input");
  const id = parseInt(input?.value, 10);
  if (!Number.isFinite(id) || id < 1) return;

  const exists = allProblems.find((p) => Number(p.id) === id);
  if (exists) {
    window.location.href = buildWorkspaceProblemUrl(Number(exists.id));
  } else {
    showToast(`Problem #${id} was not found in the catalog.`, "warn");
  }
}
window.jumpToProblemNumber = jumpToProblemNumber;

function pickRandomProblem() {
  const pool = filteredProblems.length > 0 ? filteredProblems : allProblems;
  if (pool.length === 0) {
    window.location.href = buildWorkspaceProblemUrl();
    return;
  }
  const unsolved = pool.filter((p) => !p.solved);
  const candidates = unsolved.length > 0 ? unsolved : pool;
  const pick = candidates[Math.floor(Math.random() * candidates.length)];
  window.location.href = buildWorkspaceProblemUrl(pick.id);
}
window.pickRandomProblem = pickRandomProblem;

// --- 7. BUG OF THE DAY BANNER & COUNTDOWN ---
function stopDailyCountdown() {
  if (dailyCountdownInterval !== null) {
    clearInterval(dailyCountdownInterval);
    dailyCountdownInterval = null;
  }
}

function startDailyCountdown(resetsAt) {
  stopDailyCountdown();
  const countdownEl = document.getElementById("daily-bug-countdown");
  if (!countdownEl || !resetsAt) return;

  const targetMs = new Date(resetsAt).getTime();
  if (Number.isNaN(targetMs)) return;

  countdownEl.title = "Resets daily at 12:00 AM IST (UTC+05:30)";

  let refreshed = false;
  const tick = () => {
    const diffSec = Math.max(0, Math.floor((targetMs - Date.now()) / 1000));
    if (diffSec <= 0) {
      countdownEl.textContent = "Resetting...";
      stopDailyCountdown();
      if (!refreshed) {
        refreshed = true;
        setTimeout(() => loadDailyChallenge({ force: true }), 1200);
      }
      return;
    }
    const hrs = Math.floor(diffSec / 3600);
    const mins = Math.floor((diffSec % 3600) / 60);
    const secs = diffSec % 60;
    countdownEl.textContent = `Resets in ${hrs}h ${String(mins).padStart(2, "0")}m ${String(secs).padStart(2, "0")}s (IST)`;
  };

  tick();
  dailyCountdownInterval = setInterval(tick, 1000);
}

async function loadDailyChallenge(options = {}) {
  const banner = document.getElementById("daily-bug-banner");
  if (!banner) return;
  const mode = getDirectoryMode();
  const uid = currentUser?.id || null;
  const requestKey = getDirStateKey(mode, uid);

  if (mode === "real_world") {
    stopDailyCountdown();
    banner.classList.add("hidden");
    dirLastLoadedKeys.daily = requestKey;
    return;
  }

  return runCoalescedDirTask("daily", requestKey, options, async (isCurrent) => {
    try {
      const headers = {};
      if (currentSession?.access_token) {
        headers["Authorization"] = `Bearer ${currentSession.access_token}`;
      }
      const doFetch =
        typeof window.authenticatedFetch === "function"
          ? window.authenticatedFetch
          : fetch;
      const res = await doFetch(
        `${API}/daily-challenge?mode=${encodeURIComponent(mode)}`,
        { headers },
      );
      if (!res.ok || !isCurrent()) return false;
      const rawText = await res.text();
      if (!isCurrent()) return false;
      const data = rawText ? JSON.parse(rawText) : null;
      if (!data || !data.problem) {
        banner.classList.add("hidden");
        return true;
      }

      const prob = data.problem;
      const pid = Number(prob.id);
      const problemHref = buildWorkspaceProblemUrl(pid);
      const titleLink = document.getElementById("daily-bug-title-link");
      const diffEl = document.getElementById("daily-bug-diff");
      const catEl = document.getElementById("daily-bug-category");
      const actionEl = document.getElementById("daily-bug-action");

      if (titleLink) {
        titleLink.href = problemHref;
        titleLink.innerHTML = `<span class="text-amber-300 tabular-nums mr-1.5">${escapeHtml(pid)}.</span>${escapeHtml(prob.title || "Daily Challenge")}`;
      }

      const dailyDiffMeta = getDirDifficultyMeta(prob.difficulty || "Hard");
      if (diffEl) {
        diffEl.textContent = dailyDiffMeta.label;
        diffEl.className = `px-2 py-0.5 text-xs font-medium rounded border ${dailyDiffMeta.pillClass}`;
      }

      if (catEl) {
        catEl.textContent = prob.category || "General";
      }

      const dailyDateKey = data.date_ist || data.date_utc;
      const localDone = dailyDateKey
        ? localStorage.getItem(`lintiq_daily_done_${mode}_${dailyDateKey}`) ===
          String(pid)
        : false;
      const isCompletedToday = Boolean(data.completed_today) || localDone;

      if (actionEl) {
        if (isCompletedToday) {
          actionEl.innerHTML = `
            <div class="flex items-center gap-2">
              <span class="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-emerald-500/10 border border-emerald-500/25 text-emerald-300 text-xs font-medium whitespace-nowrap">✓ Completed Today</span>
              <a href="${problemHref}" class="px-3 py-2 rounded-lg bg-white/[0.06] hover:bg-white/[0.1] border border-white/[0.08] text-xs text-zinc-200 hover:text-white transition whitespace-nowrap">Review →</a>
            </div>
          `;
        } else {
          actionEl.innerHTML = `
            <a id="daily-bug-cta" href="${problemHref}" class="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-white/[0.08] hover:bg-white/[0.12] border border-white/[0.1] text-white text-xs font-medium transition whitespace-nowrap">Solve Daily Bug →</a>
          `;
        }
      }

      banner.classList.remove("hidden");
      startDailyCountdown(data.resets_at_utc || data.resets_at);
      return true;
    } catch (err) {
      console.warn("Could not load daily challenge banner:", err);
      return false;
    }
  });
}

function getInitialCategoryFromUrl() {
  try {
    const raw = (new URLSearchParams(window.location.search).get("category") || "").trim();
    if (!raw || raw.toLowerCase() === "all") return "All";
    const allowed = [
      "Algorithms",
      "Data Structures",
      "Off-by-One",
      "Edge Cases",
      "Type Coercion",
      "Memory & State",
      "Concurrency",
      "Edge Cases & Off-by-One",
    ];
    const match = allowed.find((c) => c.toLowerCase() === raw.toLowerCase());
    return match || "All";
  } catch (_) {
    return "All";
  }
}

// --- 8. BOOTSTRAP ---
async function initDirectory() {
  syncDirModeSwitcher();
  setupRealWorldDirectoryControls();
  const initialCat = getInitialCategoryFromUrl();
  if (initialCat !== "All") {
    setDirCategory(initialCat);
  }
  await initAuth();

  lastDirAuthUserId = currentUser?.id || null;

  if (!dirAuthListenerRegistered && window.supabaseClient?.auth) {
    dirAuthListenerRegistered = true;
    supabaseClient.auth.onAuthStateChange(async (event, newSession) => {
      const incomingSession = newSession || null;
      const incomingUser = incomingSession?.user || null;
      const incomingUid = incomingUser?.id || null;

      currentSession = incomingSession;
      currentUser = incomingUser;

      // Skip INITIAL_SESSION replay and redundant events (TOKEN_REFRESHED, USER_UPDATED, duplicate SIGNED_IN) for the same user
      if (event === "INITIAL_SESSION" && incomingUid === lastDirAuthUserId) {
        return;
      }
      if (incomingUid === lastDirAuthUserId) {
        return;
      }

      lastDirAuthUserId = incomingUid;
      solvedIdSet = new Set();
      dirLastLoadedKeys.stats = null;
      dirLastLoadedKeys.daily = null;
      dirLastLoadedKeys.problems = null;

      await Promise.all([
        syncDirUserStats({ force: true }),
        loadDailyChallenge({ force: true }),
      ]);
      await loadAllProblems({ force: true });
    });
  }

  await Promise.all([
    loadCategories(),
    syncDirUserStats(),
    loadDailyChallenge(),
  ]);

  await loadAllProblems();
}

window.addEventListener("beforeunload", stopDailyCountdown);
window.addEventListener("pagehide", stopDailyCountdown);
window.addEventListener("DOMContentLoaded", initDirectory);
