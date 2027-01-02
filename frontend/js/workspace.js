// --- 1. CURATED MULTI-LANGUAGE FALLBACK PROBLEMS ---
const PROBLEMS = [
  {
    id: 1,
    title: "Two Sum",
    difficulty: "Easy",
    category: "Algorithms",
    tags: ["hashmap", "arrays"],
    description:
      "Given an array of integers nums and an integer target, return indices of the two numbers that add up to target.",
    language: "python",
    starterCode: {
      python: `def two_sum(nums, target):\n    pass`,
      cpp: `#include <vector>\nusing namespace std;\n\nvector<int> twoSum(vector<int>& nums, int target) {\n    // Write C++ solution\n    return {};\n}`,
      javascript: `function twoSum(nums, target) {\n    // Write JS solution\n    return [];\n}`,
    },
  },
  {
    id: 2,
    title: "Valid Parentheses",
    difficulty: "Easy",
    category: "Data Structures",
    tags: ["stack", "strings"],
    description:
      "Given a string s containing '(', ')', '{', '}', '[' and ']', determine if the input string is valid.",
    language: "python",
    starterCode: {
      python: `def is_valid(s: str) -> bool:\n    pass`,
      cpp: `#include <string>\nusing namespace std;\n\nbool isValid(string s) {\n    return false;\n}`,
      javascript: `function isValid(s) {\n    return false;\n}`,
    },
  },
];
window.PROBLEMS = PROBLEMS;

// Game & Filter State
let currentProblemIndex = 0;
let currentLanguage = "python";

// Sequential Problem Navigation State
let problemSequence = [];
let currentSeqIndex = 0;
const API_BASE = API;

function getWorkspaceMode() {
  if (typeof window.getActiveMode === "function") {
    const mode = window.getActiveMode();
    window.activeWorkspaceMode = mode;
    return mode;
  }
  try {
    const rawUrl = new URLSearchParams(window.location.search).get("mode");
    const normUrl = String(rawUrl || "")
      .trim()
      .toLowerCase();
    if (
      normUrl === "interview" ||
      normUrl === "practice" ||
      normUrl === "real_world" ||
      normUrl === "real-world"
    ) {
      const m = normUrl === "real-world" ? "real_world" : normUrl;
      sessionStorage.setItem("lintiq_mode", m);
      window.activeWorkspaceMode = m;
      return m;
    }
    const saved = String(sessionStorage.getItem("lintiq_mode") || "")
      .trim()
      .toLowerCase();
    if (
      saved === "interview" ||
      saved === "practice" ||
      saved === "real_world"
    ) {
      window.activeWorkspaceMode = saved;
      return saved;
    }
  } catch (_) {}
  window.activeWorkspaceMode = "practice";
  return "practice";
}

function buildDirectoryHref() {
  return `problem-directory.html?mode=${encodeURIComponent(getWorkspaceMode())}`;
}

const FILE_NAMES = {
  python: "solution.py",
  java: "Solution.java",
  cpp: "solution.cpp",
  javascript: "solution.js",
  typescript: "solution.ts",
  go: "solution.go",
};

const MONACO_LANG_IDS = {
  python: "python",
  java: "java",
  cpp: "cpp",
  javascript: "javascript",
  typescript: "typescript",
  go: "go",
};

const DISPLAY_LANG_NAMES = {
  python: "Python 3.11",
  java: "Java 21",
  cpp: "C++20",
  javascript: "JavaScript",
  typescript: "TypeScript",
  go: "Go 1.22",
};

let activeLangRequestSeq = 0;

function setLanguageStatusPill(text, tone = "loading") {
  const pill = document.getElementById("lang-status-pill");
  if (!pill) return;
  if (!text) {
    pill.textContent = "";
    pill.classList.add("hidden");
    return;
  }
  pill.textContent = text;
  if (tone === "error") {
    pill.className =
      "inline-flex items-center gap-1 text-[11px] bg-rose-500/10 border border-rose-500/30 text-rose-300 px-2 py-0.5 rounded font-medium whitespace-nowrap shrink-0";
  } else {
    pill.className =
      "inline-flex items-center gap-1 text-[11px] bg-sky-500/10 border border-sky-500/25 text-sky-300 px-2 py-0.5 rounded font-medium whitespace-nowrap shrink-0";
  }
  pill.classList.remove("hidden");
}

/**
 * Safely parses a fetch Response without throwing raw JSON SyntaxError on
 * HTML 502/503 cold-start pages from Render/proxies.
 */
async function parseJsonResponse(res) {
  if (typeof window.parseApiJsonResponse === "function") {
    return window.parseApiJsonResponse(res, res?.url || "");
  }
  const rawText = await res.text();
  let data = null;
  if (rawText) {
    try {
      data = JSON.parse(rawText);
    } catch (_) {
      data = null;
    }
  }
  if (!res.ok) {
    const serverMsg =
      data && typeof data === "object" ? data.detail || data.message : "";
    if (res.status === 502 || res.status === 503 || res.status === 504) {
      throw new Error(
        serverMsg ||
          `Backend sandbox is waking up or temporarily unavailable (HTTP ${res.status}). Please retry in a moment.`,
      );
    }
    throw new Error(serverMsg || `Server error (HTTP ${res.status})`);
  }
  if (!data || typeof data !== "object") {
    throw new Error("Unexpected non-JSON response from server. Please retry.");
  }
  return data;
}

let monacoEditor = null;
let currentProblem = null;
let selectedCategory = "All";
let selectedDifficulty = "All";
let streak = 0;
let score = 0;
let solves = 0;
const MAX_SOLVE_TIMER_SECONDS = 3600;
const TIMER_IDLE_TIMEOUT_MS = 120000;
let timerSeconds = 0;
let timerInterval = null;
let timerRunning = false;
let timerPaused = false;
let timerPauseReason = null;
let timerLastActivityAt = Date.now();
let timerLastTickAt = 0;
let isInjectingCode = false;
let isExecutionBusy = false;
let isSubmitting = false;
let pendingInterviewUnlockProblemId = null;
let testRunCooldownUntil = 0;

function getOptionalAuthHeaders() {
  return currentSession?.access_token
    ? { Authorization: `Bearer ${currentSession.access_token}` }
    : {};
}
let lastDiffCardText = "";
let currentProblemSolved = false;
let lastSolveDurationSeconds = null;
let lastPatchLinesChanged = null;
let canAnalyzeCurrentPatch = false;
let lastPassingPatchCode = "";
const patchReviewCache = new Map();
let dailyChallengeId = null;
let dailyChallengeDateUtc = null;
const cloudSolvedIdsByMode = {
  practice: new Set(),
  interview: new Set(),
  real_world: new Set(),
};

function applySolvedIdsByMode(solvedByMode) {
  if (!solvedByMode || typeof solvedByMode !== "object") return;
  const uid = currentUser?.id;
  for (const modeName of ["practice", "interview", "real_world"]) {
    const ids = Array.isArray(solvedByMode[modeName]) ? solvedByMode[modeName] : [];
    const set = (cloudSolvedIdsByMode[modeName] = new Set());
    const mapKey = `lintiq_solved_map_${modeName}_${uid || "guest"}`;
    let existingMap = {};
    try {
      existingMap = JSON.parse(localStorage.getItem(mapKey) || "{}") || {};
    } catch (_) {
      existingMap = {};
    }
    const nextMap = {};
    ids.forEach((rawId) => {
      const n = Number(rawId);
      if (Number.isFinite(n) && n > 0) {
        set.add(n);
        nextMap[String(n)] = existingMap[String(n)] || { bestPoints: 0, bestGrade: "Refactor" };
      }
    });
    if (uid) {
      try {
        localStorage.setItem(mapKey, JSON.stringify(nextMap));
      } catch (_) {}
    }
  }

  const activeMode = getWorkspaceMode();
  const activeSet = cloudSolvedIdsByMode[activeMode] || new Set();
  if (Array.isArray(problemSequence) && problemSequence.length > 0) {
    problemSequence.forEach((p) => {
      const pid = Number(p.id);
      if (activeSet.has(pid)) p.solved = true;
    });
    renderDrawerRows(getFilteredDrawerList());
    renderProblemSequence();
  }
  if (currentProblem) {
    updateProblemSolvedBadge(currentProblem);
  }
}

function isProblemSolved(problem = currentProblem) {
  if (!problem || problem.id === undefined || problem.id === null) return false;
  const pid = Number(problem.id);
  if (!Number.isFinite(pid)) return false;
  const mode = getWorkspaceMode();
  if (Boolean(problem.solved)) return true;
  if (cloudSolvedIdsByMode[mode]?.has(pid)) return true;
  if (
    Array.isArray(problemSequence) &&
    problemSequence.some((p) => Number(p.id) === pid && Boolean(p.solved))
  ) {
    return true;
  }
  const solvedMap = typeof getSolvedMap === "function" ? getSolvedMap() : {};
  return Boolean(solvedMap[String(problem.id)]);
}

function updateProblemSolvedBadge(problem = currentProblem) {
  const badgeEl = document.getElementById("problem-solved-badge");
  const isSolved = isProblemSolved(problem);
  currentProblemSolved = isSolved;
  if (badgeEl) {
    badgeEl.classList.toggle("hidden", !isSolved);
  }
  return isSolved;
}

function getSavedLastActiveProblemId(mode = null) {
  const activeMode = typeof normalizeAppMode === "function"
    ? normalizeAppMode(mode || getWorkspaceMode())
    : String(mode || getWorkspaceMode() || "practice");
  try {
    const raw =
      localStorage.getItem(`lintiq_last_active_problem_${activeMode}`) ||
      (activeMode === "practice" ? localStorage.getItem("lintiq_last_active_problem") : null);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    const idNum = Number(parsed?.id);
    if (Number.isFinite(idNum) && idNum > 0 && idNum < 100000) {
      return idNum;
    }
  } catch (_) {}
  return null;
}

// --- 2. CLOUD PROFILE SYNC (Auth UI/modals/state provided by shared.js) ---
async function wsFetch(url, options = {}, { requireAuth = false } = {}) {
  if (typeof window.authenticatedFetch === "function") {
    return window.authenticatedFetch(url, options, { requireAuth });
  }
  const headers = { ...(options.headers || {}) };
  if (currentSession?.access_token && !headers["Authorization"]) {
    headers["Authorization"] = `Bearer ${currentSession.access_token}`;
  }
  return fetch(url, { ...options, headers });
}

async function syncUserProfileWithCloud(user) {
  if (
    !user ||
    !user.id ||
    String(user.id).startsWith("mock_") ||
    String(user.id).startsWith("test_")
  ) {
    return;
  }

  try {
    // 1. Prefer authoritative FastAPI profile endpoint (handles server-side IST streak + reconciled XP)
    const token =
      typeof window.getValidAccessToken === "function"
        ? await window.getValidAccessToken()
        : currentSession?.access_token || null;
    if (token) {
      const res = await wsFetch(`${API}/profile/${encodeURIComponent(user.id)}`, {
        cache: "no-store",
      }, { requireAuth: true });
      if (res.ok) {
        const backendProfile = await res.json();
        score = Number(backendProfile.total_xp ?? backendProfile.score ?? 0);
        streak = Number(
          backendProfile.current_streak ?? backendProfile.streak ?? 0,
        );
        solves = Number(
          backendProfile.total_solved ?? backendProfile.solves ?? 0,
        );
        if (backendProfile.solved_ids_by_mode) {
          applySolvedIdsByMode(backendProfile.solved_ids_by_mode);
        }
        if (backendProfile.last_streak_date) {
          localStorage.setItem(
            "lintiq_last_streak_date",
            String(backendProfile.last_streak_date),
          );
        } else if (streak === 0) {
          localStorage.removeItem("lintiq_last_streak_date");
        }
        updateMetrics(false);
        if (typeof window.syncSettingsModalAuth === "function") {
          window.syncSettingsModalAuth();
        }
        return;
      }
    }

    // 2. Fallback to read-only Supabase SELECT (derive IST active streak & deduplicated XP from user_solves)
    const [{ data: cloudProfile, error }, { data: cloudSolves }] =
      await Promise.all([
        supabaseClient
          .from("user_profiles")
          .select("id, username, score, streak, solves, tier")
          .eq("id", user.id)
          .maybeSingle(),
        supabaseClient
          .from("user_solves")
          .select("mode, problem_id, best_points, solved_at")
          .eq("user_id", user.id)
          .order("solved_at", { ascending: false })
          .limit(500),
      ]);

    if (!error && cloudProfile) {
      let dedupXp = 0;
      let dedupCount = 0;
      const fallbackSolvedByMode = { practice: [], interview: [], real_world: [] };
      if (Array.isArray(cloudSolves)) {
        const pairBest = new Map();
        cloudSolves.forEach((r) => {
          if (r.problem_id === null || r.problem_id === undefined) return;
          const normMode = String(r.mode || "practice").toLowerCase();
          if (fallbackSolvedByMode[normMode]) {
            fallbackSolvedByMode[normMode].push(Number(r.problem_id));
          }
          const key = `${normMode}:${r.problem_id}`;
          const pts = Math.max(0, Number(r.best_points || 0));
          if (!pairBest.has(key) || pts > pairBest.get(key)) {
            pairBest.set(key, pts);
          }
        });
        dedupCount = pairBest.size;
        pairBest.forEach((pts) => {
          dedupXp += pts;
        });
        applySolvedIdsByMode(fallbackSolvedByMode);
      }
      score = Math.max(Number(cloudProfile.score || 0), dedupXp);
      solves = Math.max(Number(cloudProfile.solves || 0), dedupCount);
      if (
        Array.isArray(cloudSolves) &&
        typeof computeIstStreakFromSolveDates === "function"
      ) {
        const istInfo = computeIstStreakFromSolveDates(
          cloudSolves.map((r) => r.solved_at),
        );
        streak = istInfo.currentStreak;
        if (istInfo.lastStreakDate) {
          localStorage.setItem(
            "lintiq_last_streak_date",
            istInfo.lastStreakDate,
          );
        }
      } else {
        streak = 0;
      }
      updateMetrics(false);
      if (typeof window.syncSettingsModalAuth === "function") {
        window.syncSettingsModalAuth();
      }
    }
  } catch (err) {
    console.warn("Cloud profile sync fallback active:", err);
  }
}

// --- 3. CATEGORY & DIFFICULTY FILTERING ---
function applyCategoryPillCounts(data) {
  const countMap = {};
  (data?.categories || []).forEach((c) => {
    countMap[c.name] = c.count;
  });

  document.querySelectorAll(".cat-pill").forEach((btn) => {
    const cat = btn.getAttribute("data-cat") || "";
    if (cat === "All") {
      btn.innerHTML = `All Tracks <span class="ml-1 text-[10px] opacity-90">(${Number(data?.total || 0)})</span>`;
    } else if (countMap[cat] !== undefined) {
      btn.innerHTML = `${escapeHtml(cat)} <span class="ml-1 text-[10px] opacity-80">(${Number(countMap[cat])})</span>`;
    }
  });
}

function updateDailyBugBadge() {
  const badge = document.getElementById("daily-bug-badge");
  if (!badge) return;
  const isDaily = Boolean(
    dailyChallengeId !== null &&
    currentProblem &&
    Number(currentProblem.id) === Number(dailyChallengeId),
  );
  badge.classList.toggle("hidden", !isDaily);
}

async function loadDailyChallengeInfo() {
  const mode = getWorkspaceMode();
  try {
    const res = await fetch(
      `${API}/daily-challenge?mode=${encodeURIComponent(mode)}`,
    );
    if (!res.ok) return;
    const rawText = await res.text();
    const data = rawText ? JSON.parse(rawText) : null;
    if (data && data.problem && data.problem.id !== undefined) {
      dailyChallengeId = Number(data.problem.id);
      dailyChallengeDateUtc = data.date_ist || data.date_utc || null;
      const badge = document.getElementById("daily-bug-badge");
      if (badge) {
        const resetsAt = data.resets_at_utc || data.resets_at;
        let tip = "Resets daily at 12:00 AM IST (UTC+05:30)";
        if (resetsAt) {
          const diffSec = Math.max(
            0,
            Math.floor((new Date(resetsAt).getTime() - Date.now()) / 1000),
          );
          if (Number.isFinite(diffSec)) {
            const h = Math.floor(diffSec / 3600);
            const m = Math.floor((diffSec % 3600) / 60);
            tip = `Bug of the Day (2x XP) • Resets in ${h}h ${m}m at 12:00 AM IST`;
          }
        }
        badge.title = tip;
      }
      updateDailyBugBadge();
    }
  } catch (err) {
    console.warn("Could not fetch daily challenge info:", err);
  }
}

async function initCategoryCounts() {
  const mode = getWorkspaceMode();
  try {
    const res = await fetch(
      `${API}/categories?mode=${encodeURIComponent(mode)}`,
    );
    if (!res.ok) return;
    const data = await res.json();
    applyCategoryPillCounts(data);
  } catch (e) {
    console.error("Could not load category counts:", e);
  }
}

function selectCategory(category) {
  selectedCategory = category;
  document.querySelectorAll(".cat-pill").forEach((btn) => {
    if (btn.getAttribute("data-cat") === category) {
      btn.className =
        "cat-pill px-2.5 py-1 rounded-lg text-xs font-medium transition bg-white/[0.08] text-white border border-white/[0.1] whitespace-nowrap shrink-0 cursor-pointer";
    } else {
      btn.className =
        "cat-pill px-2.5 py-1 rounded-lg text-xs font-normal transition bg-transparent border border-transparent text-zinc-400 hover:text-white hover:bg-white/[0.04] whitespace-nowrap shrink-0 cursor-pointer";
    }
  });
  currentSeqIndex = 0;
  fetchProblemSequence(category, selectedDifficulty, true);
}

function selectDifficulty(difficulty) {
  selectedDifficulty = difficulty;
  currentSeqIndex = 0;
  fetchProblemSequence(selectedCategory, difficulty, true);
}

function stripCodeComments(code, language = "python") {
  if (typeof code !== "string" || !code.trim()) return code || "";
  const normLang = String(language || "python")
    .trim()
    .toLowerCase();
  if (normLang !== "python" && normLang !== "python3") return code;

  let working = code.replace(/\r\n/g, "\n");
  if (!working.includes("\n") && working.includes("\\n")) {
    working = working.replace(/\\n/g, "\n");
  }

  const lines = working.split("\n");
  const commentCols = new Map();
  let tripleDelim = null;

  for (let rowIdx = 0; rowIdx < lines.length; rowIdx++) {
    const line = lines[rowIdx];
    let i = 0;
    let singleDelim = null;
    while (i < line.length) {
      const ch = line[i];
      if (tripleDelim !== null) {
        if (ch === "\\") {
          i += 2;
          continue;
        }
        if (line.startsWith(tripleDelim, i)) {
          tripleDelim = null;
          i += 3;
          continue;
        }
        i += 1;
        continue;
      }

      if (singleDelim !== null) {
        if (ch === "\\") {
          i += 2;
          continue;
        }
        if (ch === singleDelim) {
          singleDelim = null;
        }
        i += 1;
        continue;
      }

      if (line.startsWith("'''", i) || line.startsWith('"""', i)) {
        tripleDelim = line.slice(i, i + 3);
        i += 3;
        continue;
      }
      if (ch === "'" || ch === '"') {
        singleDelim = ch;
        i += 1;
        continue;
      }
      if (ch === "#") {
        commentCols.set(rowIdx, i);
        break;
      }
      i += 1;
    }
  }

  if (commentCols.size === 0) return working;

  const cleaned = [];
  let lastDroppedComment = false;
  for (let idx = 0; idx < lines.length; idx++) {
    const line = lines[idx];
    if (commentCols.has(idx)) {
      const prefix = line.slice(0, commentCols.get(idx)).replace(/\s+$/, "");
      if (!prefix) {
        lastDroppedComment = true;
        continue;
      }
      cleaned.push(prefix);
      lastDroppedComment = false;
    } else {
      const trimmedRight = line.replace(/\s+$/, "");
      if (
        !trimmedRight &&
        (cleaned.length === 0 ||
          cleaned[cleaned.length - 1] === "" ||
          lastDroppedComment)
      ) {
        lastDroppedComment = false;
        continue;
      }
      cleaned.push(trimmedRight);
      lastDroppedComment = false;
    }
  }

  while (cleaned.length > 0 && cleaned[cleaned.length - 1] === "") {
    cleaned.pop();
  }

  let out = cleaned.join("\n");
  if ((working.endsWith("\n") || code.endsWith("\n")) && out) {
    out += "\n";
  }
  return out;
}
window.stripCodeComments = stripCodeComments;

function getProblemCode(problem, lang) {
  if (!problem) return "";
  const requestedLang = String(
    lang || problem.language || "python",
  ).toLowerCase();
  const probLang = String(problem.language || "python").toLowerCase();
  if (!problem.starterCode || typeof problem.starterCode !== "object") {
    problem.starterCode = {};
  }
  if (problem.buggy_code && !problem.starterCode[probLang]) {
    problem.starterCode[probLang] = stripCodeComments(
      problem.buggy_code,
      probLang,
    );
  }

  // Strictly read starter buggy_code for the requested language (never leak Python starter into non-Python tabs)
  let rawCode = "";
  if (problem.starterCode[requestedLang]) {
    rawCode = problem.starterCode[requestedLang];
  } else if (problem.buggy_code && requestedLang === probLang) {
    rawCode = problem.buggy_code;
  } else {
    return "";
  }

  return stripCodeComments(rawCode, requestedLang);
}

function getWorkspaceDifficultyMeta(rawDiff) {
  const norm = String(rawDiff || "Medium")
    .trim()
    .toLowerCase();
  if (norm === "very easy") {
    return {
      label: "Very Easy",
      textClass: "text-zinc-400",
      badgeClass:
        "px-2 py-0.5 text-xs font-medium bg-white/[0.04] text-zinc-400 border border-white/[0.08] rounded",
    };
  }
  if (norm === "easy") {
    return {
      label: "Easy",
      textClass: "text-zinc-300",
      badgeClass:
        "px-2 py-0.5 text-xs font-medium bg-white/[0.05] text-zinc-300 border border-white/[0.1] rounded",
    };
  }
  if (norm === "hard") {
    return {
      label: "Hard",
      textClass: "text-white",
      badgeClass:
        "px-2 py-0.5 text-xs font-medium bg-white/[0.08] text-white border border-white/[0.16] rounded",
    };
  }
  return {
    label: "Medium",
    textClass: "text-zinc-200",
    badgeClass:
      "px-2 py-0.5 text-xs font-medium bg-white/[0.06] text-zinc-200 border border-white/[0.12] rounded",
  };
}

function getResolvedSequenceIndex(list = problemSequence) {
  if (!Array.isArray(list) || list.length === 0) {
    return currentProblemIndex;
  }
  if (
    currentProblem &&
    currentProblem.id !== undefined &&
    currentProblem.id !== null
  ) {
    const matchedIdx = list.findIndex(
      (p) => Number(p.id) === Number(currentProblem.id),
    );
    if (matchedIdx !== -1) {
      currentSeqIndex = matchedIdx;
      return matchedIdx;
    }
  }
  return Math.max(0, Math.min(currentSeqIndex, list.length - 1));
}

function renderProblemSequence() {
  const container = document.getElementById("problem-sequence-list");
  const list = problemSequence.length > 0 ? problemSequence : PROBLEMS;
  const activeIdx =
    problemSequence.length > 0
      ? getResolvedSequenceIndex(problemSequence)
      : currentProblemIndex;

  if (container && !container.classList.contains("hidden")) {
    container.innerHTML = list
      .slice(0, 200)
      .map((p, idx) => {
        const active =
          idx === activeIdx
            ? "bg-emerald-500/15 border-emerald-500/40 text-white"
            : "bg-[#0d1117] border-zinc-800/80 text-zinc-300 hover:bg-zinc-800/70";

        const diffMeta = getWorkspaceDifficultyMeta(p.difficulty);
        const diffColor = diffMeta.textClass;

        const safeTitle = escapeHtml(p.title);
        const safeDiff = escapeHtml(diffMeta.label);
        if (problemSequence.length > 0) {
          return `
          <button type="button" onclick="jumpToProblemById(${Number(p.id)})"
            class="w-full flex items-center justify-between px-3 py-1.5 rounded-lg border text-xs transition cursor-pointer ${active}">
            <span class="flex items-center gap-1.5 truncate font-medium">
              <span class="w-4 text-center">${p.solved ? "✓" : "○"}</span>
              ${idx + 1}. ${safeTitle}
            </span>
            <span class="font-mono text-[10px] ${diffColor} ml-2 shrink-0">${safeDiff}</span>
          </button>
        `;
        }
        return `
        <button type="button" onclick="selectProblem(${idx})"
          class="w-full flex items-center justify-between px-3 py-1.5 rounded-lg border text-xs transition cursor-pointer ${active}">
          <span class="truncate font-medium">${Number(p.id)}. ${safeTitle}</span>
          <span class="font-mono text-[10px] ${diffColor} ml-2 shrink-0">${safeDiff}</span>
        </button>
      `;
      })
      .join("");
  }

  const progEl = document.getElementById("seq-progress");
  const prevBtn = document.getElementById("btn-prev-problem");
  const nextBtn = document.getElementById("btn-next-problem");
  const isAiActive = Boolean(
    currentProblem &&
      (currentProblem.is_ai_problem ||
        currentProblem.unranked ||
        Number(currentProblem.id) >= 100000),
  );
  if (isAiActive) {
    if (progEl) {
      progEl.textContent = "AI Sandbox · Unranked";
    }
    if (prevBtn) {
      prevBtn.disabled = true;
      prevBtn.classList.add("hidden");
    }
    if (nextBtn) {
      nextBtn.disabled = true;
      nextBtn.classList.add("hidden");
    }
    return;
  }
  const idx = activeIdx;
  const total = list.length;
  if (progEl) {
    progEl.textContent = total > 0 ? `${idx + 1} / ${total}` : "0 / 0";
  }

  if (prevBtn) {
    prevBtn.classList.remove("hidden");
    prevBtn.disabled = total <= 1 || idx <= 0;
  }
  if (nextBtn) {
    nextBtn.classList.remove("hidden");
    nextBtn.disabled = total <= 1 || idx >= total - 1;
  }
}
window.renderProblemSequence = renderProblemSequence;
window.renderProblemSequenceList = renderProblemSequence;

function selectProblem(index) {
  currentProblemIndex = index;
  const problem = PROBLEMS[index];
  if (!problem) return;
  renderProblem(problem);
  renderProblemSequence();
}
window.selectProblem = selectProblem;
window.selectSequenceProblem = function (id) {
  const idx = PROBLEMS.findIndex((p) => p.id === id);
  if (idx !== -1) selectProblem(idx);
};

async function loadLanguageVariantForCurrentProblem(
  normLang,
  prevLang,
  reqSeq,
) {
  const problem = currentProblem || PROBLEMS[currentProblemIndex];
  if (!problem) return;

  const displayName = DISPLAY_LANG_NAMES[normLang] || normLang;
  if (Number(problem.id) >= 100000) {
    if (typeof showToast === "function") {
      showToast(
        `Live AI challenges run in Python; keeping ${DISPLAY_LANG_NAMES[prevLang] || prevLang}.`,
        "warn",
      );
    }
    currentLanguage = prevLang;
    const langSelect = document.getElementById("language-select");
    if (langSelect && FILE_NAMES[prevLang]) langSelect.value = prevLang;
    setLanguageStatusPill("");
    loadStarterCodeForLanguage(prevLang);
    return;
  }

  setLanguageStatusPill(`Translating to ${displayName}...`, "loading");

  const ed = window.editor || window.monacoEditor || monacoEditor;
  const draftKey = getDraftStorageKey(problem.id, normLang);
  const hasDraft = Boolean(draftKey && localStorage.getItem(draftKey));
  if (ed && !hasDraft) {
    isInjectingCode = true;
    ed.setValue(
      `// Translating challenge into ${displayName}...\n// Preserving exact bug & I/O contract...`,
    );
    isInjectingCode = false;
  }

  try {
    const mode = getWorkspaceMode();
    const res = await fetch(
      `${API}/problems/${encodeURIComponent(problem.id)}?mode=${encodeURIComponent(mode)}&lang=${encodeURIComponent(normLang)}`,
    );
    const data = await parseJsonResponse(res);

    if (
      reqSeq !== activeLangRequestSeq ||
      !currentProblem ||
      Number(currentProblem.id) !== Number(problem.id)
    ) {
      return;
    }

    const translated = stripCodeComments(
      String(data.buggy_code || ""),
      normLang,
    );
    if (!translated.trim()) {
      throw new Error(`Received empty starter code for ${displayName}.`);
    }

    if (!problem.starterCode || typeof problem.starterCode !== "object") {
      problem.starterCode = {};
    }
    problem.starterCode[normLang] = translated;

    setLanguageStatusPill("");
    loadStarterCodeForLanguage(normLang);
  } catch (err) {
    if (
      reqSeq !== activeLangRequestSeq ||
      !currentProblem ||
      Number(currentProblem.id) !== Number(problem.id)
    ) {
      return;
    }
    console.warn(`Language switch to ${normLang} failed:`, err);
    setLanguageStatusPill("");
    const fallbackLang =
      prevLang && prevLang !== normLang ? prevLang : "python";
    currentLanguage = fallbackLang;
    const langSelect = document.getElementById("language-select");
    if (langSelect && FILE_NAMES[fallbackLang]) {
      langSelect.value = fallbackLang;
    }
    loadStarterCodeForLanguage(fallbackLang);
    if (typeof showToast === "function") {
      showToast(`Could not load ${displayName}: ${err.message}`, "warn");
    }
    const consoleEl = document.getElementById("console-output");
    if (consoleEl) {
      consoleEl.textContent = `Could not translate challenge to ${displayName}: ${err.message}`;
    }
  }
}

function switchLanguage(lang) {
  const normLang = String(lang || "python")
    .trim()
    .toLowerCase();
  const prevLang = currentLanguage || "python";
  const problem = currentProblem || PROBLEMS[currentProblemIndex];
  if (problem?.locked) {
    if (typeof showToast === "function") {
      showToast("Start your timed interview before switching languages.", "warn");
    }
    return;
  }
  if (normLang !== prevLang) {
    flushEditorDraftNow(problem, prevLang);
  }
  const reqSeq = ++activeLangRequestSeq;

  currentLanguage = normLang;
  const langSelect = document.getElementById("language-select");
  if (langSelect && langSelect.value !== normLang) {
    langSelect.value = normLang;
  }
  window.syncLanguageDropdownUI?.(normLang);

  const filenameEl = document.getElementById("editor-filename");
  if (filenameEl) {
    filenameEl.textContent = FILE_NAMES[normLang] || "solution.py";
  }

  const cachedCode = problem ? getProblemCode(problem, normLang) : "";
  if (cachedCode && cachedCode.trim()) {
    setLanguageStatusPill("");
    loadStarterCodeForLanguage(normLang);
    return;
  }

  const ed = window.editor || window.monacoEditor || monacoEditor;
  if (ed && window.monaco) {
    const model = ed.getModel();
    if (model) {
      try {
        const targetMonacoLang = MONACO_LANG_IDS[normLang] || normLang;
        monaco.editor.setModelLanguage(model, targetMonacoLang);
      } catch (_) {}
    }
  }

  if (problem && normLang !== "python") {
    loadLanguageVariantForCurrentProblem(normLang, prevLang, reqSeq);
  } else {
    loadStarterCodeForLanguage(normLang);
  }
}
window.switchLanguage = switchLanguage;

function computeStarterSignature(code) {
  const str = String(code || "");
  let h = 2166136261;
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (h >>> 0).toString(36);
}

function getDraftStorageKey(problemId, lang) {
  if (problemId === null || problemId === undefined || problemId === "") {
    return null;
  }
  const safeId = String(problemId).trim();
  if (!safeId || safeId === "default") return null;
  const safeLang = (lang || "python").toLowerCase();
  const mode = getWorkspaceMode();
  return `lintiq_draft_${mode}_${safeId}_${safeLang}`;
}

let draftSaveTimer = null;
const PENDING_RESTORE_DRAFT_KEY = "lintiq_pending_restore_draft";

function savePendingRestoreDraft(problem, lang, code) {
  if (!problem || problem.locked || typeof code !== "string") return;
  try {
    localStorage.setItem(
      PENDING_RESTORE_DRAFT_KEY,
      JSON.stringify({
        problemId: Number(problem.id),
        mode: getWorkspaceMode(),
        language: String(lang || problem.language || "python").toLowerCase(),
        starterSig: computeStarterSignature(
          getProblemCode(problem, String(lang || problem.language || "python").toLowerCase()),
        ),
        code,
        savedAt: Date.now(),
      }),
    );
  } catch (_) {}
}

function readPendingRestoreDraft(problem, lang, cleanStarter) {
  if (!problem) return null;
  try {
    const raw = localStorage.getItem(PENDING_RESTORE_DRAFT_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (
      !parsed ||
      Number(parsed.problemId) !== Number(problem.id) ||
      String(parsed.mode || "practice") !== getWorkspaceMode() ||
      String(parsed.language || "").toLowerCase() !== String(lang || "python").toLowerCase() ||
      typeof parsed.code !== "string" ||
      (parsed.starterSig && parsed.starterSig !== computeStarterSignature(cleanStarter))
    ) {
      return null;
    }
    return parsed.code;
  } catch (_) {
    return null;
  }
}

function clearPendingRestoreDraft() {
  try {
    localStorage.removeItem(PENDING_RESTORE_DRAFT_KEY);
  } catch (_) {}
}

function writeDraftSnapshot(problem, lang, code) {
  if (!problem || problem.locked || isInjectingCode) return;
  const key = getDraftStorageKey(problem.id, lang);
  if (!key) return;
  const starterSig = computeStarterSignature(getProblemCode(problem, lang));
  try {
    localStorage.setItem(
      key,
      JSON.stringify({
        v: 2,
        problemId: Number(problem.id),
        starterSig,
        code,
      }),
    );
  } catch (_) {}
}

function flushEditorDraftNow(
  problemOverride = null,
  langOverride = null,
  codeOverride = null,
) {
  clearTimeout(draftSaveTimer);
  draftSaveTimer = null;
  const problem = problemOverride || currentProblem;
  const ed = window.editor || window.monacoEditor || monacoEditor;
  if (!problem || problem.locked || isInjectingCode || (!ed && codeOverride === null)) {
    return;
  }
  const lang = langOverride || currentLanguage || problem.language || "python";
  const code = codeOverride !== null ? codeOverride : ed.getValue();
  writeDraftSnapshot(problem, lang, code);
}

function saveEditorDraftDebounced() {
  if (!currentProblem || currentProblem.locked || !monacoEditor || isInjectingCode) return;
  const targetProblem = currentProblem;
  const targetLang = currentLanguage || targetProblem.language || "python";
  const code = monacoEditor.getValue();
  clearTimeout(draftSaveTimer);
  draftSaveTimer = setTimeout(() => {
    draftSaveTimer = null;
    writeDraftSnapshot(targetProblem, targetLang, code);
  }, 500);
}

function clearEditorDraft(problemId, lang) {
  clearTimeout(draftSaveTimer);
  const key = getDraftStorageKey(problemId, lang);
  try {
    if (key) localStorage.removeItem(key);
    localStorage.removeItem(
      `lintiq_draft_default_${(lang || "python").toLowerCase()}`,
    );
  } catch (_) {}
}

function readValidScopedDraft(problem, lang, cleanStarter) {
  const key = getDraftStorageKey(problem?.id, lang);
  if (!key) return null;
  try {
    localStorage.removeItem(
      `lintiq_draft_default_${(lang || "python").toLowerCase()}`,
    );
    const raw = localStorage.getItem(key);
    if (!raw) return null;

    let draftCode = null;
    if (raw.trimStart().startsWith("{")) {
      const parsed = JSON.parse(raw);
      if (
        !parsed ||
        parsed.v !== 2 ||
        Number(parsed.problemId) !== Number(problem.id) ||
        parsed.starterSig !== computeStarterSignature(cleanStarter) ||
        typeof parsed.code !== "string"
      ) {
        localStorage.removeItem(key);
        return null;
      }
      draftCode = parsed.code;
    } else {
      // Legacy unversioned string draft: discard if stale spoiler/fix comments or unrelated structure
      if (/#\s*(Bug|Fix|Fixed|Hint)\s*:/i.test(raw)) {
        localStorage.removeItem(key);
        return null;
      }
      const starterLines = String(cleanStarter || "")
        .split("\n")
        .map((s) => s.trim())
        .filter(Boolean);
      const firstDef = starterLines.find((l) => l.startsWith("def "));
      if (firstDef && !raw.includes(firstDef.split("(")[0])) {
        localStorage.removeItem(key);
        return null;
      }
      draftCode = stripCodeComments(raw, lang);
    }

    if (
      !draftCode ||
      !draftCode.trim() ||
      /#\s*(Bug|Fix|Fixed|Hint)\s*:/i.test(draftCode)
    ) {
      localStorage.removeItem(key);
      return null;
    }
    return draftCode;
  } catch (_) {
    try {
      localStorage.removeItem(key);
    } catch (_) {}
    return null;
  }
}

function loadStarterCodeForLanguage(lang) {
  const normLang = String(lang || "python").toLowerCase();
  const problem = currentProblem || PROBLEMS[currentProblemIndex];

  const filenameEl = document.getElementById("editor-filename");
  if (filenameEl) {
    filenameEl.textContent = FILE_NAMES[normLang] || "solution.py";
  }

  if (!problem || problem.locked) return;

  const fallbackLang = String(problem.language || "python").toLowerCase();
  const resolved = getProblemCode(problem, normLang);
  const starter =
    (resolved && resolved.trim() ? resolved : "") ||
    "// Starter code coming soon";
  const savedDraft =
    readPendingRestoreDraft(problem, normLang, starter) ??
    readValidScopedDraft(problem, normLang, starter);
  const code =
    savedDraft !== null && savedDraft !== ""
      ? stripCodeComments(savedDraft, normLang)
      : starter;

  const ed = window.editor || window.monacoEditor || monacoEditor;
  if (ed && window.monaco) {
    const model = ed.getModel();
    isInjectingCode = true;
    if (model) {
      try {
        const targetMonacoLang = MONACO_LANG_IDS[normLang] || normLang;
        const langs =
          typeof monaco.languages?.getLanguages === "function"
            ? monaco.languages.getLanguages()
            : [];
        const isSupported =
          langs.length === 0 || langs.some((l) => l.id === targetMonacoLang);
        monaco.editor.setModelLanguage(
          model,
          isSupported ? targetMonacoLang : "plaintext",
        );
      } catch (_) {}
    }
    ed.setValue(String(code ?? "// Starter code coming soon"));
    isInjectingCode = false;
  }
  if (typeof updatePatchBudgetBadge === "function") {
    updatePatchBudgetBadge();
  }
}
window.loadStarterCodeForLanguage = loadStarterCodeForLanguage;

function resetStarterCode() {
  if (!currentProblem) return;
  clearEditorDraft(currentProblem.id, currentLanguage);
  loadStarterCodeForLanguage(currentLanguage);
  hideCopyDiffButton();
  document.getElementById("console-action-bar")?.classList.add("hidden");
  resetTimer();
  if (typeof showToast === "function") {
    showToast("Draft cleared. Starter code restored.", "info");
  }
}

// --- SEQUENTIAL PROBLEM NAVIGATION (API-Backed) ---
async function fetchProblemSequence(
  category,
  difficulty,
  autoLoadFirst = true,
) {
  category = category || selectedCategory || "All";
  difficulty = difficulty || selectedDifficulty || "All";
  const mode = getWorkspaceMode();
  const url = `${API_BASE}/problems?mode=${encodeURIComponent(mode)}&category=${encodeURIComponent(category)}&difficulty=${encodeURIComponent(difficulty)}&limit=5000`;

  try {
    const res = await wsFetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();

    const localSolvedMap = getSolvedMap();
    const cloudModeSet = cloudSolvedIdsByMode[mode] || new Set();
    problemSequence = (data.problems || []).map((p) => {
      const pid = Number(p.id);
      const isSolved =
        Boolean(p.solved) ||
        cloudModeSet.has(pid) ||
        Boolean(localSolvedMap[String(p.id)]);
      if (isSolved && Number.isFinite(pid)) {
        cloudModeSet.add(pid);
      }
      return {
        ...p,
        solved: isSolved,
      };
    });

    const drawerCount = document.getElementById("drawer-count");
    if (drawerCount)
      drawerCount.textContent = `${data.total} Challenges (Sequential)`;

    renderDrawerRows(getFilteredDrawerList());
    renderProblemSequence();
    if (currentProblem) {
      updateProblemSolvedBadge(currentProblem);
    }

    if (autoLoadFirst && problemSequence.length > 0) {
      const firstUnsolvedIdx = problemSequence.findIndex((p) => !p.solved);
      const startIdx = firstUnsolvedIdx !== -1 ? firstUnsolvedIdx : 0;
      loadSequentialProblem(startIdx);
    } else if (autoLoadFirst && problemSequence.length === 0) {
      document.getElementById("problem-title").textContent =
        "No challenges match this filter";
      document.getElementById("problem-desc").textContent =
        `No ${difficulty !== "All" ? difficulty : ""} challenges found in "${category}". Switch difficulty to "All Levels" or select another category.`;
      document.getElementById("problem-tags").innerHTML = "";
    }
  } catch (err) {
    console.warn(
      "Could not fetch problem sequence, using local fallback:",
      err,
    );
  }
}
window.fetchProblemSequence = fetchProblemSequence;

let drawerSearchQuery = "";
let drawerHideSolved = (() => {
  try {
    return localStorage.getItem("lintiq_hide_solved") === "1";
  } catch (_) {
    return false;
  }
})();

function syncHideSolvedButtonUI() {
  const btn = document.getElementById("drawer-hide-solved-btn");
  if (!btn) return;
  btn.setAttribute("aria-pressed", drawerHideSolved ? "true" : "false");
  if (drawerHideSolved) {
    btn.className =
      "px-2.5 py-2 rounded-xl bg-emerald-500/15 hover:bg-emerald-500/25 border border-emerald-400/40 text-xs font-semibold text-emerald-300 transition cursor-pointer whitespace-nowrap shrink-0";
    btn.textContent = "Solved Hidden";
  } else {
    btn.className =
      "px-2.5 py-2 rounded-xl bg-white/[0.05] hover:bg-white/[0.08] border border-white/[0.1] text-xs font-medium text-zinc-300 hover:text-white transition cursor-pointer whitespace-nowrap shrink-0";
    btn.textContent = "Hide Solved";
  }
}

function toggleHideSolvedDrawer() {
  drawerHideSolved = !drawerHideSolved;
  try {
    localStorage.setItem("lintiq_hide_solved", drawerHideSolved ? "1" : "0");
  } catch (_) {}
  syncHideSolvedButtonUI();
  renderDrawerRows(getFilteredDrawerList());
}
window.toggleHideSolvedDrawer = toggleHideSolvedDrawer;

function getFilteredDrawerList() {
  const list = drawerHideSolved
    ? problemSequence.filter((p) => !p.solved)
    : problemSequence;
  const q = drawerSearchQuery.trim().toLowerCase().replace(/^#/, "");
  if (!q) return list;
  return list.filter(
    (p, idx) =>
      String(p.title || "")
        .toLowerCase()
        .includes(q) ||
      String(idx + 1) === q ||
      String(p.id) === q,
  );
}

let drawerLastSourceList = [];
let drawerVisibleLimit = 250;

function renderDrawerRowHtml(p, activeId) {
  const isActive =
    activeId !== undefined && Number(activeId) === Number(p.id);
  const diffMeta = getWorkspaceDifficultyMeta(p.difficulty);
  const diffClass = diffMeta.textClass;
  const statusDot = p.solved
    ? `<span class="w-2 h-2 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.75)] shrink-0" title="Solved"></span>`
    : isActive
      ? `<span class="w-2 h-2 rounded-full bg-emerald-400/80 ring-2 ring-emerald-400/30 shrink-0" title="Current"></span>`
      : `<span class="w-2 h-2 rounded-full border border-zinc-500/70 group-hover:border-zinc-300 transition shrink-0" title="Unsolved"></span>`;
  const diffLower = String(diffMeta.label || "").toLowerCase();
  const diffPillBg =
    diffLower === "hard"
      ? "bg-white/[0.08] border-white/[0.16]"
      : diffLower === "medium"
        ? "bg-white/[0.06] border-white/[0.12]"
        : diffLower === "very easy"
          ? "bg-white/[0.04] border-white/[0.08]"
          : "bg-white/[0.05] border-white/[0.1]";
  const pid = Number(p.id);
  const safeTitle =
    typeof escapeHtml === "function" ? escapeHtml(p.title) : p.title;
  const safeDiff =
    typeof escapeHtml === "function"
      ? escapeHtml(diffMeta.label)
      : diffMeta.label;

  return `
      <button
        type="button"
        onclick="jumpToProblemById(${pid})"
        class="group w-full px-3.5 py-2.5 rounded-xl flex items-center justify-between gap-3 text-left transition-all duration-150 cursor-pointer border ${
          isActive
            ? "bg-emerald-500/15 border-emerald-400/35 shadow-[0_0_20px_-6px_rgba(16,185,129,0.45)]"
            : "bg-transparent border-transparent hover:bg-white/[0.06] hover:border-white/[0.08]"
        }"
      >
        <div class="flex items-center gap-2.5 min-w-0">
          ${statusDot}
          <span class="text-xs font-mono text-zinc-500 group-hover:text-zinc-400 shrink-0">${pid}.</span>
          <span class="text-xs font-medium text-zinc-200 group-hover:text-white truncate">${safeTitle}</span>
        </div>
        <span class="px-2 py-0.5 rounded-md border text-[10px] font-mono font-semibold tracking-wide shrink-0 ${diffPillBg} ${diffClass}">${safeDiff}</span>
      </button>
    `;
}

function showAllDrawerRows() {
  if (!drawerLastSourceList.length) return;
  drawerVisibleLimit = drawerLastSourceList.length;
  renderDrawerRows(drawerLastSourceList, true);
}
window.showAllDrawerRows = showAllDrawerRows;

function renderDrawerRows(list, preserveLimit = false) {
  syncHideSolvedButtonUI();
  const container = document.getElementById("problem-sequence-rows");
  if (!container) return;

  const sourceList = Array.isArray(list) ? list : getFilteredDrawerList();
  drawerLastSourceList = sourceList;
  if (!preserveLimit) {
    drawerVisibleLimit = 250;
  }

  const visible = sourceList.slice(0, drawerVisibleLimit);
  const moreCount = Math.max(0, sourceList.length - visible.length);
  const activeId = currentProblem?.id ?? problemSequence[currentSeqIndex]?.id;

  if (visible.length === 0) {
    container.innerHTML = `<div class="px-5 py-10 text-center text-xs font-mono text-gray-500">No matching challenges found.</div>`;
    return;
  }

  container.innerHTML =
    visible.map((p) => renderDrawerRowHtml(p, activeId)).join("") +
    (moreCount > 0
      ? `<div class="px-4 py-3 text-center text-[11px] font-mono text-zinc-500 flex items-center justify-center gap-2 flex-wrap">
           <span>Showing ${visible.length} of ${sourceList.length}.</span>
           <button type="button" onclick="showAllDrawerRows()" class="text-emerald-400 hover:underline cursor-pointer">Load all ${moreCount} remaining</button>
         </div>`
      : "");

  if (!container.dataset.infiniteBound) {
    container.dataset.infiniteBound = "1";
    container.addEventListener("scroll", () => {
      if (drawerVisibleLimit >= drawerLastSourceList.length) return;
      if (container.scrollTop + container.clientHeight >= container.scrollHeight - 160) {
        drawerVisibleLimit = Math.min(
          drawerLastSourceList.length,
          drawerVisibleLimit + 250,
        );
        renderDrawerRows(drawerLastSourceList, true);
      }
    });
  }
}
window.renderDrawerRows = renderDrawerRows;

function filterDrawerList(query) {
  drawerSearchQuery = String(query || "");
  renderDrawerRows(getFilteredDrawerList());
}
window.filterDrawerList = filterDrawerList;

async function loadProblemByIdDirect(problemId) {
  const mode = getWorkspaceMode();
  const coldBanner = window.scheduleColdStartBanner?.("Waking up debugging sandbox...", 3000);
  try {
    resetTimer();
    hideCopyDiffButton();
    document.getElementById("problem-title").textContent =
      "Loading challenge...";

    const res = await fetch(
      `${API_BASE}/problems/${encodeURIComponent(problemId)}?mode=${encodeURIComponent(mode)}`,
      { headers: getOptionalAuthHeaders() },
    );
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const problem = await res.json();

    const seqIdx = problemSequence.findIndex(
      (p) => Number(p.id) === Number(problem.id),
    );
    if (seqIdx !== -1) currentSeqIndex = seqIdx;

    renderProblem(problem);
    renderDrawerRows(problemSequence);
    renderProblemSequence();
  } catch (err) {
    console.error("Failed to load problem by ID:", err);
    if (problemSequence.length > 0) {
      loadSequentialProblem(0);
    } else {
      loadNewProblem();
    }
  } finally {
    coldBanner?.cancel();
  }
}
window.loadProblemByIdDirect = loadProblemByIdDirect;

async function loadSequentialProblem(seqIndex) {
  if (seqIndex < 0 || seqIndex >= problemSequence.length) return;
  currentSeqIndex = seqIndex;
  const target = problemSequence[seqIndex];
  const mode = getWorkspaceMode();
  const coldBanner = window.scheduleColdStartBanner?.("Waking up debugging sandbox...", 3000);

  try {
    resetTimer();
    hideCopyDiffButton();
    document.getElementById("problem-title").textContent =
      "Loading challenge...";

    const res = await fetch(
      `${API_BASE}/problems/${encodeURIComponent(target.id)}?mode=${encodeURIComponent(mode)}`,
      { headers: getOptionalAuthHeaders() },
    );
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const problem = await res.json();

    renderProblem(problem);
    renderDrawerRows(problemSequence);
    renderProblemSequence();
  } catch (err) {
    console.error("Failed to load sequential problem:", err);
    document.getElementById("problem-title").textContent =
      "Failed to load challenge";
    document.getElementById("problem-desc").textContent =
      "Make sure your FastAPI backend is running.";
  } finally {
    coldBanner?.cancel();
  }
}
window.loadSequentialProblem = loadSequentialProblem;

function jumpToProblemById(id) {
  const idx = problemSequence.findIndex((p) => Number(p.id) === Number(id));
  if (idx !== -1) {
    loadSequentialProblem(idx);
    closeProblemListDrawer();
  } else {
    loadProblemByIdDirect(id);
    closeProblemListDrawer();
  }
}
window.jumpToProblemById = jumpToProblemById;

function loadNextProblem() {
  if (
    currentProblem &&
    (currentProblem.is_ai_problem ||
      currentProblem.unranked ||
      Number(currentProblem.id) >= 100000)
  ) {
    return;
  }
  if (problemSequence.length > 0) {
    const idx = getResolvedSequenceIndex(problemSequence);
    if (idx + 1 < problemSequence.length) {
      loadSequentialProblem(idx + 1);
    }
    return;
  }
  if (PROBLEMS.length === 0) return;
  currentProblemIndex = (currentProblemIndex + 1) % PROBLEMS.length;
  selectProblem(currentProblemIndex);
}
window.loadNextProblem = loadNextProblem;

function loadPrevProblem() {
  if (
    currentProblem &&
    (currentProblem.is_ai_problem ||
      currentProblem.unranked ||
      Number(currentProblem.id) >= 100000)
  ) {
    return;
  }
  if (problemSequence.length > 0) {
    const idx = getResolvedSequenceIndex(problemSequence);
    if (idx - 1 >= 0) {
      loadSequentialProblem(idx - 1);
    }
    return;
  }
  if (PROBLEMS.length === 0) return;
  currentProblemIndex =
    (currentProblemIndex - 1 + PROBLEMS.length) % PROBLEMS.length;
  selectProblem(currentProblemIndex);
}
window.loadPrevProblem = loadPrevProblem;

function openProblemListDrawer() {
  const drawer = document.getElementById("problem-list-drawer");
  if (!drawer) return;
  drawer.classList.remove("hidden");
  renderDrawerRows(getFilteredDrawerList());
  const searchEl = document.getElementById("drawer-search-input");
  if (searchEl) setTimeout(() => searchEl.focus(), 30);
}
window.openProblemListDrawer = openProblemListDrawer;

function closeProblemListDrawer() {
  document.getElementById("problem-list-drawer")?.classList.add("hidden");
}
window.closeProblemListDrawer = closeProblemListDrawer;

const WORKSPACE_SHORTCUTS = [
  {
    action: "Run Tests",
    desc: "Execute safe Test Run against sample / stdin",
    keys: ["Ctrl / Cmd", "'"],
  },
  {
    action: "Submit Patch",
    desc: "Grade solution against all hidden assertions",
    keys: ["Ctrl / Cmd", "Enter"],
  },
  {
    action: "Shortcuts Help",
    desc: "Open or close this shortcuts reference",
    keys: ["?"],
  },
  {
    action: "Close Modal",
    desc: "Dismiss open modal or problem drawer",
    keys: ["Esc"],
  },
];

function renderShortcutsModalRows() {
  const container = document.getElementById("shortcuts-list-rows");
  if (!container) return;
  container.innerHTML = WORKSPACE_SHORTCUTS.map((item) => {
    const keysHtml = item.keys
      .map(
        (k) =>
          `<kbd class="px-2 py-0.5 rounded bg-surface-container border border-surface-border text-[11px] font-mono text-emerald-300 whitespace-nowrap">${escapeHtml(k)}</kbd>`,
      )
      .join(`<span class="text-gray-500 text-[10px] mx-0.5">+</span>`);
    return `
      <div class="flex items-center justify-between gap-3 p-2.5 rounded-lg bg-surface-dim border border-surface-border/70">
        <div class="min-w-0">
          <div class="font-semibold text-gray-100">${escapeHtml(item.action)}</div>
          <div class="text-[11px] text-gray-400">${escapeHtml(item.desc)}</div>
        </div>
        <div class="flex items-center shrink-0">${keysHtml}</div>
      </div>
    `;
  }).join("");
}

function openShortcutsModal() {
  const modal = document.getElementById("shortcuts-modal");
  if (!modal) return;
  renderShortcutsModalRows();
  modal.classList.remove("hidden");
}
window.openShortcutsModal = openShortcutsModal;

function closeShortcutsModal() {
  document.getElementById("shortcuts-modal")?.classList.add("hidden");
}
window.closeShortcutsModal = closeShortcutsModal;

function toggleShortcutsModal() {
  const modal = document.getElementById("shortcuts-modal");
  if (!modal) return;
  if (modal.classList.contains("hidden")) {
    openShortcutsModal();
  } else {
    closeShortcutsModal();
  }
}
window.toggleShortcutsModal = toggleShortcutsModal;

function isEditableShortcutTarget(target) {
  const candidates = [target, document.activeElement].filter(Boolean);
  for (const el of candidates) {
    const tag = (el.tagName || "").toUpperCase();
    if (
      tag === "INPUT" ||
      tag === "TEXTAREA" ||
      tag === "SELECT" ||
      el.isContentEditable
    ) {
      return true;
    }
    if (
      typeof el.closest === "function" &&
      el.closest(
        "#editor-container, .monaco-editor, .CodeMirror, [contenteditable='true']",
      )
    ) {
      return true;
    }
  }
  return false;
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closeShortcutsModal();
    closePatchReviewModal();
    closeProblemListDrawer();
    if (typeof closeAuthModal === "function") closeAuthModal();
    return;
  }

  if (e.defaultPrevented || e.repeat) return;

  const hasPrimaryMod = (e.ctrlKey || e.metaKey) && !e.altKey;

  if (hasPrimaryMod && e.key === "'") {
    const testBtn = document.getElementById("btn-test-run");
    if (isExecutionBusy || (testBtn && testBtn.disabled)) return;
    e.preventDefault();
    if (typeof switchTrayTab === "function") switchTrayTab("output");
    runTestCode();
    return;
  }

  if (hasPrimaryMod && e.key === "Enter") {
    const submitBtn = document.getElementById("btn-submit");
    if (isExecutionBusy || (submitBtn && submitBtn.disabled)) return;
    e.preventDefault();
    if (typeof switchTrayTab === "function") switchTrayTab("output");
    submitPatch();
    return;
  }

  if (e.key === "?" && !e.ctrlKey && !e.metaKey && !e.altKey) {
    if (isEditableShortcutTarget(e.target)) return;
    e.preventDefault();
    toggleShortcutsModal();
  }
});

// --- 4. PERMANENT CLOUD LEADERBOARD MODAL LOGIC ---
function openLeaderboardModal() {
  document.getElementById("leaderboard-modal")?.classList.remove("hidden");
  fetchLeaderboard();
}

function closeLeaderboardModal() {
  document.getElementById("leaderboard-modal")?.classList.add("hidden");
}

async function fetchLeaderboard() {
  const tbody = document.getElementById("leaderboard-rows");
  const syncStatus = document.getElementById("leaderboard-sync-status");
  if (!tbody) return;

  try {
    let leaders = [];
    const res = await fetch(`${API}/api/leaderboard?limit=10&offset=0`);
    if (res.ok) {
      const data = await res.json();
      leaders = Array.isArray(data?.leaderboard)
        ? data.leaderboard
        : Array.isArray(data)
          ? data
          : [];
    }

    if (syncStatus) {
      syncStatus.textContent = res.ok
        ? "Live rankings from LeeIQ server"
        : "Leaderboard service unavailable";
    }

    if (!leaders || leaders.length === 0) {
      tbody.innerHTML = `<tr><td colspan="5" class="py-6 text-center text-zinc-400">No ranked engineers yet. Sign in and solve a challenge to claim #1!</td></tr>`;
      return;
    }

    const currentUserId = currentUser?.id;

    tbody.innerHTML = leaders
      .map((player, index) => {
        const isCurrentUser = currentUserId && player.id === currentUserId;
        let rankBadge = `${index + 1}`;
        if (index === 0) rankBadge = "🥇";
        else if (index === 1) rankBadge = "🥈";
        else if (index === 2) rankBadge = "🥉";

        const rowHighlight = isCurrentUser
          ? "bg-emerald-950/40 border-l-2 border-emerald-500 text-white font-bold"
          : "hover:bg-zinc-800/40 text-zinc-300";

        const safeUsername = escapeHtml(player.username || "Engineer");
        return `
        <tr class="${rowHighlight} transition">
          <td class="py-2.5 px-3 text-zinc-400 font-bold">${rankBadge}</td>
          <td class="py-2.5 px-3 flex items-center gap-1.5">
            <span class="truncate max-w-[140px]" title="${safeUsername}">${safeUsername}</span>
            ${isCurrentUser ? '<span class="text-[9px] px-1 bg-emerald-500/20 text-emerald-400 rounded uppercase">You</span>' : ""}
            ${player.tier === "pro" ? '<span class="text-[9px] px-1 bg-amber-500/20 text-amber-300 rounded uppercase font-semibold">Pro</span>' : ""}
          </td>
          <td class="py-2.5 px-3 text-right text-emerald-400 font-bold">${Number(player.score || 0).toLocaleString()}</td>
          <td class="py-2.5 px-3 text-center text-amber-400">${player.streak > 0 ? `Streak ${player.streak}` : "0"}</td>
          <td class="py-2.5 px-3 text-right text-zinc-400">${player.solves || 0}</td>
        </tr>
      `;
      })
      .join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="5" class="py-6 text-center text-rose-400">Failed to load leaderboard.</td></tr>`;
    console.error(err);
  }
}

// --- 5. ARCADE METRICS, CUSTOM STDIN, SEEN AI POOL & SHARE FIX HELPERS ---
function updateMetrics(persist = true) {
  const streakEl = document.getElementById("streak-count");
  const scoreEl = document.getElementById("score-count");
  if (streakEl) streakEl.textContent = streak;
  if (scoreEl) scoreEl.textContent = score;
  if (!persist || !currentUser?.id) return;
  try {
    localStorage.setItem("lintiq_streak", streak);
    localStorage.setItem("lintiq_score", score);
    localStorage.setItem("lintiq_solves", solves);
    localStorage.setItem("lintiq_active_user_id", String(currentUser.id));
    localStorage.setItem("lintiq_stats_updated_at", String(Date.now()));
  } catch (_) {}
}

function saveLastActiveProblem(problem) {
  if (!problem || !problem.id) return;
  const mode = getWorkspaceMode();
  try {
    localStorage.setItem(
      `lintiq_last_active_problem_${mode}`,
      JSON.stringify({
        id: problem.id,
        title: problem.title,
        difficulty: problem.difficulty || "Medium",
        category: problem.category || "General",
        description: String(problem.description || "").slice(0, 160),
        updatedAt: Date.now(),
      }),
    );
  } catch (_) {}
}

function syncProblemUrl(problemId) {
  if (window.__lintiqRedirectingToMode) return;
  if (
    !problemId ||
    !window.history ||
    typeof window.history.replaceState !== "function"
  )
    return;
  const url = new URL(window.location.href);
  url.searchParams.set("mode", getWorkspaceMode());
  url.searchParams.set("id", String(problemId));
  url.searchParams.delete("ai");
  window.history.replaceState(null, "", url.pathname + url.search);
}

function getSeenAiIdsKey() {
  return currentUser?.id ? `lintiq_seen_ai_ids_${currentUser.id}` : null;
}

function getLocalSeenAiIds() {
  const key = getSeenAiIdsKey();
  if (!key) return [];
  try {
    const arr = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(arr) ? arr.filter(Number.isFinite) : [];
  } catch (_) {
    return [];
  }
}

function recordLocalSeenAiId(problemId) {
  const key = getSeenAiIdsKey();
  const numId = Number(problemId);
  if (!key || !Number.isFinite(numId) || numId < 100000) return;
  try {
    const existing = getLocalSeenAiIds().filter((id) => id !== numId);
    existing.push(numId);
    const trimmed = existing.slice(-150);
    localStorage.setItem(key, JSON.stringify(trimmed));
  } catch (_) {}
}

function getSampleTestCase() {
  if (
    !currentProblem ||
    !Array.isArray(currentProblem.test_cases) ||
    currentProblem.test_cases.length === 0
  ) {
    return null;
  }
  return currentProblem.test_cases[0];
}

function getSampleInput() {
  const tc = getSampleTestCase();
  return tc ? String(tc.input ?? "") : "";
}

function normalizeOutput(text) {
  return String(text ?? "")
    .replace(/\r\n?/g, "\n")
    .trim();
}

function normalizeStdinForSampleMatch(text) {
  return String(text ?? "")
    .replace(/\r\n?/g, "\n")
    .trim()
    .replace(/\s+/g, " ");
}

function findMatchingSampleTestCase(stdinText) {
  const normInput = normalizeStdinForSampleMatch(stdinText);
  if (!normInput) return null;
  const cases = Array.isArray(currentProblem?.test_cases)
    ? currentProblem.test_cases
    : [];
  for (let i = 0; i < cases.length; i++) {
    const tc = cases[i];
    if (!tc) continue;
    if (
      normalizeStdinForSampleMatch(tc.input) === normInput &&
      tc.expected_output !== undefined &&
      tc.expected_output !== null
    ) {
      return { index: i + 1, testCase: tc };
    }
  }
  return null;
}

function updateStdinBadge() {
  const inputEl = document.getElementById("custom-stdin");
  const badgeEl = document.getElementById("stdin-mode-badge");
  if (!inputEl || !badgeEl) return;

  const val = inputEl.value;
  const match = findMatchingSampleTestCase(val);

  if (match) {
    badgeEl.textContent = `Sample #${match.index}`;
    badgeEl.className =
      "px-1.5 py-0.2 rounded bg-zinc-800 text-sky-400 border border-zinc-700 text-[10px]";
  } else if (val.trim() === "") {
    badgeEl.textContent = "Empty";
    badgeEl.className =
      "px-1.5 py-0.2 rounded bg-zinc-800 text-zinc-400 border border-zinc-700 text-[10px]";
  } else {
    badgeEl.textContent = "Custom";
    badgeEl.className =
      "px-1.5 py-0.2 rounded bg-sky-500/15 text-sky-300 border border-sky-500/30 text-[10px]";
  }
}

function toggleCustomInput(forceOpen = null) {
  const wrapper = document.getElementById("custom-stdin-wrapper");
  const caret = document.getElementById("stdin-caret");
  if (!wrapper) return;

  const shouldOpen =
    forceOpen !== null ? forceOpen : wrapper.classList.contains("hidden");
  wrapper.classList.toggle("hidden", !shouldOpen);
  if (caret) caret.textContent = shouldOpen ? "▾" : "▸";
}

function clearStaleEmptyTestcaseMessage() {
  const consoleEl = document.getElementById("console-output");
  const statusTag = document.getElementById("status-tag");
  if (
    consoleEl &&
    (consoleEl.textContent || "").includes("Testcase is empty.")
  ) {
    consoleEl.textContent = "Sample input loaded. Click Test Run to execute.";
    if (statusTag && statusTag.textContent === "Empty Testcase") {
      setSandboxStatusTag(
        "Ready",
        "text-[10px] font-mono bg-zinc-700/60 text-zinc-300 px-1.5 py-0.2 rounded",
      );
    }
  }
}

function fillSampleInput() {
  const inputEl = document.getElementById("custom-stdin");
  if (!inputEl) return;
  inputEl.value = getSampleInput();
  updateStdinBadge();
  clearStaleEmptyTestcaseMessage();
  toggleCustomInput(true);
}

function clearCustomInput() {
  const inputEl = document.getElementById("custom-stdin");
  if (!inputEl) return;
  inputEl.value = "";
  updateStdinBadge();
  toggleCustomInput(true);
  inputEl.focus();
}

function getSolvedMapKey() {
  return `lintiq_solved_map_${getWorkspaceMode()}_${currentUser?.id || "guest"}`;
}

function getSolvedMap() {
  try {
    return JSON.parse(localStorage.getItem(getSolvedMapKey()) || "{}") || {};
  } catch (_) {
    return {};
  }
}

function saveSolvedMap(map) {
  try {
    localStorage.setItem(getSolvedMapKey(), JSON.stringify(map));
  } catch (_) {}
}

function getGradeIcon(grade) {
  if (grade === "Surgical") return "";
  if (grade === "Clean") return "";
  return "";
}

function ensureCopyDiffButton() {
  let btn = document.getElementById("btn-copy-diff-card");
  if (btn) return btn;

  const anchor =
    document.getElementById("status-tag") ||
    document.getElementById("tray-tab-btn-output");
  if (!anchor || !anchor.parentElement) return null;

  btn = document.createElement("button");
  btn.id = "btn-copy-diff-card";
  btn.type = "button";
  btn.className =
    "hidden ml-auto mr-2 px-2 py-0.5 rounded text-[10px] font-mono font-medium bg-zinc-800 hover:bg-zinc-700 text-zinc-200 hover:text-white border border-zinc-700 transition cursor-pointer";
  btn.textContent = "Share Fix";
  btn.addEventListener("click", copyDiffCardToClipboard);

  if (anchor.id === "status-tag") {
    anchor.parentElement.insertBefore(btn, anchor);
  } else {
    anchor.parentElement.appendChild(btn);
  }
  return btn;
}

function hideCopyDiffButton() {
  lastDiffCardText = "";
  const btn = document.getElementById("btn-copy-diff-card");
  if (btn) {
    btn.classList.add("hidden");
    btn.textContent = "Share Fix";
  }
}

function isProblemCurrentlySolved(problem) {
  if (!problem || !problem.id) return false;
  const pidNum = Number(problem.id);
  const seqMatch = problemSequence.find((p) => Number(p.id) === pidNum);
  if (seqMatch && seqMatch.solved) return true;
  const solvedMap = getSolvedMap();
  return Boolean(solvedMap[String(problem.id)]);
}

function stripLanguageCommentsForPatch(code, language = "python") {
  const working = String(code ?? "").replace(/\r\n?/g, "\n");
  const lang = String(language || "python").trim().toLowerCase();
  if (lang === "python" || lang === "python3") {
    let out = "";
    let i = 0;
    const n = working.length;
    let tripleDelim = null;
    let singleDelim = null;
    let inComment = false;
    while (i < n) {
      const ch = working[i];
      if (inComment) {
        if (ch === "\n") {
          inComment = false;
          out += "\n";
        }
        i++;
        continue;
      }
      if (tripleDelim !== null) {
        if (ch === "\\" && i + 1 < n) {
          out += ch + working[i + 1];
          i += 2;
          continue;
        }
        if (working.startsWith(tripleDelim, i)) {
          out += tripleDelim;
          tripleDelim = null;
          i += 3;
          continue;
        }
        out += ch;
        i++;
        continue;
      }
      if (singleDelim !== null) {
        if (ch === "\\" && i + 1 < n) {
          out += ch + working[i + 1];
          i += 2;
          continue;
        }
        if (ch === singleDelim) {
          singleDelim = null;
        } else if (ch === "\n") {
          singleDelim = null;
        }
        out += ch;
        i++;
        continue;
      }
      if (working.startsWith("'''", i) || working.startsWith('"""', i)) {
        tripleDelim = working.slice(i, i + 3);
        out += tripleDelim;
        i += 3;
        continue;
      }
      if (ch === "'" || ch === '"') {
        singleDelim = ch;
        out += ch;
        i++;
        continue;
      }
      if (ch === "#") {
        inComment = true;
        i++;
        continue;
      }
      out += ch;
      i++;
    }
    return out;
  }

  if (["java", "cpp", "c++", "javascript", "js", "typescript", "ts", "go", "golang"].includes(lang)) {
    let out = "";
    let state = null;
    let i = 0;
    const n = working.length;
    while (i < n) {
      const ch = working[i];
      const nxt = i + 1 < n ? working[i + 1] : "";
      if (state === "line") {
        if (ch === "\n") {
          state = null;
          out += "\n";
        }
        i++;
        continue;
      }
      if (state === "block") {
        if (ch === "*" && nxt === "/") {
          state = null;
          i += 2;
        } else {
          if (ch === "\n") out += "\n";
          i++;
        }
        continue;
      }
      if (state === "'" || state === '"' || state === "`") {
        out += ch;
        if (ch === "\\" && i + 1 < n) {
          out += nxt;
          i += 2;
          continue;
        }
        if (ch === state) {
          state = null;
        }
        i++;
        continue;
      }
      if (ch === "/" && nxt === "/") {
        state = "line";
        i += 2;
        continue;
      }
      if (ch === "/" && nxt === "*") {
        state = "block";
        i += 2;
        continue;
      }
      if (ch === "'" || ch === '"' || ch === "`") {
        state = ch;
        out += ch;
        i++;
        continue;
      }
      out += ch;
      i++;
    }
    return out;
  }

  return working;
}

function normalizeCodeForPatchCheck(code, language = "python") {
  const commentFree = stripLanguageCommentsForPatch(code, language);
  return commentFree
    .replace(/\r\n?/g, "\n")
    .split("\n")
    .map((line) => line.replace(/\s+$/, ""))
    .filter((line) => line.trim() !== "");
}

function _findLongestMatchingBlock(a, b, alo, ahi, blo, bhi) {
  let bestI = alo;
  let bestJ = blo;
  let bestSize = 0;
  let j2len = new Map();
  for (let i = alo; i < ahi; i++) {
    const newj2len = new Map();
    for (let j = blo; j < bhi; j++) {
      if (a[i] === b[j]) {
        const k = (j2len.get(j - 1) || 0) + 1;
        newj2len.set(j, k);
        if (k > bestSize) {
          bestI = i - k + 1;
          bestJ = j - k + 1;
          bestSize = k;
        }
      }
    }
    j2len = newj2len;
  }
  return [bestI, bestJ, bestSize];
}

function computeMinimalPatchDiffStats(originalCode, submittedCode, language = "python") {
  const origLines = normalizeCodeForPatchCheck(originalCode, language);
  const subLines = normalizeCodeForPatchCheck(submittedCode, language);
  const maxAllowed = Math.max(3, Math.ceil(origLines.length * 0.4));

  if (origLines.length === 0) {
    return { changedLines: 0, maxAllowed, isEmpty: false };
  }
  if (subLines.length === 0) {
    return { changedLines: origLines.length, maxAllowed, isEmpty: true };
  }

  const n = origLines.length;
  const m = subLines.length;
  const queue = [[0, n, 0, m]];
  const matchingBlocks = [];
  while (queue.length > 0) {
    const [alo, ahi, blo, bhi] = queue.pop();
    const [i, j, k] = _findLongestMatchingBlock(origLines, subLines, alo, ahi, blo, bhi);
    if (k > 0) {
      matchingBlocks.push([i, j, k]);
      if (alo < i && blo < j) queue.push([alo, i, blo, j]);
      if (i + k < ahi && j + k < bhi) queue.push([i + k, ahi, j + k, bhi]);
    }
  }
  matchingBlocks.sort((x, y) => x[0] - y[0] || x[1] - y[1]);

  let prevI = 0;
  let prevJ = 0;
  let changedLines = 0;
  for (const [mi, mj, size] of matchingBlocks) {
    changedLines += Math.max(mi - prevI, mj - prevJ);
    prevI = mi + size;
    prevJ = mj + size;
  }
  changedLines += Math.max(n - prevI, m - prevJ);

  return { changedLines, maxAllowed, isEmpty: false };
}

function updatePatchBudgetBadge() {
  const pill = document.getElementById("patch-budget-pill");
  if (!pill) return;
  const problem = currentProblem || PROBLEMS[currentProblemIndex];
  if (!problem) return;

  const lang = currentLanguage || problem.language || "python";
  const starter = getProblemCode(problem, lang) || "";
  const ed = window.editor || window.monacoEditor || monacoEditor;
  const currentCode =
    ed && typeof ed.getValue === "function" ? ed.getValue() : starter;

  const { changedLines, maxAllowed, isEmpty } = computeMinimalPatchDiffStats(
    starter,
    currentCode,
    lang,
  );

  pill.textContent = `Patch: ${changedLines}/${maxAllowed} lines`;
  const overBudget = isEmpty || changedLines > maxAllowed;
  const nearLimit = !overBudget && changedLines >= Math.max(1, maxAllowed - 1);

  if (overBudget) {
    pill.className =
      "inline-flex items-center text-[11px] bg-rose-500/15 border border-rose-500/40 text-rose-300 px-2 py-0.5 rounded font-medium tabular-nums whitespace-nowrap shrink-0";
    pill.title = "Too many lines changed — keep your fix minimal";
  } else if (nearLimit) {
    pill.className =
      "inline-flex items-center text-[11px] bg-amber-500/15 border border-amber-500/35 text-amber-300 px-2 py-0.5 rounded font-medium tabular-nums whitespace-nowrap shrink-0";
    pill.title = "Approaching patch budget — keep edits surgical";
  } else if (changedLines > 0) {
    pill.className =
      "inline-flex items-center text-[11px] bg-emerald-500/10 border border-emerald-500/25 text-emerald-300 px-2 py-0.5 rounded font-medium tabular-nums whitespace-nowrap shrink-0";
    pill.title = "Minimal patch budget: edits vs. starter code";
  } else {
    pill.className =
      "inline-flex items-center text-[11px] bg-white/[0.04] border border-white/[0.08] text-zinc-400 px-2 py-0.5 rounded font-medium tabular-nums whitespace-nowrap shrink-0";
    pill.title = "Minimal patch budget: edits vs. starter code";
  }
}
window.updatePatchBudgetBadge = updatePatchBudgetBadge;

function computeSimpleLineDiffCount(originalCode, patchedCode) {
  const origLines = String(originalCode ?? "")
    .replace(/\r\n/g, "\n")
    .split("\n");
  const nextLines = String(patchedCode ?? "")
    .replace(/\r\n/g, "\n")
    .split("\n");
  const maxLen = Math.max(origLines.length, nextLines.length);
  let changed = 0;
  for (let i = 0; i < maxLen; i++) {
    if ((origLines[i] ?? "") !== (nextLines[i] ?? "")) {
      changed += 1;
    }
  }
  return Math.max(1, changed);
}

function formatShareDuration(seconds) {
  if (typeof window.formatDuration === "function") {
    return window.formatDuration(seconds);
  }
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  if (total < 60) return `${total}s`;
  if (total < 3600) {
    const mins = Math.floor(total / 60);
    const rem = total % 60;
    return rem > 0 ? `${mins}m ${rem}s` : `${mins}m`;
  }
  const hours = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  return `${hours}h ${String(mins).padStart(2, "0")}m`;
}

function updateSharePatchButtonState() {
  const btn = document.getElementById("share-patch-btn");
  if (!btn) return;
  if (currentProblemSolved) {
    btn.disabled = false;
    btn.title = "Copy Share Patch summary to clipboard";
    btn.className =
      "inline-flex items-center gap-1 px-2.5 py-1 rounded text-[11px] font-mono font-semibold bg-emerald-500/15 hover:bg-emerald-500/25 border border-emerald-500/45 text-emerald-300 shadow-[0_0_12px_rgba(16,185,129,0.28)] cursor-pointer transition whitespace-nowrap";
  } else {
    btn.disabled = true;
    btn.title = "Solve this bug to unlock Share Patch";
    btn.className =
      "inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-mono font-medium bg-surface border border-surface-border text-gray-400 opacity-45 cursor-not-allowed transition whitespace-nowrap";
  }
  btn.innerHTML = `<span>Share Patch</span>`;
}

function buildSharePatchSummary() {
  if (!currentProblem) return "";
  const difficulty = getWorkspaceDifficultyMeta(
    currentProblem.difficulty,
  ).label;
  const article = /^[aeiou]/i.test(difficulty) ? "an" : "a";
  const rawLang = (
    currentLanguage ||
    currentProblem.language ||
    "python"
  ).toLowerCase();
  const langNames = {
    python: "Python",
    java: "Java 21",
    cpp: "C++20",
    javascript: "JavaScript",
    typescript: "TypeScript",
    go: "Go 1.22",
  };
  const language = langNames[rawLang] || rawLang;
  const category = currentProblem.category || "Debugging";
  const starterCode = getProblemCode(currentProblem, rawLang);
  const currentCode = monacoEditor
    ? monacoEditor.getValue()
    : lastPassingPatchCode || starterCode;
  const computedDiff = computeSimpleLineDiffCount(starterCode, currentCode);
  const linesChanged = Math.max(1, lastPatchLinesChanged ?? computedDiff);
  const formattedTime =
    typeof lastSolveDurationSeconds === "number" && lastSolveDurationSeconds > 0
      ? formatShareDuration(lastSolveDurationSeconds)
      : "";
  const timePart = formattedTime ? ` in ${formattedTime}` : "";
  const shareMode = getWorkspaceMode();
  return `Fixed ${article} ${difficulty} ${language} bug (${category})${timePart} on LeeIQ — ${linesChanged} ${linesChanged === 1 ? "line" : "lines"} changed. Can you beat it? https://leeiq.com/?mode=${encodeURIComponent(shareMode)}&id=${currentProblem.id}`;
}

const COPY_LINK_DEFAULT_HTML = `<svg class="w-3 h-3 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13.828 10.172a4 4 0 00-5.656 0l-4 4a4 4 0 105.656 5.656l1.102-1.101m-.758-4.899a4 4 0 005.656 0l4-4a4 4 0 00-5.656-5.656l-1.1 1.1" /></svg><span>Copy Link</span>`;
let copyChallengeLinkTimer = null;

async function writeTextToClipboard(text) {
  let copied = false;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch (_) {
      copied = false;
    }
  }
  if (!copied) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    copied = document.execCommand("copy");
    document.body.removeChild(ta);
    if (!copied) {
      throw new Error("Clipboard write blocked");
    }
  }
}

function resetCopyChallengeLinkButton(problem = currentProblem) {
  if (copyChallengeLinkTimer) {
    clearTimeout(copyChallengeLinkTimer);
    copyChallengeLinkTimer = null;
  }
  const btn = document.getElementById("copy-challenge-link-btn");
  if (!btn) return;
  const hasValidId = Boolean(
    problem && problem.id !== undefined && problem.id !== null,
  );
  btn.disabled = !hasValidId;
  btn.classList.remove(
    "text-emerald-300",
    "border-emerald-500/45",
    "bg-emerald-500/15",
  );
  btn.innerHTML = COPY_LINK_DEFAULT_HTML;
}

async function copyChallengeLink() {
  if (
    !currentProblem ||
    currentProblem.id === undefined ||
    currentProblem.id === null
  )
    return;
  const url = `https://leeiq.com/?mode=${encodeURIComponent(getWorkspaceMode())}&id=${encodeURIComponent(currentProblem.id)}`;
  const btn = document.getElementById("copy-challenge-link-btn");
  try {
    await writeTextToClipboard(url);
    if (typeof showToast === "function") {
      showToast("Challenge link copied!", "success");
    }
    if (btn) {
      if (copyChallengeLinkTimer) clearTimeout(copyChallengeLinkTimer);
      btn.classList.add(
        "text-emerald-300",
        "border-emerald-500/45",
        "bg-emerald-500/15",
      );
      btn.innerHTML = `<span>✓</span><span>Copied</span>`;
      copyChallengeLinkTimer = setTimeout(() => {
        copyChallengeLinkTimer = null;
        resetCopyChallengeLinkButton(currentProblem);
      }, 2000);
    }
  } catch (err) {
    console.warn("Challenge link copy failed:", err);
    if (typeof showToast === "function") {
      showToast("Could not copy challenge link.", "error");
    }
  }
}
window.copyChallengeLink = copyChallengeLink;

async function copySharePatchSummary() {
  if (!currentProblemSolved || !currentProblem) return;
  const summary = buildSharePatchSummary();
  if (!summary) return;
  const btn = document.getElementById("share-patch-btn");
  try {
    await writeTextToClipboard(summary);
    if (typeof showToast === "function") {
      showToast("Patch summary copied to clipboard!", "success");
    }
    if (btn) {
      btn.innerHTML = `<span>✓</span><span>Copied!</span>`;
      setTimeout(() => {
        if (btn && currentProblemSolved) {
          btn.innerHTML = `<span>Share Patch</span>`;
        }
      }, 2000);
    }
  } catch (err) {
    console.warn("Clipboard copy failed:", err);
    if (typeof showToast === "function") {
      showToast("Could not copy patch summary.", "error");
    }
  }
}
window.copySharePatchSummary = copySharePatchSummary;

function updateAnalyzePatchButtonState() {
  const btn = document.getElementById("analyze-patch-btn");
  if (!btn) return;
  if (canAnalyzeCurrentPatch) {
    btn.disabled = false;
    btn.title = "Open Senior Engineer Code Review";
    btn.className =
      "flex items-center gap-1.5 bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/45 text-cyan-200 shadow-[0_0_12px_rgba(34,211,238,0.22)] px-2.5 py-1 rounded-md transition text-xs font-semibold cursor-pointer whitespace-nowrap";
  } else {
    btn.disabled = true;
    btn.title = "Submit a passing patch to unlock Senior Engineer Review";
    btn.className =
      "flex items-center gap-1.5 bg-surface-card border border-surface-border text-gray-400 opacity-45 cursor-not-allowed px-2.5 py-1 rounded-md transition text-xs font-semibold whitespace-nowrap";
  }
}

function renderPatchReviewCards(review) {
  const cardsEl = document.getElementById("review-cards");
  if (!cardsEl) return;
  const sections = [
    {
      label: "Root Cause",
      icon: "🐞",
      accent: "border-rose-500/30 bg-rose-500/5 text-rose-300",
      text: review?.root_cause || "Original logic failed on edge-case inputs.",
    },
    {
      label: "Patch Quality",
      icon: "✅",
      accent: "border-emerald-500/30 bg-emerald-500/5 text-emerald-300",
      text: review?.patch_quality || "Fix passes all assertions cleanly.",
    },
    {
      label: "Production Tip",
      icon: "🛡️",
      accent: "border-cyan-500/30 bg-cyan-500/5 text-cyan-300",
      text:
        review?.production_tip ||
        "Guard boundary conditions with explicit tests in CI.",
    },
  ];
  cardsEl.innerHTML = sections
    .map(
      (s) => `
    <div class="rounded-lg border p-3.5 ${s.accent}">
      <div class="text-[11px] font-mono uppercase tracking-wider font-bold mb-1.5 flex items-center gap-1.5">
        <span>${s.icon}</span><span>${escapeHtml(s.label)}</span>
      </div>
      <p class="text-xs sm:text-sm text-gray-200 leading-relaxed">${escapeHtml(s.text)}</p>
    </div>
  `,
    )
    .join("");
  cardsEl.classList.remove("hidden");
}

function closePatchReviewModal() {
  document.getElementById("patch-review-modal")?.classList.add("hidden");
}
window.closePatchReviewModal = closePatchReviewModal;

function promptSignInForAiFeature(toastMessage) {
  if (typeof showToast === "function") {
    showToast(
      toastMessage || "Sign in to unlock AI-powered LeeIQ features.",
      "warn",
    );
  }
  if (typeof openAuthModal === "function") {
    openAuthModal("login");
  }
}

async function openPatchReviewModal() {
  if (!canAnalyzeCurrentPatch || !currentProblem) return;
  if (!currentSession?.access_token) {
    promptSignInForAiFeature(
      "Sign in to unlock Senior Engineer AI patch review.",
    );
    return;
  }
  const modal = document.getElementById("patch-review-modal");
  const badgeEl = document.getElementById("review-problem-badge");
  const loadingEl = document.getElementById("review-loading");
  const errorEl = document.getElementById("review-error");
  const cardsEl = document.getElementById("review-cards");
  if (!modal) return;

  if (badgeEl) {
    badgeEl.textContent = `${currentProblem.id}. ${currentProblem.title || "Challenge"}`;
  }
  errorEl?.classList.add("hidden");
  cardsEl?.classList.add("hidden");
  modal.classList.remove("hidden");

  const userCode = monacoEditor
    ? monacoEditor.getValue()
    : lastPassingPatchCode;
  const language = currentLanguage || currentProblem.language || "python";
  const mode = getWorkspaceMode();
  const cacheKey = `${mode}::${currentProblem.id}::${language}::${userCode}`;

  if (patchReviewCache.has(cacheKey)) {
    loadingEl?.classList.add("hidden");
    renderPatchReviewCards(patchReviewCache.get(cacheKey));
    return;
  }

  loadingEl?.classList.remove("hidden");
  try {
    const res = await wsFetch(
      `${API}/review-patch`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          problem_id: Number(currentProblem.id),
          user_code: userCode,
          language,
          mode,
        }),
      },
      { requireAuth: true },
    );
    if (res.status === 401) {
      closePatchReviewModal();
      promptSignInForAiFeature(
        "Your session expired. Sign in again to run AI patch review.",
      );
      return;
    }
    const review = await parseJsonResponse(res);
    patchReviewCache.set(cacheKey, review);
    renderPatchReviewCards(review);
  } catch (err) {
    if (errorEl) {
      errorEl.textContent = `Could not generate Senior Engineer review: ${err.message}`;
      errorEl.classList.remove("hidden");
    }
  } finally {
    loadingEl?.classList.add("hidden");
  }
}
window.openPatchReviewModal = openPatchReviewModal;

function buildDiffCardMarkdown(problem, metrics, pointsEarned, solveSecs) {
  const fence = String.fromCharCode(96).repeat(3);
  const icon = getGradeIcon(metrics.grade);
  const allDiff = Array.isArray(metrics.diff_lines) ? metrics.diff_lines : [];
  const shownLines = allDiff.slice(0, 10);
  const totalChanged =
    (metrics.lines_added || 0) + (metrics.lines_removed || 0);
  const remaining = Math.max(0, totalChanged - shownLines.length);

  const codeBody =
    shownLines.length > 0
      ? shownLines.join("\n") +
        (remaining > 0 ? `\n... (+${remaining} more changed lines)` : "")
      : "# (No line diff recorded)";

  const multPart = metrics.multiplier > 1 ? `, ${metrics.multiplier}x` : "";
  const ptsPart = pointsEarned > 0 ? ` | +${pointsEarned} pts` : "";

  const formattedSolveTime = formatShareDuration(solveSecs);
  return [
    `${icon} LeeIQ — ${problem.title} (${problem.id})`,
    `${metrics.grade} Patch (+${metrics.lines_added} -${metrics.lines_removed} lines${multPart}) | ⚡ ${metrics.runtime_ms}ms | ⏱️ ${formattedSolveTime}${ptsPart}`,
    fence,
    codeBody,
    fence,
    "Try to beat my fix 👉 https://leeiq.com",
  ].join("\n");
}

async function copyDiffCardToClipboard() {
  if (!lastDiffCardText) return;
  const btn = document.getElementById("btn-copy-diff-card");
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(lastDiffCardText);
    } else {
      const ta = document.createElement("textarea");
      ta.value = lastDiffCardText;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
    if (btn) {
      btn.textContent = "✓ Copied!";
      setTimeout(() => {
        if (btn && !btn.classList.contains("hidden")) {
          btn.textContent = "Share Fix";
        }
      }, 2000);
    }
  } catch (err) {
    console.warn("Clipboard copy failed:", err);
  }
}

function recordLintIQSolve(solveSeconds, passed, actualRuntimeMs = null) {
  if (!currentUser?.id) return;

  const key = `lintiq_user_metrics_${currentUser.id}`;
  const current = JSON.parse(localStorage.getItem(key) || "null") || {
    labels: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    patchesSolved: [0, 0, 0, 0, 0, 0, 0],
    avgLatencyMs: [0, 0, 0, 0, 0, 0, 0],
    totalAccepted: 0,
    totalAttempts: 0,
    passRate: 0,
    bestStreak: 0,
  };

  const todayIdx = current.patchesSolved.length - 1;
  current.totalAttempts = (current.totalAttempts || 0) + 1;

  if (passed) {
    current.patchesSolved[todayIdx] += 1;
    current.totalAccepted = (current.totalAccepted || 0) + 1;
    current.bestStreak = Math.max(current.bestStreak || 0, streak);
  }

  current.passRate = Math.round(
    (current.totalAccepted / current.totalAttempts) * 100,
  );

  const execMs =
    typeof actualRuntimeMs === "number" && actualRuntimeMs > 0
      ? Math.round(actualRuntimeMs)
      : Math.max(18, Math.min(120, Math.round(solveSeconds * 1.5)));

  current.avgLatencyMs[todayIdx] =
    current.avgLatencyMs[todayIdx] === 0
      ? execMs
      : Math.round((current.avgLatencyMs[todayIdx] + execMs) / 2);

  localStorage.setItem(key, JSON.stringify(current));

  if (typeof window.syncSettingsModalAuth === "function") {
    window.syncSettingsModalAuth();
  }
}

let activeInterviewSession = null;
let interviewClockOffsetMs = 0;
let interviewSessionRequestSeq = 0;

function getServerRemainingSeconds() {
  if (!activeInterviewSession || !activeInterviewSession.expires_at) {
    return null;
  }
  const expMs = Date.parse(activeInterviewSession.expires_at);
  if (!Number.isFinite(expMs)) return null;
  const nowAdjustedMs = Date.now() + interviewClockOffsetMs;
  return Math.max(0, Math.floor((expMs - nowAdjustedMs) / 1000));
}

function applySessionFromPayload(sess) {
  if (!sess) return;
  activeInterviewSession = sess;
  const expMs = Date.parse(sess.expires_at);
  const localTargetExpMs =
    Date.now() + Number(sess.remaining_seconds || 0) * 1000;
  interviewClockOffsetMs = Number.isFinite(expMs)
    ? expMs - localTargetExpMs
    : 0;
  startTimer();
  updateTimerDisplay();
}

function updateInterviewLockUI(problem) {
  const overlay = document.getElementById("interview-lock-overlay");
  const metaEl = document.getElementById("interview-lock-meta");
  const hintEl = document.getElementById("interview-lock-hint");
  const startBtn = document.getElementById("btn-start-interview");
  const testBtn = document.getElementById("btn-test-run");
  const submitBtn = document.getElementById("btn-submit");
  const langBtn = document.getElementById("lang-dropdown-btn");

  const isLocked = Boolean(problem?.locked);
  if (overlay) {
    overlay.classList.toggle("hidden", !isLocked);
  }
  const ed = window.editor || window.monacoEditor || monacoEditor;
  if (ed) {
    ed.updateOptions({ readOnly: isLocked });
    if (isLocked) {
      isInjectingCode = true;
      ed.setValue("");
      isInjectingCode = false;
    }
  }
  if (testBtn) testBtn.disabled = isLocked;
  if (submitBtn) submitBtn.disabled = isLocked;
  if (langBtn) langBtn.disabled = isLocked;

  if (!isLocked) return;

  const limitSec = Number(problem.time_limit_seconds || 900);
  const mins = Math.floor(limitSec / 60);
  const secs = limitSec % 60;
  const timeText = `${mins}:${String(secs).padStart(2, "0")}`;
  const diffLabel = getWorkspaceDifficultyMeta(problem.difficulty).label;
  if (metaEl) {
    metaEl.textContent = `${diffLabel} • ${problem.category || "Interview"} • ${timeText} server clock. Code, test inputs, and hints remain locked until you start.`;
  }
  if (hintEl) {
    hintEl.textContent = currentSession?.access_token
      ? "Click above to start your server-side timer and reveal the challenge."
      : "Sign in required to start your server-enforced interview timer.";
  }
  if (startBtn) {
    startBtn.disabled = false;
    startBtn.textContent = currentSession?.access_token
      ? "Start Timed Interview"
      : "Sign In & Start Interview";
  }
}

async function unlockTimedInterview() {
  if (!currentProblem) return;
  const pid = Number(currentProblem.id);
  const accessToken =
    typeof window.getValidAccessToken === "function"
      ? await window.getValidAccessToken()
      : currentSession?.access_token || null;
  if (!accessToken) {
    pendingInterviewUnlockProblemId = pid;
    if (typeof openAuthModal === "function") {
      openAuthModal("login", "Sign in required to start your timed interview.");
    }
    return;
  }

  const startBtn = document.getElementById("btn-start-interview");
  if (startBtn) {
    startBtn.disabled = true;
    startBtn.textContent = "Starting Server Clock...";
  }
  try {
    const startRes = await wsFetch(
      `${API}/api/sessions/start`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          mode: "interview",
          problem_id: pid,
        }),
      },
      { requireAuth: true },
    );
    if (startRes.status === 401) {
      pendingInterviewUnlockProblemId = pid;
      if (typeof openAuthModal === "function") {
        openAuthModal("login", "Your session expired. Sign in to start your timed interview.");
      }
      return;
    }
    if (!startRes.ok) {
      throw new Error(`HTTP ${startRes.status}`);
    }
    const sess = await startRes.json();
    const targetLang = currentLanguage || currentProblem.language || "python";
    const probRes = await wsFetch(
      `${API_BASE}/problems/${encodeURIComponent(pid)}?mode=interview&lang=${encodeURIComponent(targetLang)}`,
      {},
      { requireAuth: true },
    );
    if (!probRes.ok) {
      throw new Error(`HTTP ${probRes.status}`);
    }
    const unlockedProblem = await probRes.json();
    pendingInterviewUnlockProblemId = null;
    renderProblem(unlockedProblem);
    if (!unlockedProblem.session) {
      applySessionFromPayload(sess);
    }
  } catch (err) {
    console.warn("Could not unlock timed interview:", err);
    if (typeof showToast === "function") {
      showToast("Could not start timed interview. Please try again.", "error");
    }
    if (startBtn) {
      startBtn.disabled = false;
      startBtn.textContent = "Start Timed Interview";
    }
  }
}
window.unlockTimedInterview = unlockTimedInterview;

async function startOrResumeInterviewSession(problem) {
  if (
    !problem ||
    problem.locked ||
    getWorkspaceMode() !== "interview" ||
    Number(problem.id) >= 100000
  ) {
    return;
  }
  if (problem.session) {
    applySessionFromPayload(problem.session);
    return;
  }
  const accessToken =
    typeof window.getValidAccessToken === "function"
      ? await window.getValidAccessToken()
      : currentSession?.access_token || null;
  if (!accessToken) {
    const status = document.getElementById("timer-status");
    if (status) {
      status.textContent = "Sign in to start timer";
      status.className = "text-[11px] font-normal text-amber-400";
    }
    return;
  }

  const reqSeq = ++interviewSessionRequestSeq;
  try {
    const res = await wsFetch(
      `${API}/api/sessions/start`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          mode: "interview",
          problem_id: Number(problem.id),
        }),
      },
      { requireAuth: true },
    );
    if (!res.ok) return;
    const sess = await res.json();
    if (
      reqSeq !== interviewSessionRequestSeq ||
      !currentProblem ||
      Number(currentProblem.id) !== Number(problem.id)
    ) {
      return;
    }

    applySessionFromPayload(sess);
  } catch (err) {
    console.warn("Could not start server timed session:", err);
  }
}

const STALE_TIMER_STORAGE_KEYS = [
  "lintiq_solve_start",
  "lintiq_timer_start",
  "lintiq_timer_state",
  "lintiq_active_timer",
];

function clearStaleSolveTimerStorage() {
  for (const store of [
    typeof localStorage !== "undefined" ? localStorage : null,
    typeof sessionStorage !== "undefined" ? sessionStorage : null,
  ]) {
    if (!store) continue;
    for (const key of STALE_TIMER_STORAGE_KEYS) {
      try {
        store.removeItem(key);
      } catch (_) {}
    }
  }
}

function resetTimer() {
  clearInterval(timerInterval);
  timerInterval = null;
  timerSeconds = 0;
  timerRunning = false;
  timerPaused = false;
  timerPauseReason = null;
  timerLastTickAt = 0;
  timerLastActivityAt = Date.now();
  activeInterviewSession = null;
  interviewClockOffsetMs = 0;
  interviewSessionRequestSeq += 1;
  clearStaleSolveTimerStorage();
  updateTimerDisplay();
  const status = document.getElementById("timer-status");
  if (status) {
    status.textContent = "Ready";
    status.className = "text-[11px] font-normal text-zinc-400";
  }
}

function pauseTimer(reason = "visibility", statusLabel = "Paused") {
  const isInterview =
    getWorkspaceMode() === "interview" && activeInterviewSession;
  if (isInterview) return;
  if (!timerRunning && timerInterval === null) return;
  clearInterval(timerInterval);
  timerInterval = null;
  timerRunning = false;
  timerPaused = true;
  timerPauseReason = reason;
  timerLastTickAt = 0;
  const status = document.getElementById("timer-status");
  if (status) {
    status.textContent = statusLabel;
    status.className = "text-[11px] font-normal text-amber-400";
  }
}

function markTimerActivity(allowAutoResume = true) {
  timerLastActivityAt = Date.now();
  if (
    allowAutoResume &&
    timerPaused &&
    timerPauseReason === "idle" &&
    !(typeof document !== "undefined" && document.hidden) &&
    currentProblem &&
    !currentProblem.locked &&
    !currentProblemSolved
  ) {
    let prefs = {};
    try {
      prefs =
        JSON.parse(localStorage.getItem("lintiq_editor_prefs_v1") || "null") ||
        {};
    } catch (_) {}
    if (prefs.autoTimer !== false) {
      startTimer();
    }
  }
}

function startTimer() {
  if (timerRunning) return;
  const isInterview =
    getWorkspaceMode() === "interview" && activeInterviewSession;
  if (!isInterview) {
    if (typeof document !== "undefined" && document.hidden) {
      timerPaused = true;
      timerPauseReason = "visibility";
      return;
    }
    if (currentProblem?.locked) return;
  }
  timerRunning = true;
  timerPaused = false;
  timerPauseReason = null;
  timerLastActivityAt = Date.now();
  timerLastTickAt = Date.now();
  const status = document.getElementById("timer-status");
  if (status) {
    status.textContent = isInterview ? "Remaining" : "Running";
    status.className = "text-[11px] font-normal text-emerald-400";
  }

  timerInterval = setInterval(() => {
    if (getWorkspaceMode() === "interview" && activeInterviewSession) {
      const rem = getServerRemainingSeconds();
      if (rem !== null) {
        timerSeconds = rem;
        updateTimerDisplay();
        if (rem <= 0) {
          clearInterval(timerInterval);
          timerInterval = null;
          timerRunning = false;
          if (status) {
            status.textContent = "Time Expired";
            status.className = "text-[11px] font-semibold text-rose-400";
          }
        }
        return;
      }
    }
    if (typeof document !== "undefined" && document.hidden) {
      pauseTimer("visibility", "Paused");
      return;
    }
    const now = Date.now();
    if (now - timerLastActivityAt >= TIMER_IDLE_TIMEOUT_MS) {
      pauseTimer("idle", "Paused");
      return;
    }
    timerLastTickAt = now;
    timerSeconds = Math.min(MAX_SOLVE_TIMER_SECONDS, timerSeconds + 1);
    updateTimerDisplay();
  }, 1000);
}

function stopTimer(
  statusLabel = "Solved",
  statusTone = "text-[11px] font-normal text-sky-400",
  resetElapsed = false,
) {
  clearInterval(timerInterval);
  timerInterval = null;
  timerRunning = false;
  timerPaused = false;
  timerPauseReason = null;
  timerLastTickAt = 0;
  clearStaleSolveTimerStorage();
  if (resetElapsed) {
    timerSeconds = 0;
    updateTimerDisplay();
  }
  const status = document.getElementById("timer-status");
  if (status) {
    status.textContent = statusLabel;
    status.className = statusTone;
  }
}

function updateTimerDisplay() {
  let shownSeconds = timerSeconds;
  const isInterviewTimed =
    getWorkspaceMode() === "interview" && activeInterviewSession;
  if (isInterviewTimed) {
    const rem = getServerRemainingSeconds();
    if (rem !== null) {
      shownSeconds = rem;
      timerSeconds = rem;
    }
  }
  const mins = String(Math.floor(shownSeconds / 60)).padStart(2, "0");
  const secs = String(shownSeconds % 60).padStart(2, "0");
  const display = document.getElementById("timer-display");
  if (display) display.textContent = `${mins}:${secs}`;

  const hud = document.getElementById("timer-hud");
  if (hud && isInterviewTimed) {
    if (shownSeconds <= 30) {
      hud.className =
        "flex items-center gap-1.5 bg-rose-500/10 border border-rose-500/30 px-2.5 py-1 rounded-md text-rose-400 whitespace-nowrap";
    } else if (shownSeconds <= 120) {
      hud.className =
        "flex items-center gap-1.5 bg-amber-500/10 border border-amber-500/30 px-2.5 py-1 rounded-md text-amber-400 whitespace-nowrap";
    } else {
      hud.className =
        "flex items-center gap-1.5 bg-white/[0.03] border border-white/[0.07] px-2.5 py-1 rounded-md text-emerald-400 whitespace-nowrap";
    }
  }
}

function formatProblemDescriptionText(rawDesc) {
  let text = String(rawDesc || "").trim();
  if (!text) return "";
  text = text.replace(
    /\bWrite a Python program that\b/gi,
    "Fix the bug in the program that",
  );
  text = text.replace(
    /\bWrite a program that\b/gi,
    "Fix the bug in the program that",
  );
  return text;
}

function formatInlineCodeHtml(rawText) {
  const escaped = escapeHtml(String(rawText || ""));
  return escaped
    .replace(
      /`([^`]+)`/g,
      '<code class="px-1.5 py-0.5 rounded bg-white/[0.08] border border-white/[0.08] font-mono text-[12.5px] text-emerald-300">$1</code>',
    )
    .replace(
      /\*\*([^*]+)\*\*/g,
      '<strong class="font-semibold text-white">$1</strong>',
    );
}

function formatTextSegmentHtml(segmentText) {
  const text = String(segmentText || "").trim();
  if (!text) return "";

  // 1. Numbered list ("1. ... 2. ... 3. ...")
  const firstItemMatch = text.match(/(?:^|\s|:\s*)1\.\s+/);
  const hasSecondItem = /(?:^|\s)2\.\s+/.test(text);
  if (firstItemMatch && hasSecondItem) {
    const splitIdx =
      firstItemMatch.index + (firstItemMatch[0].startsWith("1.") ? 0 : 1);
    const intro = text.slice(0, splitIdx).trim();
    const rest = text.slice(splitIdx).trim();

    const itemMatches = [...rest.matchAll(/(?:^|\s)(\d+)\.\s+/g)];
    const items = [];
    let trailing = "";

    for (let i = 0; i < itemMatches.length; i++) {
      const start = itemMatches[i].index + itemMatches[i][0].length;
      const end =
        i + 1 < itemMatches.length ? itemMatches[i + 1].index : rest.length;
      let body = rest.slice(start, end).trim();

      if (i === itemMatches.length - 1) {
        const nlIdx = body.indexOf("\n");
        if (nlIdx !== -1) {
          trailing = body.slice(nlIdx + 1).trim();
          body = body.slice(0, nlIdx).trim();
        } else {
          const sentenceSplit = body.match(
            /^(.+?\.)\s+((?:If|Otherwise|Output|Print|Return|Note|Constraints|For|Given|When|Your|Ensure)\b[\s\S]*)$/,
          );
          if (sentenceSplit) {
            body = sentenceSplit[1].trim();
            trailing = sentenceSplit[2].trim();
          }
        }
      }
      if (body) items.push(body);
    }

    if (items.length >= 2) {
      const parts = [];
      if (intro) {
        parts.push(
          `<p class="m-0 text-zinc-100">${formatInlineCodeHtml(intro)}</p>`,
        );
      }
      parts.push(
        `<ol class="list-decimal pl-5 space-y-1.5 m-0 text-zinc-200 marker:text-emerald-400 marker:font-semibold">${items
          .map((item) => `<li>${formatInlineCodeHtml(item)}</li>`)
          .join("")}</ol>`,
      );
      if (trailing) {
        parts.push(
          `<p class="m-0 text-zinc-200">${formatInlineCodeHtml(trailing)}</p>`,
        );
      }
      return parts.join("");
    }
  }

  // 2. Multi-line paragraphs, section headings (**Input**, Stdin:, Stdout:, Output:), or bullet lines
  const rawLines = text
    .split(/\n+/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (rawLines.length > 1) {
    const out = [];
    let bulletBuf = [];
    let inSection = false;
    const sectionHeaderMap = {
      stdin: "Input",
      input: "Input",
      "input format": "Input",
      stdout: "Output",
      output: "Output",
      "output format": "Output",
      constraints: "Constraints",
      note: "Note",
      notes: "Notes",
      rules: "Rules",
      example: "Example",
      examples: "Examples",
    };
    const flushBullets = () => {
      if (!bulletBuf.length) return;
      out.push(
        `<ul class="list-disc pl-5 space-y-1 m-0 text-zinc-200 marker:text-emerald-400">${bulletBuf
          .map((b) => `<li>${formatInlineCodeHtml(b)}</li>`)
          .join("")}</ul>`,
      );
      bulletBuf = [];
    };
    for (const line of rawLines) {
      const normalizedHeading = line
        .replace(/^\*\*|\*\*:?$/g, "")
        .replace(/:$/, "")
        .trim()
        .toLowerCase();
      if (/^[-*•]\s+/.test(line)) {
        bulletBuf.push(line.replace(/^[-*•]\s+/, ""));
      } else if (
        /^\*\*[^*]+\*\*:?$/.test(line) ||
        sectionHeaderMap[normalizedHeading]
      ) {
        flushBullets();
        const label =
          sectionHeaderMap[normalizedHeading] ||
          line.replace(/^\*\*|\*\*:?$/g, "").trim();
        inSection = true;
        out.push(
          `<div class="text-[11px] font-semibold uppercase tracking-wider text-emerald-400 pt-1.5">${escapeHtml(label)}</div>`,
        );
      } else if (inSection || /^Line\s+\d+\s*:/i.test(line)) {
        // Group section lines (e.g. "Line 1: ...", "Line 2: ...") cleanly as tight points
        const formattedLine = line.replace(/^(Line\s+\d+)\s*:\s*/i, "**$1:** ");
        bulletBuf.push(formattedLine);
      } else {
        flushBullets();
        out.push(
          `<p class="m-0 text-zinc-100">${formatInlineCodeHtml(line)}</p>`,
        );
      }
    }
    flushBullets();
    return out.join("");
  }

  // Standalone section heading (**Input** / **Output**)
  if (/^\*\*[^*]+\*\*:?$/.test(text)) {
    const heading = text.replace(/^\*\*|\*\*:?$/g, "").trim();
    return `<div class="text-xs font-semibold uppercase tracking-wider text-emerald-400 pt-1">${escapeHtml(heading)}</div>`;
  }

  // 3. Long single-block prose: break cleanly into lead sentence + point-wise bullets
  const sentences = text.match(/[^.!?]+[.!?]+(?:\s|$)/g);
  if (sentences && sentences.length >= 3) {
    const cleanSentences = sentences.map((s) => s.trim()).filter(Boolean);
    const lead = cleanSentences[0];
    const points = cleanSentences.slice(1);
    return (
      `<p class="m-0 text-zinc-100 font-medium">${formatInlineCodeHtml(lead)}</p>` +
      `<ul class="list-disc pl-5 space-y-1.5 m-0 text-zinc-300 marker:text-emerald-400">${points
        .map((pt) => `<li>${formatInlineCodeHtml(pt)}</li>`)
        .join("")}</ul>`
    );
  }

  return `<p class="m-0 text-zinc-100">${formatInlineCodeHtml(text)}</p>`;
}

function formatProblemDescriptionHtml(rawDesc) {
  const text = formatProblemDescriptionText(rawDesc)
    .replace(/\r\n/g, "\n")
    .trim();
  if (!text) return "";

  // Extract fenced code blocks (```...```) so they render as clean pre/code cards
  const fenceRe = /```[a-zA-Z0-9_-]*\n?([\s\S]*?)```/g;
  const parts = [];
  let lastIdx = 0;
  let match;

  while ((match = fenceRe.exec(text)) !== null) {
    const before = text.slice(lastIdx, match.index).trim();
    if (before) parts.push(formatTextSegmentHtml(before));
    const codeBody = match[1].replace(/^\n+|\n+$/g, "");
    if (codeBody) {
      parts.push(
        `<pre class="rounded-lg bg-[#080c13]/85 border border-white/[0.08] px-3.5 py-2.5 font-mono text-xs text-zinc-200 overflow-x-auto leading-relaxed m-0"><code>${escapeHtml(codeBody)}</code></pre>`,
      );
    }
    lastIdx = fenceRe.lastIndex;
  }

  const after = text.slice(lastIdx).trim();
  if (after) parts.push(formatTextSegmentHtml(after));

  return (
    parts.join("") ||
    `<p class="m-0 text-zinc-100">${formatInlineCodeHtml(text)}</p>`
  );
}

function renderProblemExamples(problem) {
  const sectionEl = document.getElementById("problem-examples-section");
  const listEl = document.getElementById("problem-examples-list");
  if (!sectionEl || !listEl) return;

  const cases = Array.isArray(problem?.test_cases)
    ? problem.test_cases.slice(0, 3)
    : [];

  if (cases.length === 0) {
    sectionEl.classList.add("hidden");
    listEl.innerHTML = "";
    return;
  }

  sectionEl.classList.remove("hidden");
  listEl.innerHTML = cases
    .map((tc, idx) => {
      const rawIn = String(tc?.input ?? "")
        .replace(/\r\n/g, "\n")
        .trim();
      const rawOut = String(
        tc?.expected_output ?? tc?.output ?? tc?.expected ?? "",
      )
        .replace(/\r\n/g, "\n")
        .trim();
      const displayIn = rawIn
        ? escapeHtml(rawIn)
        : '<span class="text-zinc-500 italic">(empty)</span>';
      const displayOut = rawOut
        ? escapeHtml(rawOut)
        : '<span class="text-zinc-500 italic">(empty)</span>';

      return `
        <div class="rounded-lg bg-[#0d1118] border border-white/[0.07] border-l-2 border-l-emerald-500/60 p-2.5 space-y-1">
          <div class="flex items-center justify-between gap-2">
            <span class="text-xs font-semibold text-zinc-200">Example ${idx + 1}</span>
            <button
              type="button"
              onclick="useExampleTestCase(${idx})"
              class="text-[11px] font-medium text-emerald-400 hover:text-emerald-300 hover:underline cursor-pointer"
              title="Load Example ${idx + 1} into Testcase input"
            >
              Use Input
            </button>
          </div>
          <div class="font-mono text-xs space-y-1 leading-snug">
            <div class="flex items-start gap-2">
              <span class="text-zinc-500 font-semibold shrink-0 select-none">Input:</span>
              <pre class="text-zinc-200 whitespace-pre-wrap break-all m-0">${displayIn}</pre>
            </div>
            <div class="flex items-start gap-2">
              <span class="text-zinc-500 font-semibold shrink-0 select-none">Output:</span>
              <pre class="text-emerald-300 whitespace-pre-wrap break-all m-0">${displayOut}</pre>
            </div>
          </div>
        </div>
      `;
    })
    .join("");
}

window.useExampleTestCase = function (idx) {
  const cases = Array.isArray(currentProblem?.test_cases)
    ? currentProblem.test_cases
    : [];
  const tc = cases[idx];
  if (!tc) return;
  const stdinEl = document.getElementById("custom-stdin");
  if (stdinEl) {
    stdinEl.value = String(tc.input ?? "");
    updateStdinBadge();
    clearStaleEmptyTestcaseMessage();
  }
  if (typeof switchTrayTab === "function") switchTrayTab("testcase");
};

// --- 6. PROBLEM LIFECYCLE (STATELESS RENDERER) ---
function renderProblem(problem, customConsoleMsg = null) {
  if (!problem) return;

  window.hideSolveComplexityPop?.(true);
  activeLangRequestSeq += 1;
  setLanguageStatusPill("");
  if (!problem.starterCode || typeof problem.starterCode !== "object") {
    problem.starterCode = {};
  }
  const initLang = String(problem.language || "python").toLowerCase();
  if (problem.buggy_code && !problem.starterCode[initLang]) {
    problem.starterCode[initLang] = stripCodeComments(
      problem.buggy_code,
      initLang,
    );
  }

  currentProblem = problem;
  window.currentProblem = problem;
  if (typeof window.loadWorkspaceNotesForProblem === "function") {
    window.loadWorkspaceNotesForProblem(problem);
  }
  hideCopyDiffButton();

  // Persist active session for problem-directory.html & update browser URL
  saveLastActiveProblem(problem);
  if (Number(problem.id) < 100000) {
    syncProblemUrl(problem.id);
  }

  const isLocked = Boolean(problem.locked);
  const problemIdEl = document.getElementById("problem-id");
  if (problemIdEl) problemIdEl.textContent = `${problem.id}`;
  document.getElementById("problem-title").textContent =
    `${problem.id}. ${problem.title}`;
  updateProblemSolvedBadge(problem);
  renderProblemSequence();
  document.getElementById("problem-desc").innerHTML = isLocked
    ? '<span class="text-amber-300/90">Start your timed interview session to reveal the challenge prompt, source code, and test cases.</span>'
    : formatProblemDescriptionHtml(problem.description);
  if (isLocked) {
    const exSection = document.getElementById("problem-examples-section");
    if (exSection) exSection.classList.add("hidden");
  } else {
    renderProblemExamples(problem);
  }
  document.getElementById("problem-category").textContent =
    problem.category || "General";

  const aiUnrankedBadge = document.getElementById("ai-unranked-badge");
  if (aiUnrankedBadge) {
    const isAiUnranked = Boolean(
      problem.is_ai_problem ||
      problem.unranked ||
      Number(problem.id) >= 100000,
    );
    aiUnrankedBadge.classList.toggle("hidden", !isAiUnranked);
  }

  const sectorEl = document.getElementById("problem-sector");
  if (sectorEl) {
    const showSector = Boolean(
      problem.sector &&
      problem.sector.toLowerCase() !==
        String(problem.category || "").toLowerCase(),
    );
    sectorEl.textContent = problem.sector || "";
    sectorEl.classList.toggle("hidden", !showSector);
  }
  const bugCatEl = document.getElementById("problem-bug-category");
  if (bugCatEl) {
    bugCatEl.textContent = problem.bug_category || "";
    bugCatEl.classList.toggle("hidden", !problem.bug_category);
  }
  const rwPostPanel = document.getElementById("real-world-post-solve-panel");
  if (rwPostPanel) rwPostPanel.classList.add("hidden");
  const rwRootWrap = document.getElementById("rw-root-cause-wrap");
  if (rwRootWrap) rwRootWrap.classList.add("hidden");
  const rwFollowWrap = document.getElementById("rw-followup-wrap");
  if (rwFollowWrap) rwFollowWrap.classList.add("hidden");

  const tagsContainer = document.getElementById("problem-tags");
  const tagsList = Array.isArray(problem.tags) ? problem.tags : [];
  tagsContainer.innerHTML = tagsList
    .map((tag) => {
      const cleanTag = String(tag).replace(/^#+/, "").trim();
      return `<span class="text-[11px] font-medium px-2 py-0.5 rounded bg-white/[0.04] text-zinc-400 border border-white/[0.08]">${escapeHtml(cleanTag)}</span>`;
    })
    .join("");

  const tcCount =
    problem.test_count ??
    (Array.isArray(problem.test_cases) ? problem.test_cases.length : 0);
  document.getElementById("test-case-count").textContent =
    `${tcCount} Test Assertion${tcCount === 1 ? "" : "s"}`;

  const diffBadge = document.getElementById("problem-difficulty");
  const diffMeta = getWorkspaceDifficultyMeta(problem.difficulty);
  diffBadge.textContent = diffMeta.label;
  diffBadge.className = diffMeta.badgeClass;

  const statusTag = document.getElementById("status-tag");
  if (statusTag) {
    statusTag.textContent = "Idle";
    statusTag.className =
      "text-[10px] font-mono bg-surface-border text-gray-300 px-1.5 py-0.2 rounded";
  }
  document.getElementById("console-output").textContent =
    customConsoleMsg ||
    "Click inside the code editor to start timing and solve the bug. Use ▶ Test Run anytime without risking your streak.";

  const stdinEl = document.getElementById("custom-stdin");
  if (stdinEl) {
    stdinEl.value = "";
    updateStdinBadge();
  }

  const targetLang = (problem.language || "python").toLowerCase();
  currentLanguage = targetLang;
  const langSelect = document.getElementById("language-select");
  if (langSelect && FILE_NAMES[targetLang]) {
    langSelect.value = targetLang;
  }
  window.syncLanguageDropdownUI?.(targetLang);
  resetTimer();
  updateInterviewLockUI(problem);

  if (isLocked) {
    const status = document.getElementById("timer-status");
    if (status) {
      status.textContent = "Locked";
      status.className = "text-[11px] font-normal text-amber-400";
    }
  } else {
    loadStarterCodeForLanguage(targetLang);
    if (window.activeWorkspaceMode === "interview") {
      startOrResumeInterviewSession(problem);
    }
  }
  lastSolveDurationSeconds = null;
  lastPatchLinesChanged = null;
  currentProblemSolved = isProblemCurrentlySolved(problem);
  canAnalyzeCurrentPatch = false;
  lastPassingPatchCode = "";
  updateSharePatchButtonState();
  updateAnalyzePatchButtonState();
  updateDailyBugBadge();
  resetCopyChallengeLinkButton(problem);
}

async function loadNewProblem() {
  const coldBanner = window.scheduleColdStartBanner?.("Waking up debugging sandbox...", 3000);
  const slowLoadTimer = setTimeout(() => {
    const titleEl = document.getElementById("problem-title");
    if (titleEl && titleEl.textContent.includes("Fetching")) {
      titleEl.textContent = "Waking up backend sandbox...";
    }
  }, 3000);
  try {
    resetTimer();
    hideCopyDiffButton();
    document.getElementById("problem-title").textContent =
      "Fetching next bug hunt...";
    document.getElementById("console-output").textContent =
      "Click inside the code editor to start timing and solve the bug. Use ▶ Test Run anytime without risking your streak.";

    const params = new URLSearchParams();
    params.set("mode", getWorkspaceMode());
    if (selectedCategory && selectedCategory !== "All") {
      params.set("category", selectedCategory);
    }
    if (selectedDifficulty && selectedDifficulty !== "All") {
      params.set("difficulty", selectedDifficulty);
    }
    if (currentProblem?.id) {
      params.set("exclude_id", currentProblem.id);
    }

    const res = await fetch(`${API}/get-problem?${params.toString()}`, {
      headers: getOptionalAuthHeaders(),
    });

    if (res.status === 404) {
      document.getElementById("problem-title").textContent =
        "No challenges match this filter";
      document.getElementById("problem-desc").textContent =
        `No ${selectedDifficulty !== "All" ? selectedDifficulty : ""} challenges found in "${selectedCategory}". Switch difficulty to "All Levels" or select another category.`;
      document.getElementById("problem-tags").innerHTML = "";
      return;
    }

    const problem = await parseJsonResponse(res);
    renderProblem(problem);
    renderProblemSequence();
  } catch (err) {
    console.warn("Backend load failed, falling back to local PROBLEMS:", err);
    const candidate =
      PROBLEMS.find((p) => p.id !== currentProblem?.id) || PROBLEMS[0];
    if (candidate) {
      renderProblem(candidate);
      renderProblemSequence();
      return;
    }
    document.getElementById("problem-title").textContent =
      "Failed to load challenge";
    document.getElementById("problem-desc").textContent =
      "Make sure your FastAPI backend is running on port 8000.";
    console.error(err);
  } finally {
    clearTimeout(slowLoadTimer);
    coldBanner?.cancel();
  }
}

// --- 7. SAFE TEST RUN (SAMPLE #1 ASSERTION CHECK + CUSTOM STDIN, ZERO STREAK PENALTY) ---
function setSandboxStatusTag(text, className) {
  const statusTag = document.getElementById("status-tag");
  if (!statusTag) return;
  statusTag.textContent = text;
  if (className) statusTag.className = className;
}

function scheduleSandboxSlowNotice(consoleEl) {
  return setTimeout(() => {
    if (isExecutionBusy) {
      setSandboxStatusTag(
        "Running...",
        "text-[10px] font-mono bg-amber-500/15 text-amber-400 px-1.5 py-0.2 rounded",
      );
      if (consoleEl) {
        consoleEl.textContent = "⏳ Compiling & running on remote sandbox...";
      }
    }
  }, 5000);
}

async function readSandboxBusyError(res) {
  if (
    !res ||
    (res.status !== 503 && res.status !== 502 && res.status !== 504)
  ) {
    return null;
  }
  let payload = null;
  try {
    payload = await res.clone().json();
  } catch (_) {
    payload = null;
  }
  return {
    error: payload?.error || "sandbox_busy",
    message:
      payload?.message ||
      payload?.detail ||
      "Sandbox is temporarily busy — click Run again in a few seconds.",
  };
}

function showSandboxBusyMessage(
  consoleEl,
  actionLabel = "Run",
  customMessage = "",
) {
  setSandboxStatusTag(
    "Sandbox Busy",
    "text-[10px] font-mono bg-amber-500/15 text-amber-400 px-1.5 py-0.2 rounded",
  );
  if (consoleEl) {
    consoleEl.textContent =
      customMessage ||
      `⏳ Sandbox is temporarily busy — click ${actionLabel} again in a few seconds.`;
  }
}

async function readRateLimitError(res, fallbackMsg) {
  if (!res || res.status !== 429) return null;
  let payload = null;
  try {
    payload = await res.clone().json();
  } catch (_) {
    payload = null;
  }
  const rawRetry = res.headers?.get("Retry-After");
  const parsedRetry = rawRetry ? Number.parseFloat(rawRetry) : NaN;
  const retryAfterSec =
    Number.isFinite(parsedRetry) && parsedRetry > 0
      ? Math.min(60, Math.ceil(parsedRetry))
      : null;
  return {
    message:
      payload?.detail ||
      payload?.message ||
      fallbackMsg ||
      "Please wait a moment before trying again.",
    retryAfterSec,
  };
}

function showRateLimitNotice(consoleEl, message) {
  setSandboxStatusTag(
    "Cooldown",
    "text-[10px] font-mono bg-amber-500/15 text-amber-400 px-1.5 py-0.2 rounded",
  );
  if (consoleEl) {
    consoleEl.textContent = `⏳ ${message}`;
  }
}

function isTransientNetworkError(err) {
  if (!err) return false;
  if (err.name === "TypeError" || err.name === "AbortError") return true;
  const msg = String(err.message || "").toLowerCase();
  return (
    msg.includes("failed to fetch") ||
    msg.includes("networkerror") ||
    msg.includes("network error") ||
    msg.includes("load failed") ||
    msg.includes("temporarily unavailable") ||
    msg.includes("temporarily busy") ||
    msg.includes("http 502") ||
    msg.includes("http 503") ||
    msg.includes("http 504")
  );
}

async function runTestCode() {
  if (!currentProblem || currentProblem.locked || !monacoEditor || isExecutionBusy) return;
  flushEditorDraftNow();

  const now = Date.now();
  if (now < testRunCooldownUntil) return;

  const stdinEl = document.getElementById("custom-stdin");
  const sampleTc = getSampleTestCase();
  const sampleInput = sampleTc ? String(sampleTc.input ?? "") : "";
  const stdinVal = stdinEl ? stdinEl.value : sampleInput;
  const consoleEl = document.getElementById("console-output");

  if (stdinVal.trim() === "") {
    hideCopyDiffButton();
    document.getElementById("console-action-bar")?.classList.add("hidden");
    setSandboxStatusTag(
      "Empty Testcase",
      "text-[10px] font-mono bg-amber-500/15 text-amber-400 px-1.5 py-0.2 rounded",
    );
    if (consoleEl) {
      consoleEl.innerHTML =
        '<strong class="font-semibold text-rose-400">Testcase is empty.</strong>\n' +
        '<span class="block text-xs text-zinc-400 mt-1">Enter custom input or click "Use Sample" to load Example 1.</span>';
    }
    if (typeof window.switchTrayTab === "function") {
      window.switchTrayTab("output");
    }
    return;
  }

  const prefs =
    JSON.parse(localStorage.getItem("lintiq_editor_prefs_v1") || "null") || {};
  const timerStatusText = (
    document.getElementById("timer-status")?.textContent || ""
  ).toUpperCase();
  if (
    prefs.autoTimer !== false &&
    !timerRunning &&
    !timerStatusText.includes("SOLVED")
  ) {
    startTimer();
  }

  const userCode = monacoEditor.getValue();
  const sampleMatch = findMatchingSampleTestCase(stdinVal);
  const matchedSampleTc = sampleMatch ? sampleMatch.testCase : null;
  const isSampleMode = Boolean(sampleMatch);
  const modeLabel = sampleMatch ? `Sample #${sampleMatch.index}` : "Custom";

  const testBtn = document.getElementById("btn-test-run");
  const submitBtn = document.getElementById("btn-submit");

  isExecutionBusy = true;
  testRunCooldownUntil = now + 1500;
  hideCopyDiffButton();
  document.getElementById("console-action-bar")?.classList.add("hidden");

  if (testBtn) {
    testBtn.disabled = true;
    testBtn.textContent = "Running...";
  }
  if (submitBtn) submitBtn.disabled = true;

  setSandboxStatusTag(
    "Testing...",
    "text-[10px] font-mono bg-sky-500/15 text-sky-400 px-1.5 py-0.2 rounded",
  );
  if (consoleEl) {
    consoleEl.textContent = "Running test case...";
  }

  const slowRunTimer = scheduleSandboxSlowNotice(consoleEl);

  if (typeof window.trackEvent === "function") {
    window.trackEvent("test_run_clicked", {
      language: currentLanguage || currentProblem.language || "python",
      problem_id: currentProblem.id,
      mode: getWorkspaceMode(),
    });
  }

  try {
    const runHeaders = { "Content-Type": "application/json" };
    if (currentSession?.access_token) {
      runHeaders["Authorization"] = `Bearer ${currentSession.access_token}`;
    }
    const res = await fetch(`${API}/run-code`, {
      method: "POST",
      headers: runHeaders,
      body: JSON.stringify({
        problem_id: currentProblem.id,
        user_code: userCode,
        stdin: stdinVal,
        language: currentLanguage || currentProblem.language || "python",
        mode: getWorkspaceMode(),
      }),
    });

    const rateLimitPayload = await readRateLimitError(
      res,
      "Please wait a moment before running another test.",
    );
    if (rateLimitPayload) {
      if (rateLimitPayload.retryAfterSec) {
        testRunCooldownUntil = Math.max(
          testRunCooldownUntil,
          Date.now() + rateLimitPayload.retryAfterSec * 1000,
        );
      }
      showRateLimitNotice(consoleEl, rateLimitPayload.message);
      return;
    }

    const busyPayload = await readSandboxBusyError(res);
    if (busyPayload) {
      showSandboxBusyMessage(consoleEl, "Run", busyPayload.message);
      return;
    }

    const data = await parseJsonResponse(res);
    if (data?.error === "sandbox_busy") {
      showSandboxBusyMessage(consoleEl, "Run", data.message);
      return;
    }

    const msText = data.runtime_ms ? `${data.runtime_ms}ms` : "<1ms";
    const stdoutRaw = String(data.stdout || "")
      .replace(/\r\n?/g, "\n")
      .replace(/\s+$/, "");
    const stderrTrimmed = String(data.stderr || "").trim();

    if (data.ok) {
      if (isSampleMode && matchedSampleTc) {
        const actualNorm = normalizeOutput(data.stdout);
        const expectedNorm = normalizeOutput(matchedSampleTc.expected_output);

        if (actualNorm === expectedNorm) {
          setSandboxStatusTag(
            "Sample Passed",
            "text-[10px] font-mono bg-emerald-500/15 text-emerald-400 px-1.5 py-0.2 rounded",
          );

          const lines = [
            `✓ SAMPLE #${sampleMatch.index} PASSED (⚡ ${msText} | Streak safe)`,
            `Output:\n${actualNorm || "(Empty output)"}`,
          ];
          if (stderrTrimmed) {
            lines.push(`\nSTDERR:\n${stderrTrimmed}`);
          }
          if (data.patch_warning) {
            lines.push(`\n⚠ ${data.patch_warning}`);
          }
          lines.push(
            "\n→ Ready? Click SUBMIT PATCH to grade all hidden assertions.",
          );
          if (consoleEl) consoleEl.textContent = lines.join("\n");
        } else {
          setSandboxStatusTag(
            "Sample Failed",
            "text-[10px] font-mono bg-rose-500/15 text-rose-400 px-1.5 py-0.2 rounded",
          );

          const lines = [
            `SAMPLE #${sampleMatch.index} FAILED (⚡ ${msText} | Streak safe)`,
            `Input:\n${stdinVal || "(Empty)"}`,
            `Expected:\n${expectedNorm || "(Empty)"}`,
            `Your Output:\n${actualNorm || "(No stdout printed)"}`,
          ];
          if (stderrTrimmed) {
            lines.push(`STDERR:\n${stderrTrimmed}`);
          }
          if (data.patch_warning) {
            lines.push(`${data.patch_warning}`);
          }
          if (consoleEl) consoleEl.textContent = lines.join("\n\n");
        }
      } else {
        setSandboxStatusTag(
          "Test Run",
          "text-[10px] font-mono bg-sky-500/15 text-sky-400 px-1.5 py-0.2 rounded",
        );

        const lines = [`▶ TEST RUN (${modeLabel} | ${msText} | Streak safe)`];
        lines.push(stdoutRaw ? stdoutRaw : "(No stdout printed)");
        if (stderrTrimmed) {
          lines.push(`\nSTDERR:\n${stderrTrimmed}`);
        }
        if (data.patch_warning) {
          lines.push(`\n⚠ ${data.patch_warning}`);
        }
        if (consoleEl) {
          consoleEl.textContent = lines.join("\n");
        }
      }
    } else {
      setSandboxStatusTag(
        "Test Error",
        "text-[10px] font-mono bg-rose-500/15 text-rose-400 px-1.5 py-0.2 rounded",
      );

      const errTitle = (data.error_type || "error")
        .replace(/_/g, " ")
        .toUpperCase();
      const lines = [
        `TEST RUN — ${errTitle} (${modeLabel} | ${msText} | Streak safe)`,
      ];
      if (stdoutRaw) {
        lines.push(`STDOUT (before error):\n${stdoutRaw}`);
      }
      if (stderrTrimmed) {
        lines.push(stderrTrimmed);
      }
      if (consoleEl) consoleEl.textContent = lines.join("\n");
    }
  } catch (err) {
    if (isTransientNetworkError(err)) {
      showSandboxBusyMessage(consoleEl, "Run");
    } else {
      setSandboxStatusTag(
        "Test Error",
        "text-[10px] font-mono bg-rose-500/15 text-rose-400 px-1.5 py-0.2 rounded",
      );
      if (consoleEl)
        consoleEl.textContent = `✖ Test Run failed: ${err.message}`;
    }
    console.error(err);
  } finally {
    clearTimeout(slowRunTimer);
    isExecutionBusy = false;
    if (submitBtn) submitBtn.disabled = false;
    const waitLeft = Math.max(0, testRunCooldownUntil - Date.now());
    setTimeout(() => {
      if (testBtn) {
        testBtn.disabled = false;
        testBtn.textContent = "▶ Test Run";
      }
    }, waitLeft);
  }
}

// --- 8. PATCH SUBMISSION & SURGICAL PATCH SCORING ---
async function submitPatch() {
  if (!currentProblem || currentProblem.locked || !monacoEditor || isExecutionBusy || isSubmitting) return;
  flushEditorDraftNow();

  const activeLang = currentLanguage || currentProblem.language || "python";
  const userCode = monacoEditor.getValue();
  flushEditorDraftNow(currentProblem, activeLang, userCode);
  const consoleEl = document.getElementById("console-output");
  const submitBtn = document.getElementById("btn-submit");
  const testBtn = document.getElementById("btn-test-run");

  isSubmitting = true;
  isExecutionBusy = true;
  hideCopyDiffButton();
  document.getElementById("console-action-bar")?.classList.add("hidden");
  document.getElementById("btn-console-signin")?.classList.add("hidden");
  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = "Judging...";
  }
  if (testBtn) testBtn.disabled = true;

  setSandboxStatusTag(
    "Running...",
    "text-[10px] font-mono bg-amber-500/15 text-amber-400 px-1.5 py-0.2 rounded",
  );
  if (consoleEl) {
    consoleEl.textContent = "Grading submission...";
  }

  const slowSubmitTimer = scheduleSandboxSlowNotice(consoleEl);

  const activeSecondsSnapshot = Math.min(
    MAX_SOLVE_TIMER_SECONDS,
    Math.max(0, Math.round(timerSeconds || 0)),
  );
  clearStaleSolveTimerStorage();

  try {
    const res = await wsFetch(
      `${API}/submit-patch`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          problem_id: currentProblem.id,
          user_code: userCode,
          language: activeLang,
          mode: getWorkspaceMode(),
          session_id: activeInterviewSession?.session_id || null,
          active_seconds: activeSecondsSnapshot,
        }),
      },
      { requireAuth: true },
    );

    if (res.status === 401) {
      writeDraftSnapshot(currentProblem, activeLang, userCode);
      savePendingRestoreDraft(currentProblem, activeLang, userCode);
      setSandboxStatusTag(
        "Session Expired",
        "text-[10px] font-mono bg-amber-500/15 text-amber-400 px-1.5 py-0.2 rounded",
      );
      if (consoleEl) {
        consoleEl.textContent =
          "Your session expired. Sign in to submit your patch—your code is saved.";
      }
      document.getElementById("console-action-bar")?.classList.remove("hidden");
      document.getElementById("btn-console-signin")?.classList.remove("hidden");
      if (typeof showToast === "function") {
        showToast(
          "Your session expired. Sign in to submit your patch—your code is saved.",
          "warn",
        );
      }
      if (typeof openAuthModal === "function") {
        openAuthModal(
          "login",
          "Your session expired. Sign in to submit your patch—your code is saved.",
        );
      }
      return;
    }

    clearPendingRestoreDraft();

    const rateLimitPayload = await readRateLimitError(
      res,
      "Please wait a moment before submitting again.",
    );
    if (rateLimitPayload) {
      showRateLimitNotice(consoleEl, rateLimitPayload.message);
      return;
    }

    const busyPayload = await readSandboxBusyError(res);
    if (busyPayload) {
      showSandboxBusyMessage(consoleEl, "Submit Patch", busyPayload.message);
      return;
    }

    const result = await parseJsonResponse(res);
    if (result?.error === "sandbox_busy") {
      showSandboxBusyMessage(consoleEl, "Submit Patch", result.message);
      return;
    }

    if (typeof window.trackEvent === "function") {
      window.trackEvent("patch_submitted", {
        language: currentLanguage || currentProblem.language || "python",
        problem_id: currentProblem.id,
        mode: getWorkspaceMode(),
        passed: Boolean(result?.passed),
      });
    }

    if (result.passed) {
      const rawElapsed =
        typeof result.elapsed_seconds === "number"
          ? result.elapsed_seconds
          : activeSecondsSnapshot;
      const serverElapsed = Math.min(
        MAX_SOLVE_TIMER_SECONDS,
        Math.max(0, Math.round(rawElapsed)),
      );
      const solveDurationSnapshot = serverElapsed;
      stopTimer("Solved", "text-[11px] font-normal text-sky-400", true);
      setSandboxStatusTag(
        "Passed",
        "text-[10px] font-mono bg-emerald-500/15 text-emerald-400 px-1.5 py-0.2 rounded",
      );

      // Mark solved checkmark live in Problem Sequence & Drawer
      const seqItem = problemSequence.find(
        (p) => Number(p.id) === Number(currentProblem.id),
      );
      if (seqItem && !seqItem.solved) {
        seqItem.solved = true;
        renderProblemSequence();
        renderDrawerRows(getFilteredDrawerList());
      }

      const pm = result.patch_metrics || null;
      const starterForDiff = getProblemCode(
        currentProblem,
        currentLanguage || currentProblem.language || "python",
      );
      const pmDiffCount = pm
        ? (pm.lines_added || 0) + (pm.lines_removed || 0)
        : 0;
      lastPatchLinesChanged = Math.max(
        1,
        pmDiffCount || computeSimpleLineDiffCount(starterForDiff, userCode),
      );
      lastSolveDurationSeconds =
        solveDurationSnapshot > 0 ? solveDurationSnapshot : null;
      currentProblemSolved = true;
      currentProblem.solved = true;
      canAnalyzeCurrentPatch = true;
      lastPassingPatchCode = userCode;
      updateProblemSolvedBadge(currentProblem);
      updateSharePatchButtonState();
      updateAnalyzePatchButtonState();
      const activeModeForSolved = getWorkspaceMode();
      const isAiUnrankedPass = Boolean(
        result.unranked ||
        result.is_ai_problem ||
        Number(currentProblem.id) >= 100000,
      );
      const grade = pm ? pm.grade : "Refactor";
      const runtimeMs = pm?.runtime_ms ?? result.runtime_ms ?? 0;
      const pointsEarned = Number(
        result.xp_awarded ?? result.profile?.points_earned ?? 0,
      );

      if (isAiUnrankedPass) {
        if (result.profile) {
          streak = Number(
            result.profile.current_streak ?? result.profile.streak ?? streak ?? 0,
          );
          const { todayStr } =
            typeof getIstDateKeys === "function"
              ? getIstDateKeys()
              : { todayStr: "" };
          if (result.profile.last_streak_date || todayStr) {
            localStorage.setItem(
              "lintiq_last_streak_date",
              String(result.profile.last_streak_date || todayStr),
            );
          }
          if (result.profile.max_streak !== undefined) {
            localStorage.setItem(
              "lintiq_max_streak",
              String(result.profile.max_streak),
            );
          }
          if (typeof updateHeaderStats === "function") {
            updateHeaderStats();
          }
        }
        consoleEl.textContent = `✓ Passed · Streak & Heatmap Updated (Unranked AI Mode — 0 XP)\n${result.message || ""}`;
      } else {
        const solvedPidNum = Number(currentProblem.id);
        if (Number.isFinite(solvedPidNum)) {
          cloudSolvedIdsByMode[activeModeForSolved]?.add(solvedPidNum);
          const seqEntry = Array.isArray(problemSequence)
            ? problemSequence.find((p) => Number(p.id) === solvedPidNum)
            : null;
          if (seqEntry) seqEntry.solved = true;
          renderDrawerRows(getFilteredDrawerList());
          renderProblemSequence();
        }

        const solvedMap = getSolvedMap();
        const pidKey = String(currentProblem.id);
        const prevRecord = solvedMap[pidKey];

        const solveNote =
          result.already_solved || result.profile?.already_solved
            ? " (Already solved — 0 duplicate XP)"
            : "";

        if (result.profile) {
          streak = Number(
            result.profile.current_streak ?? result.profile.streak ?? 0,
          );
          score = Number(
            result.profile.total_xp ?? result.profile.score ?? score ?? 0,
          );
          solves = Number(
            result.profile.total_solved ?? result.profile.solves ?? solves ?? 0,
          );
          const { todayStr } =
            typeof getIstDateKeys === "function"
              ? getIstDateKeys()
              : { todayStr: "" };
          if (result.profile.last_streak_date || todayStr) {
            localStorage.setItem(
              "lintiq_last_streak_date",
              String(result.profile.last_streak_date || todayStr),
            );
          }
          if (result.profile.max_streak !== undefined) {
            localStorage.setItem(
              "lintiq_max_streak",
              String(result.profile.max_streak),
            );
          }
          solvedMap[pidKey] = {
            bestPoints: Math.max(prevRecord?.bestPoints || 0, pointsEarned),
            bestGrade: grade,
          };
          saveSolvedMap(solvedMap);
        }

        const hasDailyBonus =
          Number(result.xp_multiplier || 1) === 2 || Boolean(result.daily_bonus);
        const dailyBonusNote = hasDailyBonus ? " | 2x Daily XP Applied!" : "";
        if (hasDailyBonus && dailyChallengeDateUtc) {
          try {
            localStorage.setItem(
              `lintiq_daily_done_${getWorkspaceMode()}_${dailyChallengeDateUtc}`,
              String(currentProblem.id),
            );
          } catch (_) {}
        }

        const formattedElapsed = formatShareDuration(serverElapsed);
        if (pm) {
          const icon = getGradeIcon(pm.grade);
          const multLabel = pm.multiplier > 1 ? ` (${pm.multiplier}x)` : "";
          const summaryLine = `✓ PASSED | ${icon} ${pm.grade} Patch (+${pm.lines_added} -${pm.lines_removed} lines) | ⚡ ${pm.runtime_ms}ms | +${pointsEarned} pts${multLabel}${solveNote}${dailyBonusNote}`;
          consoleEl.textContent = `${summaryLine}\nCleared in ${formattedElapsed} — ${result.message || ""}`;

          lastDiffCardText = buildDiffCardMarkdown(
            currentProblem,
            pm,
            pointsEarned,
            serverElapsed,
          );
          const copyBtn = ensureCopyDiffButton();
          if (copyBtn) {
            copyBtn.classList.remove("hidden");
          }
        } else {
          consoleEl.textContent = `Cleared in ${formattedElapsed}! (+${pointsEarned} Points${solveNote}${dailyBonusNote})\n${result.message || ""}`;
        }

        if (hasDailyBonus && typeof showToast === "function") {
          showToast("2x Daily XP Applied!", "success");
        }
      }

      const rwPostPanel = document.getElementById(
        "real-world-post-solve-panel",
      );
      if (rwPostPanel && (result.root_cause || result.followup_question)) {
        const rwRootWrap = document.getElementById("rw-root-cause-wrap");
        const rwRootText = document.getElementById("rw-root-cause-text");
        const rwFollowWrap = document.getElementById("rw-followup-wrap");
        const rwFollowText = document.getElementById("rw-followup-text");
        if (rwRootWrap && rwRootText && result.root_cause) {
          rwRootText.textContent = result.root_cause;
          rwRootWrap.classList.remove("hidden");
        }
        if (rwFollowWrap && rwFollowText && result.followup_question) {
          rwFollowText.textContent = result.followup_question;
          rwFollowWrap.classList.remove("hidden");
        }
        rwPostPanel.classList.remove("hidden");
      }

      updateMetrics(false);
      recordLintIQSolve(serverElapsed, true, runtimeMs);
      if (typeof window.syncSettingsModalAuth === "function") {
        window.syncSettingsModalAuth();
      }
      window.showSolveComplexityPop?.({
        code: userCode,
        language: currentLanguage || currentProblem?.language || "python",
        runtimeMs,
        grade,
        pointsEarned,
        solveSeconds: serverElapsed,
        problem: currentProblem,
      });
    } else if (
      result.status === "timed_out" ||
      result.rejected_reason === "timed_out"
    ) {
      stopTimer("Time Expired", "text-[11px] font-semibold text-rose-400");
      setSandboxStatusTag(
        "Time Expired",
        "text-[10px] font-mono bg-rose-500/15 text-rose-400 px-1.5 py-0.2 rounded",
      );
      if (consoleEl) {
        consoleEl.textContent = `Time Expired (0 XP awarded)\n${result.message || "Your server interview time limit has elapsed."}`;
      }
      if (typeof showToast === "function") {
        showToast("Time Expired — submission rejected.", "warn");
      }
    } else {
      const isRewriteRejection =
        result.rejected_reason === "rewrite_detected" ||
        String(result.message || "").startsWith("Rewrite detected");
      setSandboxStatusTag(
        isRewriteRejection ? "Rewrite Rejected" : "Failed",
        "text-[10px] font-mono bg-rose-500/15 text-rose-400 px-1.5 py-0.2 rounded",
      );
      if (isRewriteRejection) {
        if (consoleEl)
          consoleEl.textContent =
            result.message ||
            "Rewrite detected. LeeIQ requires patching the existing buggy code rather than rewriting from scratch.";
        document
          .getElementById("console-action-bar")
          ?.classList.remove("hidden");
      } else {
        if (consoleEl)
          consoleEl.textContent = `Patch Failed:\n${result.message || "Logic or assertion error."}`;
      }
      updateMetrics(false);
      recordLintIQSolve(timerSeconds, false);
    }
  } catch (err) {
    if (isTransientNetworkError(err)) {
      showSandboxBusyMessage(consoleEl, "Submit Patch");
    } else {
      setSandboxStatusTag(
        "Error",
        "text-[10px] font-mono bg-rose-500/15 text-rose-400 px-1.5 py-0.2 rounded",
      );
      if (consoleEl)
        consoleEl.textContent = `Failed to communicate with test runner: ${err.message}`;
    }
    console.error(err);
  } finally {
    clearTimeout(slowSubmitTimer);
    isSubmitting = false;
    isExecutionBusy = false;
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = "Submit Patch";
    }
    if (testBtn) testBtn.disabled = false;
  }
}

// --- 10. PARALLEL BOOTSTRAP, MONACO INITIALIZATION & DEEP-LINK ROUTING ---
(function bootstrapWorkspace() {
  if (window.__lintiqRedirectingToMode) return;

  clearStaleSolveTimerStorage();
  const handleWorkspaceExitPause = () => {
    flushEditorDraftNow();
    pauseTimer("visibility", "Paused");
  };
  window.addEventListener("beforeunload", handleWorkspaceExitPause);
  window.addEventListener("pagehide", handleWorkspaceExitPause);
  window.addEventListener("focus", () => markTimerActivity(true));
  document.addEventListener("visibilitychange", () => {
    if (document.hidden || document.visibilityState === "hidden") {
      flushEditorDraftNow();
      pauseTimer("visibility", "Paused");
    } else if (
      timerPaused &&
      timerPauseReason === "visibility" &&
      currentProblem &&
      !currentProblem.locked &&
      !currentProblemSolved
    ) {
      markTimerActivity(false);
      let prefs = {};
      try {
        prefs =
          JSON.parse(localStorage.getItem("lintiq_editor_prefs_v1") || "null") ||
          {};
      } catch (_) {}
      if (prefs.autoTimer !== false) {
        startTimer();
      }
    }
  });
  document.addEventListener("keydown", () => markTimerActivity(true));
  document.addEventListener("pointerdown", () => markTimerActivity(true));

  const urlParams = new URLSearchParams(window.location.search);
  getWorkspaceMode();

  const rawId = urlParams.get("id") || urlParams.get("problem") || "";
  const parsedRequestedId = /^\d+$/.test(rawId.trim())
    ? parseInt(rawId.trim(), 10)
    : NaN;
  const requestedAi = urlParams.get("ai") === "1";
  let pendingDraftProblemId = null;
  try {
    const rawPending = localStorage.getItem(PENDING_RESTORE_DRAFT_KEY);
    if (rawPending) {
      const parsedPending = JSON.parse(rawPending);
      if (
        parsedPending &&
        Number.isFinite(Number(parsedPending.problemId)) &&
        String(parsedPending.mode || "practice") === getWorkspaceMode()
      ) {
        pendingDraftProblemId = Number(parsedPending.problemId);
      }
    }
  } catch (_) {}
  const resumeProblemId =
    !requestedAi && !Number.isFinite(parsedRequestedId)
      ? Number.isFinite(pendingDraftProblemId)
        ? pendingDraftProblemId
        : getSavedLastActiveProblemId()
      : null;
  const requestedId = Number.isFinite(parsedRequestedId)
    ? parsedRequestedId
    : Number.isFinite(resumeProblemId)
      ? resumeProblemId
      : NaN;
  const allowedCats = new Set(
    Array.from(document.querySelectorAll(".cat-pill"))
      .map((b) => b.getAttribute("data-cat"))
      .filter(Boolean),
  );
  const rawCat = (urlParams.get("category") || "").trim();
  const requestedCat = allowedCats.has(rawCat) ? rawCat : "";
  const allowedDiffs = new Set(["Very Easy", "Easy", "Medium", "Hard"]);
  const rawDiff = (urlParams.get("difficulty") || "").trim();
  const requestedDiff = allowedDiffs.has(rawDiff) ? rawDiff : "";

  if (requestedCat) {
    selectedCategory = requestedCat;
    document.querySelectorAll(".cat-pill").forEach((btn) => {
      if (btn.getAttribute("data-cat") === requestedCat) {
        btn.className =
          "cat-pill px-2.5 py-1 rounded-full text-[11px] font-semibold transition bg-emerald-500 text-black shadow-sm whitespace-nowrap shrink-0 cursor-pointer";
      } else {
        btn.className =
          "cat-pill px-2.5 py-1 rounded-full text-[11px] font-medium transition bg-surface-container border border-surface-border text-gray-300 hover:text-white whitespace-nowrap shrink-0 cursor-pointer";
      }
    });
  }
  if (requestedDiff) {
    selectedDifficulty = requestedDiff;
    const diffEl = document.getElementById("difficulty-select");
    if (diffEl) diffEl.value = requestedDiff;
  }

  // Kick off independent data fetches and Monaco bundle download immediately in parallel
  const bootColdBanner = window.scheduleColdStartBanner?.("Waking up debugging sandbox...", 3000);
  const authPromise = initAuth();
  const seqPromise = fetchProblemSequence(selectedCategory, selectedDifficulty, false);
  const directLoadPromise = !requestedAi && Number.isFinite(requestedId)
    ? loadProblemByIdDirect(requestedId)
    : null;

  updateMetrics(false);
  initCategoryCounts();
  loadDailyChallengeInfo();

  if (typeof require !== "function") {
    if (typeof captureFrontendError === "function") {
      captureFrontendError(
        new Error("Monaco AMD loader (require) is unavailable"),
        { component: "monaco", stage: "amd_missing" },
      );
    }
  } else {
    require.config({
      paths: {
        vs: "https://cdnjs.cloudflare.com/ajax/libs/monaco-editor/0.44.0/min/vs",
      },
    });
    require(["vs/editor/editor.main"], function () {
      if (window.__lintiqRedirectingToMode) return;
      const savedPrefs =
        JSON.parse(localStorage.getItem("lintiq_editor_prefs_v1") || "null") ||
        {};

      try {
        if (monaco.languages && monaco.languages.typescript) {
          const tsLang = monaco.languages.typescript;
          const tsOpts = {
            target: tsLang.ScriptTarget.ES2022,
            module: tsLang.ModuleKind.CommonJS,
            moduleResolution: tsLang.ModuleResolutionKind.NodeJs,
            allowNonTsExtensions: true,
            allowJs: true,
            esModuleInterop: true,
            noEmit: true,
          };
          tsLang.typescriptDefaults.setCompilerOptions(tsOpts);
          tsLang.javascriptDefaults.setCompilerOptions(tsOpts);
          tsLang.typescriptDefaults.setDiagnosticsOptions({
            noSemanticValidation: true,
            noSyntaxValidation: false,
          });
          tsLang.javascriptDefaults.setDiagnosticsOptions({
            noSemanticValidation: true,
            noSyntaxValidation: false,
          });
        }
        const editorFontSize = savedPrefs.fontSize || 13;
        monacoEditor = monaco.editor.create(
          document.getElementById("editor-container"),
          {
            value: "# Loading challenge code...",
            language: "python",
            theme: document.documentElement.classList.contains("lintiq-day")
              ? "vs"
              : "vs-dark",
            fontSize: editorFontSize,
            lineHeight: Math.round(editorFontSize * 1.46),
            tabSize: savedPrefs.tabSize || 4,
            insertSpaces: true,
            minimap: { enabled: Boolean(savedPrefs.minimap) },
            wordWrap: savedPrefs.wordWrap || "off",
            automaticLayout: true,
            scrollBeyondLastLine: false,
            overviewRulerLanes: 0,
            hideCursorInOverviewRuler: true,
            scrollbar: {
              vertical: "hidden",
              horizontal: "auto",
              verticalScrollbarSize: 0,
              useShadows: false,
            },
            padding: { top: 8, bottom: 8 },
          },
        );
      } catch (err) {
        if (typeof captureFrontendError === "function") {
          captureFrontendError(err, { component: "monaco", stage: "create" });
        }
        return;
      }

      window.editor = monacoEditor;
      window.monacoEditor = monacoEditor;

      monacoEditor.addCommand(
        monaco.KeyMod.CtrlCmd | monaco.KeyCode.Enter,
        () => {
          if (isExecutionBusy || isSubmitting || currentProblem?.locked) return;
          if (typeof switchTrayTab === "function") switchTrayTab("output");
          submitPatch();
        },
      );
      monacoEditor.addCommand(
        monaco.KeyMod.CtrlCmd | monaco.KeyCode.Quote,
        () => {
          if (isExecutionBusy || currentProblem?.locked) return;
          if (typeof switchTrayTab === "function") switchTrayTab("output");
          runTestCode();
        },
      );

      monacoEditor.onDidFocusEditorText(() => {
        if (currentProblem?.locked) return;
        markTimerActivity(false);
        const prefs =
          JSON.parse(localStorage.getItem("lintiq_editor_prefs_v1") || "null") ||
          {};
        if (prefs.autoTimer !== false && !timerRunning && !currentProblemSolved && currentProblem) {
          startTimer();
        }
      });

      monacoEditor.onDidChangeModelContent(() => {
        if (currentProblem?.locked) return;
        updatePatchBudgetBadge();
        if (!isInjectingCode && currentProblem) {
          saveEditorDraftDebounced();
          markTimerActivity(false);
        }
        const prefs =
          JSON.parse(localStorage.getItem("lintiq_editor_prefs_v1") || "null") ||
          {};
        if (
          prefs.autoTimer !== false &&
          !isInjectingCode &&
          !timerRunning &&
          !currentProblemSolved &&
          currentProblem
        ) {
          startTimer();
        }
      });

      const stdinEl = document.getElementById("custom-stdin");
      if (stdinEl) {
        stdinEl.addEventListener("input", updateStdinBadge);
      }

      // If problem payload already arrived in parallel before Monaco loaded, hydrate editor now
      if (currentProblem) {
        if (currentProblem.locked) {
          updateInterviewLockUI(currentProblem);
        } else {
          loadStarterCodeForLanguage(
            currentLanguage || currentProblem.language || "python",
          );
        }
      }
    }, function (err) {
      if (typeof captureFrontendError === "function") {
        captureFrontendError(err || new Error("Failed to load Monaco editor"), {
          component: "monaco",
          stage: "load",
        });
      }
    });
  }

  Promise.allSettled([authPromise, seqPromise, directLoadPromise].filter(Boolean))
    .then(async ([authOutcome]) => {
      const authUser =
        authOutcome?.status === "fulfilled" ? authOutcome.value?.user : null;
      if (authUser) {
        syncUserProfileWithCloud(authUser);
      } else {
        streak = 0;
        score = 0;
        solves = 0;
        updateMetrics(false);
      }

      supabaseClient.auth.onAuthStateChange((_event, session) => {
        if (session?.user) {
          syncUserProfileWithCloud(session.user);
          document.getElementById("btn-console-signin")?.classList.add("hidden");
          if (
            getWorkspaceMode() === "interview" &&
            currentProblem &&
            currentProblem.locked &&
            pendingInterviewUnlockProblemId === Number(currentProblem.id)
          ) {
            unlockTimedInterview();
          } else if (
            getWorkspaceMode() === "interview" &&
            currentProblem &&
            currentProblem.locked &&
            !activeInterviewSession
          ) {
            loadProblemByIdDirect(currentProblem.id);
          }
        } else {
          streak = 0;
          score = 0;
          solves = 0;
          for (const m of ["practice", "interview", "real_world"]) {
            cloudSolvedIdsByMode[m] = new Set();
          }
          updateMetrics(false);
          if (typeof renderProblemSequence === "function") {
            renderProblemSequence();
          }
        }
      });

      if (requestedAi) {
        await generateAIChallenge({ fallbackOnError: true });
        return;
      }

      if (Number.isFinite(requestedId)) {
        const matchIdx = problemSequence.findIndex(
          (p) => Number(p.id) === requestedId,
        );
        if (matchIdx !== -1) currentSeqIndex = matchIdx;
        // Re-fetch with fresh auth token in case Interview session was already active on server
        if (
          getWorkspaceMode() === "interview" &&
          currentSession?.access_token &&
          currentProblem?.locked
        ) {
          await loadProblemByIdDirect(requestedId);
        }
        return;
      }

      if (problemSequence.length > 0) {
        await loadSequentialProblem(0);
      } else if (
        typeof selectProblem === "function" &&
        Array.isArray(window.PROBLEMS) &&
        window.PROBLEMS.length > 0
      ) {
        selectProblem(0);
      } else {
        await loadNewProblem();
      }
    })
    .finally(() => {
      bootColdBanner?.cancel();
    });
})();

// --- 11. INSTANT SHARED AI POOL GENERATOR & CATEGORY REFRESH ---
async function generateAIChallenge(options = {}) {
  const shouldFallbackToCatalog =
    Boolean(options?.fallbackOnError) || !currentProblem;
  const authMsg =
    "Sign in required to unlock AI Sandbox challenges and track your daily streak.";
  const outEl = document.getElementById("console-output");

  const activeToken =
    typeof window.getValidAccessToken === "function"
      ? await window.getValidAccessToken()
      : currentSession?.access_token || null;

  if (!activeToken) {
    if (outEl) {
      outEl.textContent = authMsg;
    }
    promptSignInForAiFeature(authMsg);
    if (shouldFallbackToCatalog) {
      const unsolvedIdx = problemSequence.findIndex((p) => !p.solved);
      const fallbackIdx = unsolvedIdx !== -1 ? unsolvedIdx : 0;
      if (problemSequence.length > 0) {
        await loadSequentialProblem(fallbackIdx);
      } else {
        await loadNewProblem();
      }
    }
    return;
  }

  const btn = document.getElementById("ai-generate-btn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Loading AI Bug...";
  }

  if (outEl) {
    outEl.textContent = "Fetching a verified unseen AI bug challenge...";
  }

  try {
    const params = new URLSearchParams();
    params.set("mode", getWorkspaceMode());
    if (selectedCategory && selectedCategory !== "All") {
      params.set("category", selectedCategory);
    }
    const targetDiff =
      selectedDifficulty && selectedDifficulty !== "All"
        ? selectedDifficulty
        : "Medium";
    params.set("difficulty", targetDiff);

    const query = params.toString() ? `?${params.toString()}` : "";
    const res = await wsFetch(
      `${API}/generate-ai-problem${query}`,
      { method: "POST" },
      { requireAuth: true },
    );
    if (res.status === 401) {
      if (outEl) {
        outEl.textContent = authMsg;
      }
      promptSignInForAiFeature(authMsg);
      if (shouldFallbackToCatalog) {
        const unsolvedIdx = problemSequence.findIndex((p) => !p.solved);
        const fallbackIdx = unsolvedIdx !== -1 ? unsolvedIdx : 0;
        if (problemSequence.length > 0) {
          await loadSequentialProblem(fallbackIdx);
        } else {
          await loadNewProblem();
        }
      }
      return;
    }
    if (res.status === 429) {
      let errPayload = null;
      try {
        errPayload = await res.json();
      } catch (_) {
        errPayload = null;
      }
      const limitMsg =
        errPayload?.detail ||
        errPayload?.message ||
        "Daily AI bug limit reached. Try again tomorrow or solve from the main catalog.";
      if (typeof showToast === "function") {
        showToast(limitMsg, "warn");
      }
      if (shouldFallbackToCatalog) {
        const unsolvedIdx = problemSequence.findIndex((p) => !p.solved);
        const fallbackIdx = unsolvedIdx !== -1 ? unsolvedIdx : 0;
        if (problemSequence.length > 0) {
          await loadSequentialProblem(fallbackIdx);
        } else {
          await loadNewProblem();
        }
      }
      if (outEl) {
        outEl.textContent = `⏳ ${limitMsg}`;
      }
      return;
    }
    const data = await parseJsonResponse(res);

    if (typeof window.trackEvent === "function") {
      window.trackEvent("ai_bug_generated", {
        category: data.category || selectedCategory || "All",
        difficulty: data.difficulty || selectedDifficulty || "Medium",
        language: data.language || currentLanguage || "python",
      });
    }

    recordLocalSeenAiId(data.id);

    const isPoolHit =
      data.pool_source === "pool" ||
      data.source === "ai_pool" ||
      data.source === "ai_pool_fallback";
    const speedNote = isPoolHit
      ? "Shared Pool · Unranked (Streak Only)"
      : "Freshly Synthesized · Unranked (Streak Only)";
    renderProblem(
      data,
      `AI Challenge ${data.id} (${data.title}) ready [${speedNote}]! Click inside the editor to hunt the bug.`,
    );
    renderProblemSequence();
    renderDrawerRows(getFilteredDrawerList());

    refreshCategoryPillCounts();
  } catch (err) {
    if (shouldFallbackToCatalog) {
      const unsolvedIdx = problemSequence.findIndex((p) => !p.solved);
      const fallbackIdx = unsolvedIdx !== -1 ? unsolvedIdx : 0;
      if (problemSequence.length > 0) {
        if (typeof showToast === "function") {
          showToast(
            `AI pool busy (${err.message}). Loaded a ${selectedCategory} catalog challenge instead.`,
            "warn",
          );
        }
        await loadSequentialProblem(fallbackIdx);
        if (outEl) {
          outEl.textContent = `AI unavailable (${err.message}). Loaded ${selectedCategory} catalog challenge ${problemSequence[fallbackIdx].id} instead.`;
        }
        return;
      }
      await loadNewProblem();
      return;
    }
    if (outEl) {
      outEl.textContent = `AI Generation Error: ${err.message}`;
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Generate AI Bug";
    }
  }
}
window.generateAIChallenge = generateAIChallenge;

async function refreshCategoryPillCounts() {
  const mode = getWorkspaceMode();
  try {
    const res = await fetch(
      `${API}/categories?mode=${encodeURIComponent(mode)}`,
    );
    if (!res.ok) return;
    const data = await res.json();
    applyCategoryPillCounts(data);
  } catch (e) {
    console.warn("Could not refresh category counts:", e);
  }
}
