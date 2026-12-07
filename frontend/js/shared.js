/**
 * LeeIQ — shared.js
 * Single source of truth for: API base URL, Supabase client, Auth state,
 * login/logout handlers, display-name helpers, escapeHtml, and theme toggle.
 * Loaded on EVERY page right after compiled Tailwind CSS + Supabase CDN.
 */

// ─── 1. API BASE URL ────────────────────────────────────────────────────────
const API =
  window.location.hostname === "127.0.0.1" ||
  window.location.hostname === "localhost"
    ? "http://127.0.0.1:8000"
    : "https://api.leeiq.com";

// ─── 1B. SENTRY ERROR TRACKING (AD-BLOCKER & LOCALHOST RESILIENT) ────────────
const SENTRY_FRONTEND_DSN =
  "https://08ef44e1bf0b49ad4d0cdf7d533b1968@o4512528956915712.ingest.us.sentry.io/4512530663276544";

function initSentry() {
  try {
    const host = String(window.location?.hostname || "").toLowerCase();
    if (
      !SENTRY_FRONTEND_DSN ||
      SENTRY_FRONTEND_DSN === "YOUR_FRONTEND_SENTRY_DSN" ||
      host === "localhost" ||
      host === "127.0.0.1"
    ) {
      return false;
    }
    if (!window.Sentry || typeof window.Sentry.init !== "function") {
      return false;
    }
    window.Sentry.init({
      dsn: SENTRY_FRONTEND_DSN,
      environment: "production",
      tracesSampleRate: 0.0,
      sendDefaultPii: false,
      denyUrls: [
        /extensions\//i,
        /^chrome:\/\//i,
        /^chrome-extension:\/\//i,
        /^moz-extension:\/\//i,
      ],
      ignoreErrors: [
        "ResizeObserver loop limit exceeded",
        "ResizeObserver loop completed with undelivered notifications",
        "Non-Error promise rejection captured",
        "Failed to fetch",
        "Load failed",
      ],
    });
    return true;
  } catch (_) {
    return false;
  }
}

function captureFrontendError(err, context = {}) {
  try {
    if (window.Sentry && typeof window.Sentry.captureException === "function") {
      const errorObj =
        err instanceof Error
          ? err
          : new Error(String(err || "Unknown frontend error"));
      const tags = {};
      const extras = {};
      if (context && typeof context === "object") {
        Object.entries(context).forEach(([key, val]) => {
          if (val === undefined || val === null) return;
          const lowerKey = String(key).toLowerCase();
          if (
            lowerKey.includes("password") ||
            lowerKey.includes("token") ||
            lowerKey.includes("secret") ||
            lowerKey.includes("key")
          ) {
            return;
          }
          if (
            typeof val === "string" ||
            typeof val === "number" ||
            typeof val === "boolean"
          ) {
            tags[key] = String(val);
          } else {
            extras[key] = val;
          }
        });
      }
      if (typeof window.Sentry.withScope === "function") {
        window.Sentry.withScope((scope) => {
          Object.entries(tags).forEach(([k, v]) => scope.setTag(k, v));
          if (Object.keys(extras).length > 0) scope.setExtras(extras);
          window.Sentry.captureException(errorObj);
        });
      } else {
        window.Sentry.captureException(errorObj);
      }
    }
  } catch (_) {}
}

async function parseApiJsonResponse(res, endpoint = "") {
  const targetEndpoint = endpoint || res?.url || "";
  const rawText = await res.text();
  let data = null;
  let jsonParseErr = null;
  if (rawText) {
    try {
      data = JSON.parse(rawText);
    } catch (err) {
      data = null;
      jsonParseErr = err;
    }
  }
  if (!res.ok) {
    const serverMsg =
      data && typeof data === "object" ? data.detail || data.message : "";
    const err = new Error(
      res.status === 502 || res.status === 503 || res.status === 504
        ? serverMsg ||
            `Backend sandbox is waking up or temporarily unavailable (HTTP ${res.status}). Please retry in a moment.`
        : serverMsg || `Server error (HTTP ${res.status})`,
    );
    // Report unexpected 5xx backend failures only (never 400/401/403/404/422/429)
    if (res.status >= 500) {
      captureFrontendError(err, {
        component: "api",
        status: res.status,
        endpoint: targetEndpoint,
      });
    }
    throw err;
  }
  if (jsonParseErr || !data || typeof data !== "object") {
    const parseFailure =
      jsonParseErr ||
      new Error("Unexpected non-JSON response from server. Please retry.");
    captureFrontendError(parseFailure, {
      component: "api_json",
      status: res.status,
      endpoint: targetEndpoint,
    });
    throw new Error("Unexpected non-JSON response from server. Please retry.");
  }
  return data;
}

initSentry();

// ─── 1C. POSTHOG PRODUCT ANALYTICS (ZERO PII, AD-BLOCKER & LOCALHOST SAFE) ──
const POSTHOG_KEY = "phc_qRhpng33G9VKW9ddKDMygwqKKyVN3YH4vZMRWgBVwiqU";
const POSTHOG_HOST = "https://us.i.posthog.com";
let _posthogIdentifiedUserId = null;

function initPostHog() {
  try {
    const host = String(window.location?.hostname || "").toLowerCase();
    const proto = String(window.location?.protocol || "").toLowerCase();
    if (
      !POSTHOG_KEY ||
      !host ||
      host === "localhost" ||
      host === "127.0.0.1" ||
      proto === "file:"
    ) {
      return false;
    }

    if (!window.posthog || (!window.posthog.__SV && !window.posthog.__loaded)) {
      !(function (t, e) {
        var o, n, p, r;
        if (!e.__SV) {
          window.posthog = e;
          e._i = [];
          e.init = function (i, s, a) {
            function g(t, e) {
              var o = e.split(".");
              2 == o.length && ((t = t[o[0]]), (e = o[1]));
              t[e] = function () {
                t.push([e].concat(Array.prototype.slice.call(arguments, 0)));
              };
            }
            if (!p) {
              p = t.createElement("script");
              p.type = "text/javascript";
              p.crossOrigin = "anonymous";
              p.async = !0;
              p.src =
                s.api_host.replace(".i.posthog.com", "-assets.i.posthog.com") +
                "/static/array.js";
              p.onerror = function () {
                p = null;
              };
              r = t.getElementsByTagName("script")[0];
              if (r && r.parentNode) {
                r.parentNode.insertBefore(p, r);
              } else if (t.head) {
                t.head.appendChild(p);
              }
            }
            var u = e;
            for (
              void 0 !== a ? (u = e[a] = []) : (a = "posthog"),
                u.people = u.people || [],
                u.__t = "posthog",
                o =
                  "capture identify alias people.set people.set_once set_config register register_once unregister opt_out_capturing has_opted_out_capturing opt_in_capturing reset isFeatureEnabled onFeatureFlags getFeatureFlag getFeatureFlagPayload reloadFeatureFlags group updateEarlyAccessFeatureEnrollment getEarlyAccessFeatures getActiveMatchingSurveys getSurveys getNextSurveyStep onSessionId".split(
                    " ",
                  ),
                n = 0;
              n < o.length;
              n++
            ) {
              g(u, o[n]);
            }
            e._i.push([i, s, a]);
          };
          e.__SV = 1;
        }
      })(document, window.posthog || []);
    }

    if (window.posthog && typeof window.posthog.init === "function") {
      window.posthog.init(POSTHOG_KEY, {
        api_host: POSTHOG_HOST,
        person_profiles: "identified_only",
        autocapture: false,
        capture_pageview: false,
        disable_session_recording: true,
      });
      return true;
    }
    return false;
  } catch (_) {
    return false;
  }
}

function trackEvent(eventName, props = {}) {
  try {
    if (
      eventName &&
      window.posthog &&
      typeof window.posthog.capture === "function"
    ) {
      window.posthog.capture(eventName, props || {});
    }
  } catch (_) {}
}

function identifyPostHogUser(userId) {
  try {
    if (
      userId &&
      _posthogIdentifiedUserId !== userId &&
      window.posthog &&
      typeof window.posthog.identify === "function"
    ) {
      window.posthog.identify(String(userId));
      _posthogIdentifiedUserId = userId;
    }
  } catch (_) {}
}

const SIGNUP_NEW_ACCOUNT_WINDOW_MS = 2 * 60 * 1000;
const SIGNUP_FUTURE_SKEW_MS = 30 * 1000;

function inferSignupProviderMethod(user, explicitMethod = null) {
  if (explicitMethod) return String(explicitMethod);
  const appMeta = user?.app_metadata || {};
  const providers = Array.isArray(appMeta.providers) ? appMeta.providers : [];
  const raw = appMeta.provider || providers[0] || "";
  const norm = String(raw).trim().toLowerCase();
  if (norm && norm !== "email") return norm;
  return norm || "oauth";
}

function isRecentlyCreatedUser(user, nowMs = Date.now()) {
  if (!user || !user.created_at) return false;
  const createdMs = Date.parse(user.created_at);
  if (!Number.isFinite(createdMs)) return false;
  const ageMs = nowMs - createdMs;
  return ageMs >= -SIGNUP_FUTURE_SKEW_MS && ageMs <= SIGNUP_NEW_ACCOUNT_WINDOW_MS;
}

function trackSignupCompletedIfEligible(
  user,
  { hasSessionFlag = false, explicitMethod = null, nowMs = Date.now() } = {},
) {
  if (!user || !user.id) return false;
  const dedupeKey = `leeiq_signup_tracked_${user.id}`;
  try {
    if (localStorage.getItem(dedupeKey)) {
      return false;
    }
  } catch (_) {}

  const eligible = Boolean(hasSessionFlag) || isRecentlyCreatedUser(user, nowMs);
  if (!eligible) return false;

  const method = inferSignupProviderMethod(user, explicitMethod);
  try {
    localStorage.setItem(dedupeKey, "1");
  } catch (_) {}
  trackEvent("signup_completed", { method });
  return true;
}

initPostHog();
trackEvent("page_view", { path: window.location?.pathname || "/" });

// ─── 2. SUPABASE CLIENT ─────────────────────────────────────────────────────
const SUPABASE_URL = "https://rqkymtiatlkrndsqmoys.supabase.co";
const SUPABASE_KEY = "sb_publishable_Re4QdRQd83O7RAAAAJBx4g_jc6l23_P";
const supabaseClient = window.supabase.createClient(SUPABASE_URL, SUPABASE_KEY, {
  auth: {
    autoRefreshToken: true,
    persistSession: true,
    detectSessionInUrl: true,
  },
});

// ─── 3. GLOBAL AUTH STATE ────────────────────────────────────────────────────
let currentUser = null;
let currentSession = null;

// ─── 4. UTILITY HELPERS ──────────────────────────────────────────────────────
function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function escapeHtmlAttr(str) {
  return escapeHtml(str);
}

function sanitizeAvatarUrl(rawUrl) {
  if (typeof rawUrl !== "string") return "";
  // Strip ASCII control characters before inspecting scheme/path
  const cleaned = rawUrl.replace(/[\x00-\x1f\x7f]/g, "").trim();
  if (!cleaned) return "";

  // Allow strictly safe raster data URIs (blocks data:image/svg+xml and data:text/html)
  if (/^data:/i.test(cleaned)) {
    return /^data:image\/(png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=]+$/i.test(cleaned)
      ? cleaned
      : "";
  }

  // Allow safe relative gallery paths without directory traversal, protocol-relative //, or quotes
  if (
    !cleaned.startsWith("//") &&
    !cleaned.includes("..") &&
    !/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(cleaned)
  ) {
    return /^[A-Za-z0-9_./-]+(?:\?[A-Za-z0-9_=&%.-]+)?$/.test(cleaned)
      ? cleaned
      : "";
  }

  // Allow strict https:// URLs only (blocks javascript:, vbscript:, http:, data:, etc.)
  try {
    const parsed = new URL(cleaned);
    if (parsed.protocol === "https:") {
      return parsed.href;
    }
  } catch (_) {
    return "";
  }
  return "";
}

function normalizeAppMode(rawMode) {
  const norm = String(rawMode || "")
    .trim()
    .toLowerCase();
  if (norm === "interview") return "interview";
  if (
    norm === "real_world" ||
    norm === "real-world" ||
    norm === "real world" ||
    norm === "realworld"
  ) {
    return "real_world";
  }
  return "practice";
}

function getActiveMode() {
  try {
    const params = new URLSearchParams(window.location.search);
    const rawUrlMode = String(params.get("mode") || "")
      .trim()
      .toLowerCase();
    if (
      rawUrlMode === "practice" ||
      rawUrlMode === "interview" ||
      rawUrlMode === "real_world" ||
      rawUrlMode === "real-world" ||
      rawUrlMode === "real world"
    ) {
      const canonical = normalizeAppMode(rawUrlMode);
      try {
        sessionStorage.setItem("lintiq_mode", canonical);
      } catch (_) {}
      return canonical;
    }
  } catch (_) {}
  try {
    const rawSaved = String(sessionStorage.getItem("lintiq_mode") || "")
      .trim()
      .toLowerCase();
    if (
      rawSaved === "practice" ||
      rawSaved === "interview" ||
      rawSaved === "real_world" ||
      rawSaved === "real-world" ||
      rawSaved === "real world"
    ) {
      return normalizeAppMode(rawSaved);
    }
  } catch (_) {}
  return "practice";
}

function appendModeParam(url, mode = getActiveMode()) {
  const norm = normalizeAppMode(mode);
  const sep = String(url).includes("?") ? "&" : "?";
  return `${url}${sep}mode=${encodeURIComponent(norm)}`;
}

function getDisplayUsername(user) {
  if (!user) return "Engineer";
  if (user.id && typeof localStorage !== "undefined") {
    try {
      const cached = JSON.parse(localStorage.getItem(`lintiq_user_profile_${user.id}`) || "null");
      if (cached && typeof cached.full_name === "string" && cached.full_name.trim()) {
        return cached.full_name.trim();
      }
    } catch (_) {}
  }
  return (
    user.user_metadata?.full_name ||
    user.user_metadata?.user_name ||
    user.email?.split("@")[0] ||
    "Engineer"
  );
}

const PROFILE_USERNAME_REGEX = /^[a-zA-Z0-9_-]{3,20}$/;

function formatUserHandle(rawHandle) {
  const clean = String(rawHandle ?? "").replace(/[\x00-\x1f\x7f]/g, "").trim().replace(/^@+/, "");
  if (!clean || clean.toLowerCase() === "null" || clean.toLowerCase() === "undefined" || clean.toLowerCase() === "engineer") {
    return "";
  }
  if (!PROFILE_USERNAME_REGEX.test(clean)) {
    return "";
  }
  return `@${clean}`;
}

function getSavedUserHandle(user = currentUser) {
  if (!user?.id || typeof localStorage === "undefined") return "";
  try {
    const cached = JSON.parse(localStorage.getItem(`lintiq_user_profile_${user.id}`) || "null");
    if (cached && typeof cached.username === "string") {
      return formatUserHandle(cached.username);
    }
  } catch (_) {}
  return "";
}

function getInitials(name) {
  return (
    String(name || "LQ")
      .trim()
      .split(/\s+/)
      .filter(Boolean)
      .map((p) => p[0])
      .join("")
      .toUpperCase()
      .slice(0, 2) || "LQ"
  );
}

function showToast(message, type = "info") {
  let container = document.getElementById("lintiq-toast-container");
  if (!container) {
    container = document.createElement("div");
    container.id = "lintiq-toast-container";
    container.className =
      "fixed bottom-4 right-4 z-[9999] flex flex-col gap-2 max-w-sm pointer-events-none";
    document.body.appendChild(container);
  }
  const palette = {
    info: "bg-[#141822] border-surface-border text-gray-200",
    success: "bg-[#0d1f18] border-emerald-500/40 text-emerald-300",
    warn: "bg-[#1f190d] border-amber-500/40 text-amber-300",
    error: "bg-[#221016] border-rose-500/40 text-rose-300",
  };
  const toast = document.createElement("div");
  toast.className = `pointer-events-auto px-3.5 py-2.5 rounded-lg border shadow-2xl text-xs font-mono transition-opacity duration-200 ${palette[type] || palette.info}`;
  toast.textContent = String(message || "");
  container.appendChild(toast);
  setTimeout(() => {
    toast.style.opacity = "0";
    setTimeout(() => toast.remove(), 220);
  }, 3500);
}

function clearUserScopedStorage() {
  const staticKeys = [
    "lintiq_score",
    "lintiq_streak",
    "lintiq_last_streak_date",
    "lintiq_max_streak",
    "lintiq_solves",
    "lintiq_last_active_problem",
    "lintiq_active_user_id",
    "lintiq_stats_updated_at",
  ];
  staticKeys.forEach((k) => {
    try {
      localStorage.removeItem(k);
    } catch (_) {}
  });
  const toDelete = [];
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (
        k &&
        (k.startsWith("lintiq_solved_map_") ||
          k.startsWith("lintiq_last_active_problem_") ||
          k.startsWith("lintiq_user_profile_") ||
          k.startsWith("lintiq_user_metrics_"))
      ) {
        toDelete.push(k);
      }
    }
    toDelete.forEach((k) => localStorage.removeItem(k));
  } catch (_) {}
}

function getIstDateKeys(nowMs = Date.now()) {
  const istOffsetMs = 330 * 60 * 1000;
  const todayIst = new Date(nowMs + istOffsetMs);
  const yesterdayIst = new Date(nowMs + istOffsetMs - 86400000);
  return {
    todayStr: todayIst.toISOString().slice(0, 10),
    yesterdayStr: yesterdayIst.toISOString().slice(0, 10),
  };
}

function toIstDateKeyFromTs(rawTs) {
  if (!rawTs) return null;
  const dt = new Date(rawTs);
  if (Number.isNaN(dt.getTime())) return null;
  return new Date(dt.getTime() + 330 * 60 * 1000).toISOString().slice(0, 10);
}

function computeIstStreakFromSolveDates(timestamps) {
  const { todayStr, yesterdayStr } = getIstDateKeys();
  const daySet = new Set();
  (timestamps || []).forEach((ts) => {
    const k = toIstDateKeyFromTs(ts);
    if (k) daySet.add(k);
  });
  if (daySet.size === 0) {
    return { currentStreak: 0, maxStreak: 0, lastStreakDate: null };
  }

  const sorted = Array.from(daySet).sort();
  const lastStreakDate = sorted[sorted.length - 1];

  let maxStreak = 0;
  let run = 0;
  let prevMs = null;
  sorted.forEach((k) => {
    const ms = Date.parse(`${k}T00:00:00Z`);
    if (prevMs !== null && Math.round((ms - prevMs) / 86400000) === 1) {
      run += 1;
    } else {
      run = 1;
    }
    if (run > maxStreak) maxStreak = run;
    prevMs = ms;
  });

  let currentStreak = 0;
  let cursorKey = daySet.has(todayStr)
    ? todayStr
    : daySet.has(yesterdayStr)
      ? yesterdayStr
      : null;
  while (cursorKey && daySet.has(cursorKey)) {
    currentStreak += 1;
    const prevDate = new Date(Date.parse(`${cursorKey}T00:00:00Z`) - 86400000);
    cursorKey = prevDate.toISOString().slice(0, 10);
  }

  return { currentStreak, maxStreak, lastStreakDate };
}

function getEffectiveLocalStreak() {
  const rawStreak = parseInt(localStorage.getItem("lintiq_streak") || "0", 10);
  const lastDate = (
    localStorage.getItem("lintiq_last_streak_date") || ""
  ).trim();
  const { todayStr, yesterdayStr } = getIstDateKeys();
  if (!lastDate || (lastDate !== todayStr && lastDate !== yesterdayStr)) {
    return 0;
  }
  return Math.max(0, Number.isFinite(rawStreak) ? rawStreak : 0);
}

// ─── 5. THEME HANDLING ──────────────────────────────────────────────────────
let userTheme = localStorage.getItem("lintiq_theme") || "dark";

function applyTheme() {
  if (userTheme === "dark") {
    document.documentElement.classList.add("dark");
  } else {
    document.documentElement.classList.remove("dark");
  }
}

function toggleTheme() {
  userTheme = userTheme === "dark" ? "light" : "dark";
  localStorage.setItem("lintiq_theme", userTheme);
  applyTheme();
}

applyTheme();

// ─── 6. AUTH: OPEN / CLOSE MODAL, VALIDATION, 2-STEP OTP & PASSWORD RESET ─────
let activeAuthTab = "login";
let pendingOtpEmail = "";
let pendingUnconfirmedEmail = "";
let pendingResetEmail = "";
let _recoveryOtpVerifiedEmail = "";
let _recoveryOtpVerifiedToken = "";
let _authEmailTouched = false;
let _forgotEmailTouched = false;
let _isAuthSubmitting = false;
let _isForgotSubmitting = false;
let _isResetSubmitting = false;
let _otpResendSeconds = 0;
let _otpResendTimerId = null;
let _resetResendSeconds = 0;
let _resetResendTimerId = null;
let _holdAuthModalClose = false;
let _otpSuccessRedirectTimer = null;
let _resetSuccessRedirectTimer = null;

const _EMAIL_STRICT_RE =
  /^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.[a-z]{2,}$/;

function normalizeAuthEmail(rawEmail) {
  return String(rawEmail || "")
    .trim()
    .toLowerCase();
}

function validateAuthEmail(rawEmail) {
  const email = normalizeAuthEmail(rawEmail);
  if (!email) {
    return { valid: false, email, error: "Please enter your email address." };
  }
  const atIdx = email.indexOf("@");
  const local = atIdx > -1 ? email.slice(0, atIdx) : "";
  if (
    email.length > 254 ||
    local.length === 0 ||
    local.length > 64 ||
    local.startsWith(".") ||
    local.endsWith(".") ||
    local.includes("..") ||
    !_EMAIL_STRICT_RE.test(email)
  ) {
    return {
      valid: false,
      email,
      error: "Enter a valid email address (e.g. you@domain.com).",
    };
  }
  return { valid: true, email, error: "" };
}

function evaluatePasswordStrength(password) {
  const pw = String(password || "");
  const rules = {
    length: pw.length >= 8,
    upper: /[A-Z]/.test(pw),
    lower: /[a-z]/.test(pw),
    number: /[0-9]/.test(pw),
    special: /[^A-Za-z0-9\s]/.test(pw),
  };
  const score = Object.values(rules).filter(Boolean).length;
  return { rules, score, valid: score === 5 };
}

function formatSupabaseAuthError(error, context = "auth") {
  const rawMsg = String(error?.message || "").trim();
  const code = String(error?.code || "")
    .trim()
    .toLowerCase();
  const lower = rawMsg.toLowerCase();

  if (
    lower.includes("failed to fetch") ||
    lower.includes("networkerror") ||
    lower.includes("network error") ||
    lower.includes("load failed")
  ) {
    return {
      isUnconfirmed: false,
      message:
        "Network error. Please check your internet connection and try again.",
    };
  }
  if (code === "email_not_confirmed" || lower.includes("email not confirmed")) {
    return {
      isUnconfirmed: true,
      message:
        "Email not confirmed yet. Please verify your email with the 6-digit code.",
    };
  }
  if (
    code === "invalid_credentials" ||
    lower.includes("invalid login credentials") ||
    lower.includes("invalid_credentials")
  ) {
    return {
      isUnconfirmed: false,
      message:
        "Invalid email or password. Please check your credentials and try again.",
    };
  }
  if (
    code === "same_password" ||
    lower.includes("different from the old password") ||
    lower.includes("same as the old password")
  ) {
    return {
      isUnconfirmed: false,
      message: "New password must be different from your current password.",
    };
  }
  if (
    code === "weak_password" ||
    lower.includes("password should be at least") ||
    lower.includes("weak password")
  ) {
    return {
      isUnconfirmed: false,
      message:
        "Password is too weak. Please meet all strong password requirements.",
    };
  }
  if (
    code === "user_already_exists" ||
    code === "email_exists" ||
    lower.includes("already registered") ||
    lower.includes("already exists")
  ) {
    return {
      isUnconfirmed: false,
      message:
        "An account with this email already exists. Try logging in instead.",
    };
  }
  if (
    code === "over_email_send_rate_limit" ||
    code === "over_request_rate_limit" ||
    error?.status === 429 ||
    lower.includes("rate limit") ||
    lower.includes("too many requests") ||
    lower.includes("for security purposes, you can only request this after")
  ) {
    return {
      isUnconfirmed: false,
      isRateLimit: true,
      message: "Too many requests. Please wait 60 seconds before trying again.",
    };
  }
  if (
    (context === "otp" || context === "recovery") &&
    (code === "otp_expired" ||
      lower.includes("expired") ||
      lower.includes("invalid") ||
      lower.includes("token"))
  ) {
    const resendHint = context === "recovery" ? "Resend Code" : "Resend OTP";
    return {
      isUnconfirmed: false,
      message: `Invalid or expired 6-digit code. Check the digits or click ${resendHint}.`,
    };
  }
  return {
    isUnconfirmed: false,
    message: rawMsg || "Authentication failed. Please try again.",
  };
}

function setFieldError(inputId, errId, message = "") {
  const input = document.getElementById(inputId);
  const errEl = document.getElementById(errId);
  const hasError = Boolean(message);
  if (errEl) {
    errEl.textContent = message || "";
    errEl.classList.toggle("hidden", !hasError);
  }
  if (input) {
    input.classList.toggle("border-rose-500/60", hasError);
    input.classList.toggle("border-white/[0.08]", !hasError);
  }
}

function setAuthPasswordError(message = "") {
  setFieldError("auth-password", "auth-password-error", message);
}

function setAuthStatusMessage(elId, message = "", type = "info") {
  const el = document.getElementById(elId);
  if (!el) return;
  const cls =
    type === "error"
      ? "text-rose-400"
      : type === "success"
        ? "text-emerald-400"
        : type === "warn"
          ? "text-amber-300"
          : "text-zinc-400";
  el.className = `text-[11px] text-center leading-relaxed min-h-[1rem] ${cls}`;
  el.textContent = message || "";
}

function setAuthModalView(viewName) {
  const viewMap = {
    credentials: "auth-step-credentials",
    otp: "auth-step-otp",
    forgot: "auth-forgot-view",
    reset: "auth-reset-view",
  };
  Object.entries(viewMap).forEach(([key, id]) => {
    document.getElementById(id)?.classList.toggle("hidden", key !== viewName);
  });
}

function updatePasswordStrengthUI(pwOverride = null, prefix = "pw") {
  const pw =
    pwOverride !== null
      ? String(pwOverride)
      : document.getElementById(
          prefix === "reset-pw" ? "reset-new-password" : "auth-password",
        )?.value || "";
  const evalResult = evaluatePasswordStrength(pw);

  const ruleMap = [
    [`${prefix}-rule-length`, evalResult.rules.length],
    [`${prefix}-rule-upper`, evalResult.rules.upper],
    [`${prefix}-rule-lower`, evalResult.rules.lower],
    [`${prefix}-rule-number`, evalResult.rules.number],
    [`${prefix}-rule-special`, evalResult.rules.special],
  ];

  ruleMap.forEach(([id, passed]) => {
    const li = document.getElementById(id);
    if (!li) return;
    const icon = li.querySelector(".pw-rule-icon");
    if (icon) icon.textContent = passed ? "✓" : "○";
    li.classList.toggle("text-emerald-400", passed);
    li.classList.toggle("text-zinc-500", !passed);
  });

  const tiers = [
    { label: "Too weak", text: "text-zinc-500", bar: "bg-rose-500" },
    { label: "Too weak", text: "text-rose-400", bar: "bg-rose-500" },
    { label: "Weak", text: "text-rose-400", bar: "bg-rose-400" },
    { label: "Fair", text: "text-amber-400", bar: "bg-amber-400" },
    { label: "Good", text: "text-sky-400", bar: "bg-sky-400" },
    { label: "Strong", text: "text-emerald-400", bar: "bg-emerald-400" },
  ];
  const tier = tiers[evalResult.score] || tiers[0];
  const labelEl = document.getElementById(`${prefix}-strength-label`);
  if (labelEl) {
    labelEl.textContent = tier.label;
    labelEl.className = `font-semibold ${tier.text}`;
  }

  for (let i = 1; i <= 5; i += 1) {
    const bar = document.getElementById(`${prefix}-bar-${i}`);
    if (!bar) continue;
    bar.className = `h-1 rounded-full transition-colors ${
      evalResult.score >= i ? tier.bar : "bg-white/[0.08]"
    }`;
  }

  return evalResult;
}

function updateEmailFieldUI({
  inputId = "auth-email",
  errId = "auth-email-error",
  showError = _authEmailTouched,
} = {}) {
  const emailInput = document.getElementById(inputId);
  const res = validateAuthEmail(emailInput?.value || "");
  setFieldError(inputId, errId, showError && !res.valid ? res.error : "");
  return res;
}

function updateAuthFormValidity({ showEmailError = _authEmailTouched } = {}) {
  const emailCheck = updateEmailFieldUI({ showError: showEmailError });
  const pwEval = updatePasswordStrengthUI(null, "pw");
  const submitBtn = document.getElementById("btn-email-submit");

  if (submitBtn && !_isAuthSubmitting) {
    if (activeAuthTab === "signup") {
      submitBtn.disabled = !(emailCheck.valid && pwEval.valid);
    } else {
      submitBtn.disabled = false;
    }
  }
  return { emailCheck, pwEval };
}

function resetAuthPasswordVisibility(
  inputId = "auth-password",
  toggleBtnId = "toggle-auth-password",
) {
  const input = document.getElementById(inputId);
  const toggleBtn = document.getElementById(toggleBtnId);
  const eyeOpen =
    toggleBtn?.querySelector?.(".pw-eye-open") ||
    (inputId === "auth-password"
      ? document.getElementById("auth-pw-eye-open")
      : null);
  const eyeClosed =
    toggleBtn?.querySelector?.(".pw-eye-closed") ||
    (inputId === "auth-password"
      ? document.getElementById("auth-pw-eye-closed")
      : null);
  if (input) input.type = "password";
  if (toggleBtn) {
    toggleBtn.setAttribute("aria-label", "Show password");
    toggleBtn.setAttribute("aria-pressed", "false");
  }
  eyeOpen?.classList.remove("hidden");
  eyeClosed?.classList.add("hidden");
}

function toggleAuthPasswordVisibility(
  inputId = "auth-password",
  toggleBtnId = "toggle-auth-password",
) {
  const input = document.getElementById(inputId);
  const toggleBtn = document.getElementById(toggleBtnId);
  const eyeOpen =
    toggleBtn?.querySelector?.(".pw-eye-open") ||
    (inputId === "auth-password"
      ? document.getElementById("auth-pw-eye-open")
      : null);
  const eyeClosed =
    toggleBtn?.querySelector?.(".pw-eye-closed") ||
    (inputId === "auth-password"
      ? document.getElementById("auth-pw-eye-closed")
      : null);
  if (!input) return;
  const showing = input.type === "text";
  input.type = showing ? "password" : "text";
  if (toggleBtn) {
    toggleBtn.setAttribute(
      "aria-label",
      showing ? "Show password" : "Hide password",
    );
    toggleBtn.setAttribute("aria-pressed", String(!showing));
  }
  eyeOpen?.classList.toggle("hidden", !showing);
  eyeClosed?.classList.toggle("hidden", showing);
}

function hideUnconfirmedLoginBox() {
  pendingUnconfirmedEmail = "";
  document.getElementById("auth-unconfirmed-box")?.classList.add("hidden");
}

function stopOtpResendCooldown() {
  if (_otpResendTimerId) {
    clearInterval(_otpResendTimerId);
    _otpResendTimerId = null;
  }
  _otpResendSeconds = 0;
  const resendBtn = document.getElementById("btn-resend-otp");
  if (resendBtn) {
    resendBtn.disabled = false;
    resendBtn.textContent = "Resend OTP";
  }
}

function startOtpResendCooldown(seconds = 60) {
  stopOtpResendCooldown();
  _otpResendSeconds = Math.max(1, Number(seconds) || 60);
  const resendBtn = document.getElementById("btn-resend-otp");
  const render = () => {
    if (!resendBtn) return;
    if (_otpResendSeconds > 0) {
      resendBtn.disabled = true;
      resendBtn.textContent = `Resend OTP in ${_otpResendSeconds}s`;
    } else {
      stopOtpResendCooldown();
    }
  };
  render();
  _otpResendTimerId = setInterval(() => {
    _otpResendSeconds -= 1;
    render();
  }, 1000);
}

function stopResetResendCooldown() {
  if (_resetResendTimerId) {
    clearInterval(_resetResendTimerId);
    _resetResendTimerId = null;
  }
  _resetResendSeconds = 0;
  const resendBtn = document.getElementById("btn-reset-resend-otp");
  if (resendBtn) {
    resendBtn.disabled = false;
    resendBtn.textContent = "Resend Code";
  }
}

function startResetResendCooldown(seconds = 60) {
  stopResetResendCooldown();
  _resetResendSeconds = Math.max(1, Number(seconds) || 60);
  const resendBtn = document.getElementById("btn-reset-resend-otp");
  const render = () => {
    if (!resendBtn) return;
    if (_resetResendSeconds > 0) {
      resendBtn.disabled = true;
      resendBtn.textContent = `Resend Code in ${_resetResendSeconds}s`;
    } else {
      stopResetResendCooldown();
    }
  };
  render();
  _resetResendTimerId = setInterval(() => {
    _resetResendSeconds -= 1;
    render();
  }, 1000);
}

function getOtpInputs(selector = "#otp-inputs .otp-digit-input") {
  return Array.from(document.querySelectorAll(selector));
}

function getOtpCodeValue(selector = "#otp-inputs .otp-digit-input") {
  return getOtpInputs(selector)
    .map((el) => el.value.trim())
    .join("");
}

function syncOtpVerifyButtonState() {
  const verifyBtn = document.getElementById("btn-verify-otp");
  if (!verifyBtn) return;
  const code = getOtpCodeValue("#otp-inputs .otp-digit-input");
  verifyBtn.disabled = !/^\d{6}$/.test(code);
}

function clearOtpInputs(selector = "#otp-inputs .otp-digit-input") {
  getOtpInputs(selector).forEach((input) => {
    input.value = "";
    input.disabled = false;
  });
  if (selector === "#otp-inputs .otp-digit-input") {
    syncOtpVerifyButtonState();
  }
}

function bindOtpInputGroup(inputs, { onSync, onEnter } = {}) {
  inputs.forEach((input, idx) => {
    if (input.dataset.boundOtp) return;
    input.dataset.boundOtp = "1";

    input.addEventListener("focus", () => {
      input.select();
    });

    input.addEventListener("input", (e) => {
      const digits = String(e.target.value || "").replace(/\D/g, "");
      if (!digits) {
        e.target.value = "";
        if (onSync) onSync();
        return;
      }
      if (digits.length > 1) {
        for (let i = 0; i < digits.length && idx + i < inputs.length; i += 1) {
          inputs[idx + i].value = digits[i];
        }
        const nextIdx = Math.min(inputs.length - 1, idx + digits.length);
        inputs[nextIdx]?.focus();
      } else {
        e.target.value = digits;
        if (idx < inputs.length - 1) {
          inputs[idx + 1]?.focus();
        }
      }
      if (onSync) onSync();
    });

    input.addEventListener("keydown", (e) => {
      if (e.key === "Backspace") {
        if (input.value) {
          input.value = "";
          if (onSync) onSync();
          e.preventDefault();
          return;
        }
        if (idx > 0) {
          e.preventDefault();
          inputs[idx - 1].value = "";
          inputs[idx - 1].focus();
          if (onSync) onSync();
        }
      } else if (e.key === "ArrowLeft" && idx > 0) {
        e.preventDefault();
        inputs[idx - 1].focus();
      } else if (e.key === "ArrowRight" && idx < inputs.length - 1) {
        e.preventDefault();
        inputs[idx + 1].focus();
      } else if (e.key === "Enter" && typeof onEnter === "function") {
        onEnter(e);
      }
    });

    input.addEventListener("paste", (e) => {
      const text = e.clipboardData?.getData("text") || "";
      const digits = text.replace(/\D/g, "").slice(0, 6);
      if (!digits) return;
      e.preventDefault();
      const startIdx = digits.length >= 6 || idx === 0 ? 0 : idx;
      for (
        let i = 0;
        i < digits.length && startIdx + i < inputs.length;
        i += 1
      ) {
        inputs[startIdx + i].value = digits[i];
      }
      const focusIdx = Math.min(
        inputs.length - 1,
        startIdx + digits.length - 1,
      );
      inputs[focusIdx]?.focus();
      if (onSync) onSync();
    });
  });
}

function showOtpVerificationStep(
  email,
  { startCooldown = true, message = "", messageType = "info" } = {},
) {
  pendingOtpEmail = normalizeAuthEmail(email);
  const targetEmailEl = document.getElementById("otp-target-email");
  const verifyBtn = document.getElementById("btn-verify-otp");
  const backBtn = document.getElementById("btn-otp-back");

  setAuthModalView("otp");
  if (targetEmailEl) targetEmailEl.textContent = pendingOtpEmail;
  if (verifyBtn) verifyBtn.textContent = "Verify Code";
  if (backBtn) backBtn.disabled = false;

  clearOtpInputs("#otp-inputs .otp-digit-input");
  setAuthStatusMessage("auth-otp-msg", message, messageType);

  if (startCooldown) {
    startOtpResendCooldown(60);
  } else {
    stopOtpResendCooldown();
  }

  setTimeout(() => {
    getOtpInputs("#otp-inputs .otp-digit-input")[0]?.focus();
  }, 40);
}

function returnFromOtpStep() {
  const savedEmail = pendingOtpEmail;
  stopOtpResendCooldown();
  clearOtpInputs("#otp-inputs .otp-digit-input");
  setAuthStatusMessage("auth-otp-msg", "");

  switchAuthTab("signup");
  const emailInput = document.getElementById("auth-email");
  if (emailInput && savedEmail) {
    emailInput.value = savedEmail;
  }
  _authEmailTouched = false;
  updateAuthFormValidity({ showEmailError: false });
  emailInput?.focus();
}

function resetForgotAndResetViews() {
  stopResetResendCooldown();
  pendingResetEmail = "";
  _recoveryOtpVerifiedEmail = "";
  _recoveryOtpVerifiedToken = "";
  _forgotEmailTouched = false;
  _isForgotSubmitting = false;
  _isResetSubmitting = false;

  const forgotEmail = document.getElementById("auth-forgot-email");
  const forgotBtn = document.getElementById("btn-forgot-submit");
  const resetNewPw = document.getElementById("reset-new-password");
  const resetConfirmPw = document.getElementById("reset-confirm-password");
  const resetBtn = document.getElementById("btn-reset-submit");
  const resetBackBtn = document.getElementById("btn-reset-change-email");

  if (forgotEmail) forgotEmail.value = "";
  if (forgotBtn) {
    forgotBtn.disabled = false;
    forgotBtn.textContent = "Send Reset Code";
  }
  if (resetNewPw) {
    resetNewPw.value = "";
    resetNewPw.disabled = false;
  }
  if (resetConfirmPw) {
    resetConfirmPw.value = "";
    resetConfirmPw.disabled = false;
  }
  if (resetBtn) {
    resetBtn.disabled = false;
    resetBtn.textContent = "Update Password";
  }
  if (resetBackBtn) resetBackBtn.disabled = false;

  setFieldError("auth-forgot-email", "auth-forgot-email-error", "");
  setFieldError("reset-new-password", "reset-new-password-error", "");
  setFieldError("reset-confirm-password", "reset-confirm-error", "");
  setAuthStatusMessage("auth-forgot-msg", "");
  setAuthStatusMessage("auth-reset-msg", "");
  clearOtpInputs("#reset-otp-inputs .reset-otp-digit-input");
  resetAuthPasswordVisibility(
    "reset-new-password",
    "toggle-reset-new-password",
  );
  resetAuthPasswordVisibility(
    "reset-confirm-password",
    "toggle-reset-confirm-password",
  );
  updatePasswordStrengthUI("", "reset-pw");
}

function openForgotPasswordView() {
  const currentTypedEmail = normalizeAuthEmail(
    document.getElementById("auth-email")?.value || pendingResetEmail || "",
  );
  stopResetResendCooldown();
  _forgotEmailTouched = false;
  _isForgotSubmitting = false;

  const forgotEmail = document.getElementById("auth-forgot-email");
  const forgotBtn = document.getElementById("btn-forgot-submit");
  if (forgotEmail) forgotEmail.value = currentTypedEmail;
  if (forgotBtn) {
    forgotBtn.disabled = false;
    forgotBtn.textContent = "Send Reset Code";
  }
  setFieldError("auth-forgot-email", "auth-forgot-email-error", "");
  setAuthStatusMessage("auth-forgot-msg", "");
  setAuthModalView("forgot");
  setTimeout(() => {
    document.getElementById("auth-forgot-email")?.focus();
  }, 30);
}

function returnToLoginFromForgot() {
  const forgotVal = normalizeAuthEmail(
    document.getElementById("auth-forgot-email")?.value || "",
  );
  resetForgotAndResetViews();
  switchAuthTab("login");
  const emailInput = document.getElementById("auth-email");
  if (emailInput && forgotVal) {
    emailInput.value = forgotVal;
  }
  _authEmailTouched = false;
  updateAuthFormValidity({ showEmailError: false });
  emailInput?.focus();
}

function showResetPasswordView(
  email,
  { startCooldown = true, message = "", messageType = "info" } = {},
) {
  pendingResetEmail = normalizeAuthEmail(email);
  _recoveryOtpVerifiedEmail = "";
  _recoveryOtpVerifiedToken = "";
  _isResetSubmitting = false;

  const targetEmailEl = document.getElementById("reset-target-email");
  const resetNewPw = document.getElementById("reset-new-password");
  const resetConfirmPw = document.getElementById("reset-confirm-password");
  const resetBtn = document.getElementById("btn-reset-submit");
  const resetBackBtn = document.getElementById("btn-reset-change-email");

  if (targetEmailEl) targetEmailEl.textContent = pendingResetEmail;
  if (resetNewPw) {
    resetNewPw.value = "";
    resetNewPw.disabled = false;
  }
  if (resetConfirmPw) {
    resetConfirmPw.value = "";
    resetConfirmPw.disabled = false;
  }
  if (resetBtn) {
    resetBtn.disabled = false;
    resetBtn.textContent = "Update Password";
  }
  if (resetBackBtn) resetBackBtn.disabled = false;

  setFieldError("reset-new-password", "reset-new-password-error", "");
  setFieldError("reset-confirm-password", "reset-confirm-error", "");
  clearOtpInputs("#reset-otp-inputs .reset-otp-digit-input");
  resetAuthPasswordVisibility(
    "reset-new-password",
    "toggle-reset-new-password",
  );
  resetAuthPasswordVisibility(
    "reset-confirm-password",
    "toggle-reset-confirm-password",
  );
  updatePasswordStrengthUI("", "reset-pw");
  setAuthStatusMessage("auth-reset-msg", message, messageType);
  setAuthModalView("reset");

  if (startCooldown) {
    startResetResendCooldown(60);
  } else {
    stopResetResendCooldown();
  }

  setTimeout(() => {
    getOtpInputs("#reset-otp-inputs .reset-otp-digit-input")[0]?.focus();
  }, 40);
}

function returnToForgotFromReset() {
  const savedEmail = pendingResetEmail;
  stopResetResendCooldown();
  clearOtpInputs("#reset-otp-inputs .reset-otp-digit-input");
  const resetNewPw = document.getElementById("reset-new-password");
  const resetConfirmPw = document.getElementById("reset-confirm-password");
  if (resetNewPw) resetNewPw.value = "";
  if (resetConfirmPw) resetConfirmPw.value = "";
  setFieldError("reset-new-password", "reset-new-password-error", "");
  setFieldError("reset-confirm-password", "reset-confirm-error", "");
  setAuthStatusMessage("auth-reset-msg", "");
  resetAuthPasswordVisibility(
    "reset-new-password",
    "toggle-reset-new-password",
  );
  resetAuthPasswordVisibility(
    "reset-confirm-password",
    "toggle-reset-confirm-password",
  );
  updatePasswordStrengthUI("", "reset-pw");

  const forgotEmail = document.getElementById("auth-forgot-email");
  if (forgotEmail && savedEmail) forgotEmail.value = savedEmail;
  const forgotBtn = document.getElementById("btn-forgot-submit");
  if (forgotBtn) {
    forgotBtn.disabled = false;
    forgotBtn.textContent = "Send Reset Code";
  }
  setFieldError("auth-forgot-email", "auth-forgot-email-error", "");
  setAuthStatusMessage("auth-forgot-msg", "");
  setAuthModalView("forgot");
  forgotEmail?.focus();
}

function clearSignupConsentHighlight() {
  const labelEl = document.getElementById("signup-consent-label");
  if (labelEl) {
    labelEl.classList.remove(
      "border-rose-500/60",
      "bg-rose-500/10",
      "text-rose-200",
    );
    labelEl.classList.add("border-transparent", "text-zinc-400");
  }
}

function resetSignupConsentCheckbox() {
  const checkbox = document.getElementById("signup-terms-consent");
  if (checkbox) {
    checkbox.checked = false;
    checkbox.required = activeAuthTab === "signup";
  }
  clearSignupConsentHighlight();
}

function switchAuthTab(tab) {
  activeAuthTab = tab === "signup" ? "signup" : "login";
  const isSignup = activeAuthTab === "signup";

  setAuthModalView("credentials");

  const loginTabBtn = document.getElementById("auth-tab-login");
  const signupTabBtn = document.getElementById("auth-tab-signup");
  const titleEl = document.getElementById("auth-modal-title");
  const subtitleEl = document.getElementById("auth-modal-subtitle");
  const passwordLabel = document.getElementById("auth-password-label");
  const forgotLink = document.getElementById("btn-forgot-password-link");
  const passwordInput = document.getElementById("auth-password");
  const passwordRulesBox = document.getElementById("signup-password-rules");
  const consentRow = document.getElementById("signup-consent-row");
  const submitBtn = document.getElementById("btn-email-submit");
  const msgEl = document.getElementById("auth-msg");

  if (loginTabBtn) {
    loginTabBtn.setAttribute("aria-selected", String(!isSignup));
    loginTabBtn.className = !isSignup
      ? "px-3.5 py-1.5 rounded-md text-xs font-medium bg-white/[0.09] text-white transition cursor-pointer"
      : "px-3.5 py-1.5 rounded-md text-xs font-medium text-zinc-400 hover:text-zinc-200 transition cursor-pointer";
  }
  if (signupTabBtn) {
    signupTabBtn.setAttribute("aria-selected", String(isSignup));
    signupTabBtn.className = isSignup
      ? "px-3.5 py-1.5 rounded-md text-xs font-medium bg-white/[0.09] text-white transition cursor-pointer"
      : "px-3.5 py-1.5 rounded-md text-xs font-medium text-zinc-400 hover:text-zinc-200 transition cursor-pointer";
  }

  if (titleEl) {
    titleEl.textContent = isSignup
      ? "Create your LeeIQ account"
      : "Sign in to LeeIQ";
  }
  if (subtitleEl) {
    subtitleEl.textContent = isSignup
      ? "Track debugging stats, streaks, XP, and solved real-world bugs."
      : "Save streaks, claim score points, and track your debugging history.";
  }
  if (passwordLabel) {
    passwordLabel.innerHTML = isSignup
      ? 'Password <span class="text-zinc-500 font-normal">(strong password required)</span>'
      : "Password";
  }
  if (forgotLink) {
    forgotLink.classList.toggle("hidden", isSignup);
  }
  if (passwordInput) {
    passwordInput.autocomplete = isSignup ? "new-password" : "current-password";
    passwordInput.placeholder = isSignup
      ? "Create a strong password"
      : "Enter your password";
    passwordInput.required = true;
    if (isSignup) {
      passwordInput.setAttribute("minlength", "8");
    } else {
      passwordInput.removeAttribute("minlength");
    }
  }
  if (passwordRulesBox) {
    passwordRulesBox.classList.toggle("hidden", !isSignup);
  }
  if (consentRow) {
    consentRow.classList.toggle("hidden", !isSignup);
  }
  if (submitBtn) {
    submitBtn.textContent = isSignup ? "Create Free Account" : "Log In";
  }
  if (msgEl) {
    msgEl.textContent = "";
  }
  hideUnconfirmedLoginBox();
  setAuthPasswordError("");
  resetAuthPasswordVisibility("auth-password", "toggle-auth-password");
  resetSignupConsentCheckbox();
  updateAuthFormValidity({ showEmailError: _authEmailTouched });
}

function openAuthModal(tabOrMsg = "login", noticeMsg = "") {
  const isTabKeyword = tabOrMsg === "login" || tabOrMsg === "signup";
  const targetTab = tabOrMsg === "signup" ? "signup" : "login";
  const resolvedNotice =
    typeof noticeMsg === "string" && noticeMsg.trim()
      ? noticeMsg.trim()
      : !isTabKeyword && typeof tabOrMsg === "string"
        ? tabOrMsg.trim()
        : "";

  _authEmailTouched = false;
  _isAuthSubmitting = false;
  _holdAuthModalClose = false;
  if (_otpSuccessRedirectTimer) {
    clearTimeout(_otpSuccessRedirectTimer);
    _otpSuccessRedirectTimer = null;
  }
  if (_resetSuccessRedirectTimer) {
    clearTimeout(_resetSuccessRedirectTimer);
    _resetSuccessRedirectTimer = null;
  }
  resetForgotAndResetViews();
  const emailInput = document.getElementById("auth-email");
  const passwordInput = document.getElementById("auth-password");
  if (emailInput) emailInput.value = "";
  if (passwordInput) passwordInput.value = "";
  document.getElementById("auth-modal")?.classList.remove("hidden");
  switchAuthTab(targetTab);
  if (resolvedNotice) {
    const msgEl = document.getElementById("auth-msg");
    if (msgEl) {
      msgEl.textContent = resolvedNotice;
      msgEl.className = "text-xs text-amber-300 mt-1 text-center min-h-[16px]";
    }
  }
  setTimeout(() => {
    document.getElementById("auth-email")?.focus();
  }, 30);
}

function closeAuthModal() {
  _holdAuthModalClose = false;
  _isAuthSubmitting = false;
  _authEmailTouched = false;
  if (_otpSuccessRedirectTimer) {
    clearTimeout(_otpSuccessRedirectTimer);
    _otpSuccessRedirectTimer = null;
  }
  if (_resetSuccessRedirectTimer) {
    clearTimeout(_resetSuccessRedirectTimer);
    _resetSuccessRedirectTimer = null;
  }
  stopOtpResendCooldown();
  clearOtpInputs("#otp-inputs .otp-digit-input");
  setAuthStatusMessage("auth-otp-msg", "");
  resetForgotAndResetViews();
  hideUnconfirmedLoginBox();
  setAuthPasswordError("");
  resetAuthPasswordVisibility("auth-password", "toggle-auth-password");
  const passwordInput = document.getElementById("auth-password");
  if (passwordInput) passwordInput.value = "";
  setAuthModalView("credentials");
  document.getElementById("auth-modal")?.classList.add("hidden");
  resetSignupConsentCheckbox();
}

function initAuthModalListeners() {
  const emailInput = document.getElementById("auth-email");
  const passwordInput = document.getElementById("auth-password");
  const consentBox = document.getElementById("signup-terms-consent");
  const forgotEmailInput = document.getElementById("auth-forgot-email");
  const resetNewPwInput = document.getElementById("reset-new-password");
  const resetConfirmPwInput = document.getElementById("reset-confirm-password");

  if (emailInput && !emailInput.dataset.boundAuth) {
    emailInput.dataset.boundAuth = "1";
    emailInput.addEventListener("input", () => {
      hideUnconfirmedLoginBox();
      const msgEl = document.getElementById("auth-msg");
      if (msgEl && !msgEl.textContent.includes("Terms of Service")) {
        msgEl.textContent = "";
      }
      updateAuthFormValidity({ showEmailError: _authEmailTouched });
    });
    emailInput.addEventListener("blur", () => {
      const normalized = normalizeAuthEmail(emailInput.value);
      if (emailInput.value !== normalized) {
        emailInput.value = normalized;
      }
      if (normalized.length > 0) {
        _authEmailTouched = true;
      }
      updateAuthFormValidity({ showEmailError: _authEmailTouched });
    });
  }

  if (passwordInput && !passwordInput.dataset.boundAuth) {
    passwordInput.dataset.boundAuth = "1";
    passwordInput.addEventListener("input", () => {
      setAuthPasswordError("");
      hideUnconfirmedLoginBox();
      const msgEl = document.getElementById("auth-msg");
      if (msgEl && !msgEl.textContent.includes("Terms of Service")) {
        msgEl.textContent = "";
      }
      updateAuthFormValidity({ showEmailError: _authEmailTouched });
    });
  }

  if (consentBox && !consentBox.dataset.boundAuth) {
    consentBox.dataset.boundAuth = "1";
    consentBox.checked = false;
    consentBox.addEventListener("change", () => {
      const labelEl = document.getElementById("signup-consent-label");
      const msgEl = document.getElementById("auth-msg");
      if (consentBox.checked) {
        if (labelEl) {
          labelEl.classList.remove(
            "border-rose-500/60",
            "bg-rose-500/10",
            "text-rose-200",
          );
          labelEl.classList.add("border-transparent", "text-zinc-400");
        }
        if (msgEl && msgEl.textContent.includes("Terms of Service")) {
          msgEl.textContent = "";
        }
      }
    });
  }

  if (forgotEmailInput && !forgotEmailInput.dataset.boundForgot) {
    forgotEmailInput.dataset.boundForgot = "1";
    forgotEmailInput.addEventListener("input", () => {
      setAuthStatusMessage("auth-forgot-msg", "");
      if (_forgotEmailTouched) {
        updateEmailFieldUI({
          inputId: "auth-forgot-email",
          errId: "auth-forgot-email-error",
          showError: true,
        });
      } else {
        setFieldError("auth-forgot-email", "auth-forgot-email-error", "");
      }
    });
    forgotEmailInput.addEventListener("blur", () => {
      const normalized = normalizeAuthEmail(forgotEmailInput.value);
      if (forgotEmailInput.value !== normalized) {
        forgotEmailInput.value = normalized;
      }
      if (normalized.length > 0) {
        _forgotEmailTouched = true;
      }
      updateEmailFieldUI({
        inputId: "auth-forgot-email",
        errId: "auth-forgot-email-error",
        showError: _forgotEmailTouched,
      });
    });
  }

  if (resetNewPwInput && !resetNewPwInput.dataset.boundReset) {
    resetNewPwInput.dataset.boundReset = "1";
    resetNewPwInput.addEventListener("input", () => {
      setFieldError("reset-new-password", "reset-new-password-error", "");
      setAuthStatusMessage("auth-reset-msg", "");
      updatePasswordStrengthUI(resetNewPwInput.value, "reset-pw");
      const confirmVal = resetConfirmPwInput?.value || "";
      if (confirmVal) {
        setFieldError(
          "reset-confirm-password",
          "reset-confirm-error",
          resetNewPwInput.value === confirmVal ? "" : "Passwords do not match.",
        );
      }
    });
  }

  if (resetConfirmPwInput && !resetConfirmPwInput.dataset.boundReset) {
    resetConfirmPwInput.dataset.boundReset = "1";
    resetConfirmPwInput.addEventListener("input", () => {
      setAuthStatusMessage("auth-reset-msg", "");
      const newVal = resetNewPwInput?.value || "";
      const confirmVal = resetConfirmPwInput.value;
      if (!confirmVal || newVal === confirmVal) {
        setFieldError("reset-confirm-password", "reset-confirm-error", "");
      } else {
        setFieldError(
          "reset-confirm-password",
          "reset-confirm-error",
          "Passwords do not match.",
        );
      }
    });
  }

  bindOtpInputGroup(getOtpInputs("#otp-inputs .otp-digit-input"), {
    onSync: syncOtpVerifyButtonState,
    onEnter: (e) => {
      if (/^\d{6}$/.test(getOtpCodeValue("#otp-inputs .otp-digit-input"))) {
        e.preventDefault();
        document.getElementById("btn-verify-otp")?.click();
      }
    },
  });

  bindOtpInputGroup(getOtpInputs("#reset-otp-inputs .reset-otp-digit-input"), {
    onSync: () => {
      setAuthStatusMessage("auth-reset-msg", "");
    },
    onEnter: (e) => {
      if (
        /^\d{6}$/.test(
          getOtpCodeValue("#reset-otp-inputs .reset-otp-digit-input"),
        )
      ) {
        e.preventDefault();
        document.getElementById("reset-new-password")?.focus();
      }
    },
  });
}

function validateSignupLegalConsent() {
  if (activeAuthTab !== "signup") return true;
  const checkbox = document.getElementById("signup-terms-consent");
  const labelEl = document.getElementById("signup-consent-label");
  const msgEl = document.getElementById("auth-msg");
  if (checkbox && checkbox.checked) {
    clearSignupConsentHighlight();
    return true;
  }
  if (labelEl) {
    labelEl.classList.remove("border-transparent", "text-zinc-400");
    labelEl.classList.add(
      "border-rose-500/60",
      "bg-rose-500/10",
      "text-rose-200",
    );
  }
  if (msgEl) {
    msgEl.className = "text-[11px] text-center text-rose-400 leading-relaxed";
    msgEl.textContent =
      "Please agree to the Terms of Service and Privacy Policy to create an account.";
  }
  checkbox?.focus();
  return false;
}

// ─── 7. AUTH: OAUTH + EMAIL / PASSWORD / OTP ─────────────────────────────────
function isLandingPage() {
  const p = window.location.pathname || "/";
  return p === "/" || p.endsWith("/index.html") || p === "index.html";
}

const OAUTH_REDIRECT_FLAG_KEY = "leeiq_pending_oauth_redirect";

function hasOAuthCallbackParams() {
  try {
    const combined = `${window.location?.search || ""}${window.location?.hash || ""}`;
    return /(?:^|[?&#])(?:access_token|refresh_token|code)=/i.test(combined);
  } catch (_) {
    return false;
  }
}

function getCurrentAuthRedirectUrl() {
  if (isLandingPage()) {
    return new URL("problem-directory.html", window.location.href).href;
  }
  return (
    window.location.origin + window.location.pathname + window.location.search
  );
}

async function loginWithOAuth(provider) {
  if (activeAuthTab === "signup") {
    if (!validateSignupLegalConsent()) return;
    try {
      sessionStorage.setItem(
        "lintiq_pending_terms_acceptance",
        JSON.stringify({
          terms_accepted: true,
          terms_accepted_at: new Date().toISOString(),
        }),
      );
    } catch (_) {}
  }
  try {
    if (isLandingPage()) {
      sessionStorage.setItem(OAUTH_REDIRECT_FLAG_KEY, "1");
    } else {
      sessionStorage.removeItem(OAUTH_REDIRECT_FLAG_KEY);
    }
  } catch (_) {}
  const { error } = await supabaseClient.auth.signInWithOAuth({
    provider,
    options: { redirectTo: getCurrentAuthRedirectUrl() },
  });
  if (error) {
    try {
      sessionStorage.removeItem(OAUTH_REDIRECT_FLAG_KEY);
    } catch (_) {}
    showToast(`${provider} sign-in error: ${error.message}`, "error");
  }
}

async function handleEmailAuth(event) {
  event.preventDefault();
  const emailInput = document.getElementById("auth-email");
  const password = document.getElementById("auth-password")?.value || "";
  const msgEl = document.getElementById("auth-msg");
  const btn = document.getElementById("btn-email-submit");

  _authEmailTouched = true;
  hideUnconfirmedLoginBox();

  const { emailCheck, pwEval } = updateAuthFormValidity({
    showEmailError: true,
  });
  if (emailInput && emailInput.value !== emailCheck.email) {
    emailInput.value = emailCheck.email;
  }

  if (!emailCheck.valid) {
    if (msgEl) {
      msgEl.className = "text-[11px] text-center text-rose-400";
      msgEl.textContent = emailCheck.error;
    }
    emailInput?.focus();
    return;
  }

  const email = emailCheck.email;

  if (activeAuthTab === "signup") {
    if (!pwEval.valid) {
      if (msgEl) {
        msgEl.className = "text-[11px] text-center text-rose-400";
        msgEl.textContent =
          "Please meet all strong password requirements above.";
      }
      document.getElementById("auth-password")?.focus();
      return;
    }
    if (!validateSignupLegalConsent()) return;

    _isAuthSubmitting = true;
    btn.disabled = true;
    btn.textContent = "Creating account...";
    if (msgEl) {
      msgEl.className = "text-[11px] text-center text-zinc-400";
      msgEl.textContent = "";
    }

    const acceptedAt = new Date().toISOString();
    let data = null;
    let error = null;
    try {
      const res = await supabaseClient.auth.signUp({
        email,
        password,
        options: {
          data: {
            terms_accepted: true,
            terms_accepted_at: acceptedAt,
          },
          emailRedirectTo: getCurrentAuthRedirectUrl(),
        },
      });
      data = res.data;
      error = res.error;
    } catch (err) {
      error = { message: err?.message || "Network error creating account." };
    }

    _isAuthSubmitting = false;
    btn.textContent = "Create Free Account";
    updateAuthFormValidity({ showEmailError: true });

    if (error) {
      const formatted = formatSupabaseAuthError(error, "signup");
      if (msgEl) {
        msgEl.className = "text-[11px] text-center text-rose-400";
        msgEl.textContent = formatted.message;
      }
      return;
    }

    if (
      data?.user &&
      Array.isArray(data.user.identities) &&
      data.user.identities.length === 0
    ) {
      if (msgEl) {
        msgEl.className = "text-[11px] text-center text-rose-400";
        msgEl.textContent =
          "An account with this email already exists. Try logging in instead.";
      }
      return;
    }

    if (data?.session) {
      const createdUid = data.user?.id || data.session?.user?.id || null;
      if (createdUid) identifyPostHogUser(createdUid);
      const signupUser = data.user || data.session?.user || (createdUid ? { id: createdUid } : null);
      if (signupUser) {
        trackSignupCompletedIfEligible(signupUser, { hasSessionFlag: true, explicitMethod: "email" });
      } else {
        trackEvent("signup_completed", { method: "email" });
      }
      if (msgEl) {
        msgEl.className = "text-[11px] text-center text-emerald-400";
        msgEl.textContent = "Account created! Signing you in...";
      }
      currentSession = data.session;
      currentUser = data.session.user || data.user || currentUser;
      updateAuthUI(currentUser);
      if (isLandingPage()) {
        window.location.replace("problem-directory.html");
      }
      return;
    }

    showOtpVerificationStep(email, {
      startCooldown: true,
      message: "Enter the 6-digit code sent to your inbox.",
      messageType: "info",
    });
    return;
  }

  if (!password) {
    setAuthPasswordError("Please enter your password.");
    if (msgEl) {
      msgEl.className = "text-[11px] text-center text-rose-400";
      msgEl.textContent = "Please enter your password.";
    }
    document.getElementById("auth-password")?.focus();
    return;
  }
  setAuthPasswordError("");

  _isAuthSubmitting = true;
  btn.disabled = true;
  btn.textContent = "Logging in...";
  if (msgEl) {
    msgEl.className = "text-[11px] text-center text-zinc-400";
    msgEl.textContent = "";
  }

  let loginData = null;
  let authError = null;
  try {
    const res = await supabaseClient.auth.signInWithPassword({
      email,
      password,
    });
    loginData = res.data;
    authError = res.error;
  } catch (err) {
    authError = { message: err?.message || "Network error during sign-in." };
  }

  _isAuthSubmitting = false;
  btn.disabled = false;
  btn.textContent = "Log In";

  if (authError) {
    const formatted = formatSupabaseAuthError(authError, "login");
    if (formatted.isUnconfirmed) {
      pendingUnconfirmedEmail = email;
      if (msgEl) {
        msgEl.className = "text-[11px] text-center text-amber-300";
        msgEl.textContent = formatted.message;
      }
      document
        .getElementById("auth-unconfirmed-box")
        ?.classList.remove("hidden");
    } else if (msgEl) {
      msgEl.className = "text-[11px] text-center text-rose-400";
      msgEl.textContent = formatted.message;
    }
    return;
  }

  if (loginData?.session || loginData?.user) {
    currentSession = loginData.session || currentSession;
    currentUser = loginData.session?.user || loginData.user || currentUser;
    updateAuthUI(currentUser);
    if (isLandingPage()) {
      window.location.replace("problem-directory.html");
    }
  }
}

async function resendAndOpenOtpFromLogin() {
  const email = normalizeAuthEmail(
    pendingUnconfirmedEmail ||
      document.getElementById("auth-email")?.value ||
      "",
  );
  const resendBtn = document.getElementById("btn-unconfirmed-resend");
  const msgEl = document.getElementById("auth-msg");
  if (!email) return;

  if (resendBtn) {
    resendBtn.disabled = true;
    resendBtn.textContent = "Sending OTP...";
  }

  let resendError = null;
  try {
    const res = await supabaseClient.auth.resend({
      type: "signup",
      email,
    });
    resendError = res.error;
  } catch (err) {
    resendError = {
      message: err?.message || "Could not resend verification code.",
    };
  }

  if (resendBtn) {
    resendBtn.disabled = false;
    resendBtn.textContent = "Resend OTP & Verify Email";
  }

  if (resendError) {
    const formatted = formatSupabaseAuthError(resendError, "resend");
    if (formatted.isRateLimit) {
      hideUnconfirmedLoginBox();
      showOtpVerificationStep(email, {
        startCooldown: true,
        message:
          "A code was recently sent. Enter your 6-digit code or wait to resend.",
        messageType: "info",
      });
      return;
    }
    if (msgEl) {
      msgEl.className = "text-[11px] text-center text-rose-400";
      msgEl.textContent = formatted.message;
    }
    return;
  }

  hideUnconfirmedLoginBox();
  showOtpVerificationStep(email, {
    startCooldown: true,
    message: "Verification code sent! Check your inbox.",
    messageType: "success",
  });
}

async function handleOtpVerifySubmit(event) {
  event.preventDefault();
  const token = getOtpCodeValue();
  const otpMsgEl = document.getElementById("auth-otp-msg");
  const verifyBtn = document.getElementById("btn-verify-otp");
  const backBtn = document.getElementById("btn-otp-back");

  if (!pendingOtpEmail || !/^\d{6}$/.test(token)) {
    if (otpMsgEl) {
      otpMsgEl.className =
        "text-[11px] text-center text-rose-400 leading-relaxed min-h-[1rem]";
      otpMsgEl.textContent = "Please enter the full 6-digit verification code.";
    }
    return;
  }

  _holdAuthModalClose = true;
  if (verifyBtn) {
    verifyBtn.disabled = true;
    verifyBtn.textContent = "Verifying...";
  }
  if (backBtn) backBtn.disabled = true;
  if (otpMsgEl) {
    otpMsgEl.className =
      "text-[11px] text-center text-zinc-400 leading-relaxed min-h-[1rem]";
    otpMsgEl.textContent = "";
  }

  let data = null;
  let error = null;
  try {
    const res = await supabaseClient.auth.verifyOtp({
      email: pendingOtpEmail,
      token,
      type: "signup",
    });
    data = res.data;
    error = res.error;
  } catch (err) {
    error = { message: err?.message || "Network error verifying code." };
  }

  if (error) {
    _holdAuthModalClose = false;
    if (backBtn) backBtn.disabled = false;
    if (verifyBtn) {
      verifyBtn.textContent = "Verify Code";
      syncOtpVerifyButtonState();
    }
    const formatted = formatSupabaseAuthError(error, "otp");
    if (otpMsgEl) {
      otpMsgEl.className =
        "text-[11px] text-center text-rose-400 leading-relaxed min-h-[1rem]";
      otpMsgEl.textContent = formatted.message;
    }
    getOtpInputs()[0]?.focus();
    return;
  }

  stopOtpResendCooldown();
  getOtpInputs().forEach((inp) => {
    inp.disabled = true;
  });
  if (verifyBtn) {
    verifyBtn.disabled = true;
    verifyBtn.textContent = "Verified ✓";
  }
  if (otpMsgEl) {
    otpMsgEl.className =
      "text-[11px] text-center text-emerald-400 font-medium leading-relaxed min-h-[1rem]";
    otpMsgEl.textContent = "Email verified! Signing you into LeeIQ...";
  }

  if (data?.session) {
    currentSession = data.session;
    currentUser = data.session.user || data.user || currentUser;
  } else if (data?.user) {
    currentUser = data.user;
  }

  const verifiedUid = data?.user?.id || data?.session?.user?.id || currentUser?.id || null;
  if (verifiedUid) identifyPostHogUser(verifiedUid);
  const verifiedSignupUser = data?.user || data?.session?.user || currentUser || (verifiedUid ? { id: verifiedUid } : null);
  if (verifiedSignupUser) {
    trackSignupCompletedIfEligible(verifiedSignupUser, { hasSessionFlag: true, explicitMethod: "email_otp" });
  } else {
    trackEvent("signup_completed", { method: "email_otp" });
  }

  _otpSuccessRedirectTimer = setTimeout(() => {
    _otpSuccessRedirectTimer = null;
    _holdAuthModalClose = false;
    const verifiedUser = data?.user || data?.session?.user || currentUser;
    if (verifiedUser) {
      updateAuthUI(verifiedUser);
      showToast("Email verified! Welcome to LeeIQ.", "success");
      if (isLandingPage()) {
        window.location.replace("problem-directory.html");
      }
    } else {
      closeAuthModal();
    }
  }, 850);
}

async function handleResendOtp() {
  if (_otpResendSeconds > 0 || !pendingOtpEmail) return;
  const resendBtn = document.getElementById("btn-resend-otp");
  const otpMsgEl = document.getElementById("auth-otp-msg");

  if (resendBtn) {
    resendBtn.disabled = true;
    resendBtn.textContent = "Sending...";
  }

  let error = null;
  try {
    const res = await supabaseClient.auth.resend({
      type: "signup",
      email: pendingOtpEmail,
    });
    error = res.error;
  } catch (err) {
    error = { message: err?.message || "Failed to resend code." };
  }

  if (error) {
    const formatted = formatSupabaseAuthError(error, "resend");
    if (otpMsgEl) {
      otpMsgEl.className =
        "text-[11px] text-center text-rose-400 leading-relaxed min-h-[1rem]";
      otpMsgEl.textContent = formatted.message;
    }
    if (formatted.isRateLimit) {
      startOtpResendCooldown(60);
    } else if (resendBtn) {
      resendBtn.disabled = false;
      resendBtn.textContent = "Resend OTP";
    }
    return;
  }

  if (otpMsgEl) {
    otpMsgEl.className =
      "text-[11px] text-center text-emerald-400 leading-relaxed min-h-[1rem]";
    otpMsgEl.textContent = "A new 6-digit verification code was sent.";
  }
  clearOtpInputs();
  startOtpResendCooldown(60);
  getOtpInputs()[0]?.focus();
}

async function handleForgotPasswordSubmit(event) {
  event.preventDefault();
  if (_isForgotSubmitting) return;

  const emailInput = document.getElementById("auth-forgot-email");
  const submitBtn = document.getElementById("btn-forgot-submit");
  const backBtn = document.getElementById("btn-forgot-back-login");

  _forgotEmailTouched = true;
  const emailCheck = updateEmailFieldUI({
    inputId: "auth-forgot-email",
    errId: "auth-forgot-email-error",
    showError: true,
  });
  if (emailInput && emailInput.value !== emailCheck.email) {
    emailInput.value = emailCheck.email;
  }

  if (!emailCheck.valid) {
    setAuthStatusMessage("auth-forgot-msg", emailCheck.error, "error");
    emailInput?.focus();
    return;
  }

  _isForgotSubmitting = true;
  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = "Sending code...";
  }
  if (backBtn) backBtn.disabled = true;
  setAuthStatusMessage("auth-forgot-msg", "");

  let error = null;
  try {
    const res = await supabaseClient.auth.resetPasswordForEmail(
      emailCheck.email,
    );
    error = res.error;
  } catch (err) {
    error = { message: err?.message || "Network error sending reset code." };
  }

  _isForgotSubmitting = false;
  if (submitBtn) {
    submitBtn.disabled = false;
    submitBtn.textContent = "Send Reset Code";
  }
  if (backBtn) backBtn.disabled = false;

  if (error) {
    const formatted = formatSupabaseAuthError(error, "recovery");
    setAuthStatusMessage("auth-forgot-msg", formatted.message, "error");
    return;
  }

  showResetPasswordView(emailCheck.email, {
    startCooldown: true,
    message: "Reset code sent! Check your inbox.",
    messageType: "success",
  });
}

async function handleResendResetOtp() {
  if (_resetResendSeconds > 0 || !pendingResetEmail) return;
  const resendBtn = document.getElementById("btn-reset-resend-otp");

  if (resendBtn) {
    resendBtn.disabled = true;
    resendBtn.textContent = "Sending...";
  }

  let error = null;
  try {
    const res =
      await supabaseClient.auth.resetPasswordForEmail(pendingResetEmail);
    error = res.error;
  } catch (err) {
    error = { message: err?.message || "Network error resending reset code." };
  }

  if (error) {
    const formatted = formatSupabaseAuthError(error, "recovery");
    setAuthStatusMessage("auth-reset-msg", formatted.message, "error");
    if (formatted.isRateLimit) {
      startResetResendCooldown(60);
    } else if (resendBtn) {
      resendBtn.disabled = false;
      resendBtn.textContent = "Resend Code";
    }
    return;
  }

  _recoveryOtpVerifiedEmail = "";
  _recoveryOtpVerifiedToken = "";
  clearOtpInputs("#reset-otp-inputs .reset-otp-digit-input");
  setAuthStatusMessage(
    "auth-reset-msg",
    "A new 6-digit reset code was sent.",
    "success",
  );
  startResetResendCooldown(60);
  getOtpInputs("#reset-otp-inputs .reset-otp-digit-input")[0]?.focus();
}

async function handleResetPasswordSubmit(event) {
  event.preventDefault();
  if (_isResetSubmitting) return;

  const otpSelector = "#reset-otp-inputs .reset-otp-digit-input";
  const token = getOtpCodeValue(otpSelector);
  const newPassword =
    document.getElementById("reset-new-password")?.value || "";
  const confirmPassword =
    document.getElementById("reset-confirm-password")?.value || "";
  const submitBtn = document.getElementById("btn-reset-submit");
  const changeEmailBtn = document.getElementById("btn-reset-change-email");

  if (!pendingResetEmail || !/^\d{6}$/.test(token)) {
    setAuthStatusMessage(
      "auth-reset-msg",
      "Please enter the full 6-digit reset code.",
      "error",
    );
    const firstEmpty = getOtpInputs(otpSelector).find((el) => !el.value.trim());
    (firstEmpty || getOtpInputs(otpSelector)[0])?.focus();
    return;
  }

  const pwEval = updatePasswordStrengthUI(newPassword, "reset-pw");
  if (!pwEval.valid) {
    setFieldError(
      "reset-new-password",
      "reset-new-password-error",
      "Please meet all strong password requirements.",
    );
    setAuthStatusMessage(
      "auth-reset-msg",
      "Please meet all strong password requirements.",
      "error",
    );
    document.getElementById("reset-new-password")?.focus();
    return;
  }
  setFieldError("reset-new-password", "reset-new-password-error", "");

  if (newPassword !== confirmPassword) {
    setFieldError(
      "reset-confirm-password",
      "reset-confirm-error",
      "Passwords do not match.",
    );
    setAuthStatusMessage("auth-reset-msg", "Passwords do not match.", "error");
    document.getElementById("reset-confirm-password")?.focus();
    return;
  }
  setFieldError("reset-confirm-password", "reset-confirm-error", "");

  _isResetSubmitting = true;
  _holdAuthModalClose = true;
  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = "Updating password...";
  }
  if (changeEmailBtn) changeEmailBtn.disabled = true;
  setAuthStatusMessage("auth-reset-msg", "");

  let verifyData = null;
  let verifyError = null;
  const alreadyVerified =
    _recoveryOtpVerifiedEmail === pendingResetEmail &&
    _recoveryOtpVerifiedToken === token;

  if (!alreadyVerified) {
    try {
      const res = await supabaseClient.auth.verifyOtp({
        email: pendingResetEmail,
        token,
        type: "recovery",
      });
      verifyData = res.data;
      verifyError = res.error;
    } catch (err) {
      verifyError = {
        message: err?.message || "Network error verifying reset code.",
      };
    }

    if (verifyError) {
      _isResetSubmitting = false;
      _holdAuthModalClose = false;
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = "Update Password";
      }
      if (changeEmailBtn) changeEmailBtn.disabled = false;
      const formatted = formatSupabaseAuthError(verifyError, "recovery");
      setAuthStatusMessage("auth-reset-msg", formatted.message, "error");
      getOtpInputs(otpSelector)[0]?.focus();
      return;
    }

    _recoveryOtpVerifiedEmail = pendingResetEmail;
    _recoveryOtpVerifiedToken = token;
  }

  let updateData = null;
  let updateError = null;
  try {
    const res = await supabaseClient.auth.updateUser({
      password: newPassword,
    });
    updateData = res.data;
    updateError = res.error;
  } catch (err) {
    updateError = {
      message: err?.message || "Network error updating password.",
    };
  }

  if (updateError) {
    _isResetSubmitting = false;
    _holdAuthModalClose = false;
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = "Update Password";
    }
    if (changeEmailBtn) changeEmailBtn.disabled = false;
    const formatted = formatSupabaseAuthError(updateError, "recovery");
    setAuthStatusMessage("auth-reset-msg", formatted.message, "error");
    document.getElementById("reset-new-password")?.focus();
    return;
  }

  _isResetSubmitting = false;
  stopResetResendCooldown();
  getOtpInputs(otpSelector).forEach((inp) => {
    inp.disabled = true;
  });
  const resetNewPw = document.getElementById("reset-new-password");
  const resetConfirmPw = document.getElementById("reset-confirm-password");
  if (resetNewPw) resetNewPw.disabled = true;
  if (resetConfirmPw) resetConfirmPw.disabled = true;
  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = "Updated ✓";
  }
  setAuthStatusMessage(
    "auth-reset-msg",
    "Password updated! Signing you in...",
    "success",
  );

  if (verifyData?.session) {
    currentSession = verifyData.session;
    currentUser =
      updateData?.user ||
      verifyData.session.user ||
      verifyData.user ||
      currentUser;
  } else if (updateData?.user || verifyData?.user) {
    currentUser = updateData?.user || verifyData?.user || currentUser;
  }

  _resetSuccessRedirectTimer = setTimeout(() => {
    _resetSuccessRedirectTimer = null;
    _holdAuthModalClose = false;
    const activeUser =
      updateData?.user ||
      verifyData?.user ||
      verifyData?.session?.user ||
      currentUser;
    if (activeUser) {
      updateAuthUI(activeUser);
      showToast("Password updated! You are now signed in.", "success");
    } else {
      closeAuthModal();
    }
  }, 850);
}

// ─── 8. AUTH: LOGOUT ─────────────────────────────────────────────────────────
async function logout() {
  clearUserScopedStorage();
  try {
    sessionStorage.removeItem(OAUTH_REDIRECT_FLAG_KEY);
  } catch (_) {}
  _posthogIdentifiedUserId = null;
  try {
    window.posthog?.reset();
  } catch (_) {}
  try {
    if (window.supabaseClient?.auth) {
      await window.supabaseClient.auth.signOut();
    }
  } catch (_) {}
  currentSession = null;
  currentUser = null;
  if (typeof updateAuthUI === "function") {
    updateAuthUI(null);
  }
  window.location.reload();
}

function getCustomAvatarKey() {
  const uid = currentUser?.id || localStorage.getItem("lintiq_active_user_id") || "guest";
  return `lintiq_custom_dp_${uid}`;
}

function getSavedCustomAvatar() {
  try {
    const raw = localStorage.getItem(getCustomAvatarKey()) || "";
    return sanitizeAvatarUrl(raw);
  } catch (_) {
    return "";
  }
}

function renderAvatarElement(el, fallbackText) {
  if (!el) return;
  const imgUrl = getSavedCustomAvatar();
  el.classList.add("overflow-hidden");
  if (imgUrl) {
    const img = document.createElement("img");
    img.src = imgUrl;
    img.alt = String(fallbackText || "Profile photo").slice(0, 64);
    img.className = "w-full h-full object-cover";
    el.replaceChildren(img);
  } else {
    el.textContent = fallbackText || "LQ";
  }
}

function refreshAllVisibleAvatars() {
  const initials = getInitials(getDisplayUsername(currentUser));
  renderAvatarElement(document.getElementById("header-user-avatar"), initials);
  renderAvatarElement(document.getElementById("prof-avatar-box"), initials);
  renderAvatarElement(document.getElementById("card-avatar-initials"), initials);
}

function saveCustomAvatarFromFile(file, onDone) {
  if (!file || (file.type && !file.type.startsWith("image/"))) {
    showToast("Please select a valid image file.", "warn");
    return;
  }
  const reader = new FileReader();
  reader.onerror = () => {
    showToast("Could not read selected image.", "error");
  };
  reader.onload = () => {
    const img = new Image();
    img.onerror = () => {
      showToast("Unsupported image format. Please choose PNG, JPG, or WebP.", "warn");
    };
    img.onload = () => {
      const size = 256;
      const canvas = document.createElement("canvas");
      canvas.width = size;
      canvas.height = size;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;

      const minSide = Math.min(img.width, img.height);
      const sx = Math.floor((img.width - minSide) / 2);
      const sy = Math.floor((img.height - minSide) / 2);
      ctx.drawImage(img, sx, sy, minSide, minSide, 0, 0, size, size);

      let dataUrl = "";
      try {
        dataUrl = canvas.toDataURL("image/jpeg", 0.85);
        localStorage.setItem(getCustomAvatarKey(), dataUrl);
      } catch (_) {
        showToast("Could not save photo in browser storage.", "error");
        return;
      }
      refreshAllVisibleAvatars();
      showToast("Profile photo updated.", "success");
      if (typeof onDone === "function") onDone(dataUrl);
    };
    img.src = String(reader.result || "");
  };
  reader.readAsDataURL(file);
}

function removeCustomAvatar(onDone) {
  try {
    localStorage.removeItem(getCustomAvatarKey());
  } catch (_) {}
  refreshAllVisibleAvatars();
  showToast("Profile photo removed.", "info");
  if (typeof onDone === "function") onDone();
}

window.escapeHtml = escapeHtml;
window.escapeHtmlAttr = escapeHtmlAttr;
window.sanitizeAvatarUrl = sanitizeAvatarUrl;
window.isRecentlyCreatedUser = isRecentlyCreatedUser;
window.trackSignupCompletedIfEligible = trackSignupCompletedIfEligible;
window.getSavedCustomAvatar = getSavedCustomAvatar;
window.renderAvatarElement = renderAvatarElement;
window.saveCustomAvatarFromFile = saveCustomAvatarFromFile;
window.removeCustomAvatar = removeCustomAvatar;

// ─── 9. AUTH UI UPDATE (called by navbar.js after injection) ─────────────────
function updateAuthUI(user) {
  currentUser = user || null;
  const loginBtn = document.getElementById("btn-login");
  const userProfile = document.getElementById("user-profile");
  const userDisplayName = document.getElementById("user-display-name");
  const headerAvatar = document.getElementById("header-user-avatar");
  const settingsLogoutBtn = document.getElementById("settings-logout-btn");
  const settingsLogoutDivider = document.getElementById(
    "settings-logout-divider",
  );
  const settingsPageLogoutBtn = document.getElementById(
    "settings-page-logout-btn",
  );

  if (user) {
    if (user.id) identifyPostHogUser(user.id);
    if (!_holdAuthModalClose) {
      closeAuthModal();
    }
    loginBtn?.classList.add("hidden");
    userProfile?.classList.remove("hidden");
    settingsLogoutBtn?.classList.remove("hidden");
    settingsLogoutDivider?.classList.remove("hidden");
    settingsPageLogoutBtn?.classList.remove("hidden");

    const name = getDisplayUsername(user);
    if (userDisplayName) {
      userDisplayName.textContent = name;
      userDisplayName.title = name;
    }
    if (headerAvatar) {
      renderAvatarElement(headerAvatar, getInitials(name));
    }
  } else {
    loginBtn?.classList.remove("hidden");
    userProfile?.classList.add("hidden");
    settingsLogoutBtn?.classList.add("hidden");
    settingsLogoutDivider?.classList.add("hidden");
    settingsPageLogoutBtn?.classList.add("hidden");
    const streakEl = document.getElementById("streak-count");
    if (streakEl) streakEl.textContent = "0";
    const scoreEl = document.getElementById("score-count");
    if (scoreEl) scoreEl.textContent = "0";
    const userDisplayName = document.getElementById("user-display-name");
    if (userDisplayName) {
      userDisplayName.textContent = "";
      userDisplayName.title = "";
    }
  }

  if (typeof window.syncSettingsModalAuth === "function") {
    window.syncSettingsModalAuth();
  }
}

// ─── 10. BOOTSTRAP AUTH (called by each page's main JS) ──────────────────────
function _syncPendingTermsAcceptance(user) {
  if (!user) return;
  let parsed = null;
  let hasPendingFlag = false;
  try {
    const raw = sessionStorage.getItem("lintiq_pending_terms_acceptance");
    if (raw) {
      sessionStorage.removeItem("lintiq_pending_terms_acceptance");
      parsed = JSON.parse(raw);
      hasPendingFlag = Boolean(parsed && parsed.terms_accepted === true);
    }
  } catch (_) {}

  trackSignupCompletedIfEligible(user, { hasSessionFlag: hasPendingFlag });

  try {
    if (
      hasPendingFlag &&
      !user.user_metadata?.terms_accepted &&
      supabaseClient?.auth?.updateUser
    ) {
      supabaseClient.auth
        .updateUser({
          data: {
            terms_accepted: true,
            terms_accepted_at:
              parsed.terms_accepted_at || new Date().toISOString(),
          },
        })
        .catch(() => {});
    }
  } catch (_) {}
}

let _authListenerRegistered = false;
let _initAuthInFlight = null;
let _lastAuthStateUid = undefined;
let _refreshTokenInFlight = null;
let _handlingSessionExpiry = null;

function _decodeJwtExpMs(token) {
  try {
    const parts = String(token || "").split(".");
    if (parts.length !== 3) return 0;
    const b64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = b64 + "=".repeat((4 - (b64.length % 4)) % 4);
    const json = JSON.parse(atob(padded));
    const expSec = Number(json?.exp || 0);
    return Number.isFinite(expSec) && expSec > 0 ? expSec * 1000 : 0;
  } catch (_) {
    return 0;
  }
}

function _getSessionExpiryMs(session) {
  if (!session) return 0;
  const rawExp = Number(session.expires_at || 0);
  if (Number.isFinite(rawExp) && rawExp > 0) {
    return rawExp > 1e12 ? rawExp : rawExp * 1000;
  }
  return _decodeJwtExpMs(session.access_token);
}

async function handleAuthSessionExpired({ signOut = true } = {}) {
  if (_handlingSessionExpiry) return _handlingSessionExpiry;
  _handlingSessionExpiry = (async () => {
    clearUserScopedStorage();
    _posthogIdentifiedUserId = null;
    try {
      window.posthog?.reset();
    } catch (_) {}
    if (signOut && supabaseClient?.auth?.signOut) {
      try {
        await supabaseClient.auth.signOut();
      } catch (_) {}
    }
    currentSession = null;
    currentUser = null;
    _lastAuthStateUid = null;
    updateAuthUI(null);
  })();
  try {
    await _handlingSessionExpiry;
  } finally {
    _handlingSessionExpiry = null;
  }
}

async function getValidAccessToken({ forceRefresh = false } = {}) {
  if (!supabaseClient?.auth) {
    return currentSession?.access_token || null;
  }

  let session = null;
  try {
    const { data, error } = await supabaseClient.auth.getSession();
    if (!error) {
      session = data?.session || null;
    }
  } catch (_) {
    session = null;
  }

  if (!session) {
    if (currentUser || currentSession || localStorage.getItem("lintiq_active_user_id")) {
      await handleAuthSessionExpired({ signOut: false });
    }
    return null;
  }

  const expiryMs = _getSessionExpiryMs(session);
  const nearExpiry = !expiryMs || expiryMs - Date.now() <= 60 * 1000;

  if (forceRefresh || nearExpiry || !session.access_token) {
    if (!_refreshTokenInFlight) {
      _refreshTokenInFlight = (async () => {
        try {
          const { data: refData, error: refErr } =
            await supabaseClient.auth.refreshSession();
          const refreshedSession = !refErr ? refData?.session || null : null;
          if (refreshedSession?.access_token) {
            currentSession = refreshedSession;
            currentUser = refreshedSession.user || currentUser;
            if (currentUser?.id) {
              try {
                localStorage.setItem("lintiq_active_user_id", currentUser.id);
              } catch (_) {}
            }
            updateAuthUI(currentUser);
            return refreshedSession.access_token;
          }
        } catch (_) {}
        await handleAuthSessionExpired({ signOut: true });
        return null;
      })().finally(() => {
        _refreshTokenInFlight = null;
      });
    }
    return await _refreshTokenInFlight;
  }

  currentSession = session;
  currentUser = session.user || currentUser;
  return session.access_token;
}

async function authenticatedFetch(url, options = {}, { requireAuth = false } = {}) {
  const token = await getValidAccessToken();
  if (requireAuth && !token) {
    return new Response(
      JSON.stringify({ detail: "Session expired. Please sign in again." }),
      {
        status: 401,
        headers: { "Content-Type": "application/json" },
      },
    );
  }

  const baseHeaders = { ...(options.headers || {}) };
  if (token) {
    baseHeaders["Authorization"] = `Bearer ${token}`;
  } else {
    delete baseHeaders["Authorization"];
  }

  let res = await fetch(url, { ...options, headers: baseHeaders });
  if (res.status === 401) {
    const refreshedToken = await getValidAccessToken({ forceRefresh: true });
    if (refreshedToken) {
      const retryHeaders = {
        ...baseHeaders,
        Authorization: `Bearer ${refreshedToken}`,
      };
      res = await fetch(url, { ...options, headers: retryHeaders });
      if (res.status === 401) {
        await handleAuthSessionExpired({ signOut: true });
      }
    }
  }
  return res;
}

async function initAuth() {
  if (_initAuthInFlight) {
    return _initAuthInFlight;
  }

  _initAuthInFlight = (async () => {
    let pendingOAuthRedirect = false;
    try {
      pendingOAuthRedirect =
        sessionStorage.getItem(OAUTH_REDIRECT_FLAG_KEY) === "1" ||
        hasOAuthCallbackParams();
      sessionStorage.removeItem(OAUTH_REDIRECT_FLAG_KEY);
    } catch (_) {
      pendingOAuthRedirect = hasOAuthCallbackParams();
    }

    const {
      data: { session },
    } = await supabaseClient.auth.getSession();
    currentSession = session || null;
    currentUser = session?.user || null;

    if (currentSession) {
      const validToken = await getValidAccessToken();
      if (!validToken) {
        currentSession = null;
        currentUser = null;
      } else if (typeof supabaseClient.auth.getUser === "function") {
        try {
          const { data: userData, error: userErr } =
            await supabaseClient.auth.getUser(validToken);
          if (userErr) {
            const errStatus = Number(userErr.status || 0);
            const errMsg = String(userErr.message || "").toLowerCase();
            if (
              errStatus === 401 ||
              errStatus === 403 ||
              errMsg.includes("jwt") ||
              errMsg.includes("expired") ||
              errMsg.includes("invalid") ||
              errMsg.includes("session")
            ) {
              const recovered = await getValidAccessToken({ forceRefresh: true });
              if (!recovered) {
                currentSession = null;
                currentUser = null;
              }
            }
          } else if (userData?.user) {
            currentUser = userData.user;
          }
        } catch (_) {}
      }
    } else {
      clearUserScopedStorage();
    }

    const prevUid = localStorage.getItem("lintiq_active_user_id");
    const nextUid = currentUser?.id || null;
    if (prevUid && prevUid !== nextUid) {
      clearUserScopedStorage();
    }
    if (nextUid) {
      localStorage.setItem("lintiq_active_user_id", nextUid);
      if (_lastAuthStateUid !== nextUid) {
        _syncPendingTermsAcceptance(currentUser);
      }
    }
    _lastAuthStateUid = nextUid;

    updateAuthUI(currentUser);

    if (!_authListenerRegistered) {
      _authListenerRegistered = true;
      supabaseClient.auth.onAuthStateChange((event, newSession) => {
        const previousStored = localStorage.getItem("lintiq_active_user_id");
        const previousObservedUid = _lastAuthStateUid;
        currentSession = newSession || null;
        currentUser = newSession?.user || null;
        const incomingUid = currentUser?.id || null;

        if (event === "INITIAL_SESSION" && incomingUid === previousObservedUid) {
          return;
        }

        if (
          event === "SIGNED_OUT" ||
          !newSession ||
          (previousStored && previousStored !== incomingUid)
        ) {
          clearUserScopedStorage();
          _posthogIdentifiedUserId = null;
          try {
            window.posthog?.reset();
          } catch (_) {}
        }
        if (incomingUid && incomingUid !== previousObservedUid) {
          localStorage.setItem("lintiq_active_user_id", incomingUid);
          _syncPendingTermsAcceptance(currentUser);
        }
        _lastAuthStateUid = incomingUid;

        if (
          incomingUid !== previousObservedUid ||
          event === "USER_UPDATED" ||
          event === "SIGNED_OUT" ||
          event === "TOKEN_REFRESHED"
        ) {
          updateAuthUI(currentUser);
        }
      });
    }

    if (pendingOAuthRedirect && currentUser && isLandingPage()) {
      window.location.replace("problem-directory.html");
    }

    return { user: currentUser, session: currentSession };
  })();

  try {
    return await _initAuthInFlight;
  } finally {
    _initAuthInFlight = null;
  }
}

// ─── 11. SETTINGS POPOVER DROPDOWN & JSON EXPORT (ALL PAGES) ─────────────────
function toggleSettingsDropdown(event) {
  if (event) event.stopPropagation();
  const menu = document.getElementById("settings-popover-menu");
  const btn = document.getElementById("open-settings-btn");
  if (!menu) return;
  const isOpen = !menu.classList.toggle("hidden");
  if (btn) btn.setAttribute("aria-expanded", String(isOpen));
}

function closeSettingsDropdown() {
  document.getElementById("settings-popover-menu")?.classList.add("hidden");
  document
    .getElementById("open-settings-btn")
    ?.setAttribute("aria-expanded", "false");
}

document.addEventListener("click", (e) => {
  const wrapper = document.getElementById("settings-dropdown-wrapper");
  if (wrapper && !wrapper.contains(e.target)) {
    closeSettingsDropdown();
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closeSettingsDropdown();
  }
});

const PROFILE_GITHUB_USERNAME_REGEX = /^[a-zA-Z0-9](?:[a-zA-Z0-9]|-(?=[a-zA-Z0-9])){0,38}$/;
const PROFILE_LIMITS = {
  full_name: 60,
  username: 20,
  github: 39,
  location: 80,
  bio: 120,
  website: 300,
};

function isGitHubOAuthUser(user) {
  if (!user) return false;
  const appMeta = user.app_metadata || {};
  if (String(appMeta.provider || "").toLowerCase() === "github") return true;
  if (Array.isArray(appMeta.providers) && appMeta.providers.some((p) => String(p).toLowerCase() === "github")) {
    return true;
  }
  if (Array.isArray(user.identities) && user.identities.some((id) => String(id?.provider || "").toLowerCase() === "github")) {
    return true;
  }
  return false;
}

function buildDefaultProfileSettings(user = currentUser) {
  const activeUser = user || null;
  const fullName = activeUser ? getDisplayUsername(activeUser) : "Guest Engineer";
  const email = activeUser?.email || "";
  const rawGithub = isGitHubOAuthUser(activeUser)
    ? String(activeUser?.user_metadata?.user_name || "").trim()
    : "";
  const github = rawGithub && PROFILE_GITHUB_USERNAME_REGEX.test(rawGithub) ? rawGithub : "";
  return {
    full_name: fullName.slice(0, PROFILE_LIMITS.full_name),
    username: "",
    github,
    email,
    location: "",
    bio: "LeeIQ Bug Hunter",
    website: "",
    language: "python",
  };
}

function validateProfileSettingsInput(raw = {}) {
  const cleanStr = (v) => String(v ?? "").replace(/[\x00-\x1f\x7f]/g, "").trim();
  const full_name = cleanStr(raw.full_name);
  const username = cleanStr(raw.username);
  const github = cleanStr(raw.github);
  const location = cleanStr(raw.location);
  const bio = cleanStr(raw.bio);
  const website = cleanStr(raw.website);
  const rawLang = cleanStr(raw.language).toLowerCase();
  const allowedLangs = ["python", "javascript", "typescript", "java", "cpp", "go"];
  const language = allowedLangs.includes(rawLang) ? rawLang : "python";

  const errors = {};
  if (!full_name) {
    errors.full_name = "Full Name is required.";
  } else if (full_name.length > PROFILE_LIMITS.full_name) {
    errors.full_name = `Full Name must be ${PROFILE_LIMITS.full_name} characters or fewer.`;
  }

  if (username) {
    if (!PROFILE_USERNAME_REGEX.test(username)) {
      errors.username = "Username must be 3–20 characters (letters, numbers, underscores, or hyphens only).";
    }
  }

  if (github) {
    if (github.length > PROFILE_LIMITS.github || !PROFILE_GITHUB_USERNAME_REGEX.test(github)) {
      errors.github = "GitHub username must be 1–39 letters, numbers, or single hyphens (no leading/trailing hyphen).";
    }
  }

  if (website) {
    if (website.length > PROFILE_LIMITS.website || /\s/.test(website)) {
      errors.website = "Enter a valid URL starting with https:// or http:// (no spaces).";
    } else {
      try {
        const parsed = new URL(website);
        const host = String(parsed.hostname || "").toLowerCase();
        if (
          (parsed.protocol !== "https:" && parsed.protocol !== "http:") ||
          (!host.includes(".") && host !== "localhost")
        ) {
          errors.website = "Portfolio / LinkedIn URL must start with https:// or http:// and include a valid domain.";
        }
      } catch (_) {
        errors.website = "Portfolio / LinkedIn URL must be a valid https:// or http:// URL (e.g. https://linkedin.com/in/your-profile).";
      }
    }
  }

  if (location.length > PROFILE_LIMITS.location) {
    errors.location = `Location / University must be ${PROFILE_LIMITS.location} characters or fewer.`;
  }

  if (bio.length > PROFILE_LIMITS.bio) {
    errors.bio = `Headline / Bio must be ${PROFILE_LIMITS.bio} characters or fewer.`;
  }

  return {
    valid: Object.keys(errors).length === 0,
    errors,
    cleaned: {
      full_name,
      username,
      github,
      location,
      bio: bio || "LeeIQ Bug Hunter",
      website,
      language,
    },
  };
}

function exportLintIQData() {
  const uid = currentUser?.id || "guest";
  const profileKey = `lintiq_user_profile_${uid}`;
  const prefsKey = "lintiq_editor_prefs_v1";
  const metricsKey = currentUser?.id
    ? `lintiq_user_metrics_${currentUser.id}`
    : null;

  const safeJson = (k, fallback) => {
    try {
      const raw = localStorage.getItem(k);
      return raw ? JSON.parse(raw) : fallback;
    } catch (_) {
      return fallback;
    }
  };

  const defaultProfile = buildDefaultProfileSettings(currentUser);

  const bundle = {
    exported_at: new Date().toISOString(),
    user_id: uid,
    profile: safeJson(profileKey, null) || defaultProfile,
    preferences: safeJson(prefsKey, {}),
    metrics: metricsKey ? safeJson(metricsKey, null) : null,
  };

  const blob = new Blob([JSON.stringify(bundle, null, 2)], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "leeiq-profile-backup.json";
  a.click();
  URL.revokeObjectURL(url);
}

function scheduleColdStartBanner(
  message = "Waking up debugging sandbox...",
  delayMs = 3000,
) {
  let bannerEl = null;
  let cancelled = false;
  const timer = setTimeout(() => {
    if (cancelled || typeof document === "undefined" || !document.body) return;
    bannerEl = document.getElementById("lintiq-cold-start-banner");
    if (!bannerEl) {
      bannerEl = document.createElement("div");
      bannerEl.id = "lintiq-cold-start-banner";
      bannerEl.setAttribute("role", "status");
      bannerEl.setAttribute("aria-live", "polite");
      bannerEl.style.cssText =
        "position:fixed;bottom:18px;left:50%;transform:translateX(-50%);z-index:9999;display:inline-flex;align-items:center;gap:8px;padding:8px 14px;border-radius:9999px;font-size:12px;font-weight:600;color:#fcd34d;background:rgba(15,23,42,0.92);border:1px solid rgba(251,191,36,0.35);box-shadow:0 12px 30px rgba(0,0,0,0.45);backdrop-filter:blur(12px);";
      document.body.appendChild(bannerEl);
    }
    bannerEl.textContent = message;
  }, Math.max(0, Number(delayMs) || 3000));

  return {
    cancel() {
      cancelled = true;
      clearTimeout(timer);
      const el = document.getElementById("lintiq-cold-start-banner");
      if (el) el.remove();
    },
  };
}

// ─── EXPOSE GLOBALS ──────────────────────────────────────────────────────────
window.API = API;
window.scheduleColdStartBanner = scheduleColdStartBanner;
window.initSentry = initSentry;
window.captureFrontendError = captureFrontendError;
window.parseApiJsonResponse = parseApiJsonResponse;
window.initPostHog = initPostHog;
window.trackEvent = trackEvent;
window.supabaseClient = supabaseClient;
window.currentUser = null; // Will be kept in sync via initAuth
window.currentSession = null;
window.escapeHtml = escapeHtml;
window.normalizeAppMode = normalizeAppMode;
window.getActiveMode = getActiveMode;
window.appendModeParam = appendModeParam;
window.getDisplayUsername = getDisplayUsername;
window.getInitials = getInitials;
window.showToast = showToast;
window.clearUserScopedStorage = clearUserScopedStorage;
window.getIstDateKeys = getIstDateKeys;
window.computeIstStreakFromSolveDates = computeIstStreakFromSolveDates;
window.getEffectiveLocalStreak = getEffectiveLocalStreak;
window.openAuthModal = openAuthModal;
window.closeAuthModal = closeAuthModal;
window.switchAuthTab = switchAuthTab;
window.validateSignupLegalConsent = validateSignupLegalConsent;
window.toggleAuthPasswordVisibility = toggleAuthPasswordVisibility;
window.initAuthModalListeners = initAuthModalListeners;
window.returnFromOtpStep = returnFromOtpStep;
window.handleOtpVerifySubmit = handleOtpVerifySubmit;
window.handleResendOtp = handleResendOtp;
window.resendAndOpenOtpFromLogin = resendAndOpenOtpFromLogin;
window.openForgotPasswordView = openForgotPasswordView;
window.returnToLoginFromForgot = returnToLoginFromForgot;
window.returnToForgotFromReset = returnToForgotFromReset;
window.handleForgotPasswordSubmit = handleForgotPasswordSubmit;
window.handleResendResetOtp = handleResendResetOtp;
window.handleResetPasswordSubmit = handleResetPasswordSubmit;
window.loginWithOAuth = loginWithOAuth;
window.handleEmailAuth = handleEmailAuth;
window.logout = logout;
window.updateAuthUI = updateAuthUI;
window.initAuth = initAuth;
window.getValidAccessToken = getValidAccessToken;
window.authenticatedFetch = authenticatedFetch;
window.handleAuthSessionExpired = handleAuthSessionExpired;
window.toggleTheme = toggleTheme;
window.toggleSettingsDropdown = toggleSettingsDropdown;
window.closeSettingsDropdown = closeSettingsDropdown;
window.exportLintIQData = exportLintIQData;
window.isGitHubOAuthUser = isGitHubOAuthUser;
window.buildDefaultProfileSettings = buildDefaultProfileSettings;
window.validateProfileSettingsInput = validateProfileSettingsInput;
window.formatUserHandle = formatUserHandle;
window.getSavedUserHandle = getSavedUserHandle;

// ─── TRACK CATALOG BADGE SINGLE SOURCE OF TRUTH ───────────────────────────────
const LEEIQ_CATALOG_COUNTS = Object.freeze({
  practice: 1652,
  interview: 750,
  real_world: 5,
});

function formatRoundedTrackBadge(count, suffix = "Bugs", step = 50) {
  const n = Math.max(0, Number(count || 0));
  const floored = n >= step ? Math.floor(n / step) * step : n;
  return `${floored.toLocaleString()}+ ${suffix}`;
}

const LEEIQ_TRACK_BADGES = Object.freeze({
  practice: formatRoundedTrackBadge(LEEIQ_CATALOG_COUNTS.practice, "Bugs", 50),
  interview: `${LEEIQ_CATALOG_COUNTS.interview.toLocaleString()} Timed`,
});

function syncTrackCountBadges(overrides = null) {
  const practiceLabel =
    overrides && Number(overrides.practice) > 0
      ? formatRoundedTrackBadge(overrides.practice, "Bugs", 50)
      : LEEIQ_TRACK_BADGES.practice;
  const interviewLabel =
    overrides && Number(overrides.interview) > 0
      ? `${Number(overrides.interview).toLocaleString()} Timed`
      : LEEIQ_TRACK_BADGES.interview;

  document.querySelectorAll('[data-track-badge="practice"]').forEach((el) => {
    el.textContent = practiceLabel;
  });
  document.querySelectorAll('[data-track-badge="interview"]').forEach((el) => {
    el.textContent = interviewLabel;
  });
}

function getResumeWorkspaceHref(mode = null) {
  const activeMode = normalizeAppMode(mode || getActiveMode());
  let savedId = null;
  try {
    const raw =
      localStorage.getItem(`lintiq_last_active_problem_${activeMode}`) ||
      (activeMode === "practice" ? localStorage.getItem("lintiq_last_active_problem") : null);
    if (raw) {
      const parsed = JSON.parse(raw);
      const numId = Number(parsed?.id);
      if (Number.isFinite(numId) && numId > 0 && numId < 100000) {
        savedId = numId;
      }
    }
  } catch (_) {}
  const base = `workspace.html?mode=${encodeURIComponent(activeMode)}`;
  return savedId ? `${base}&id=${encodeURIComponent(savedId)}` : base;
}

function formatDuration(seconds) {
  const raw = Number(seconds);
  if (!Number.isFinite(raw) || raw < 0) return "0s";
  const total = Math.round(raw);
  if (total < 60) return `${total}s`;
  if (total < 3600) {
    const mins = Math.floor(total / 60);
    const secs = total % 60;
    return secs > 0 ? `${mins}m ${secs}s` : `${mins}m`;
  }
  const hours = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  return `${hours}h ${String(mins).padStart(2, "0")}m`;
}

window.LEEIQ_CATALOG_COUNTS = LEEIQ_CATALOG_COUNTS;
window.LEEIQ_TRACK_BADGES = LEEIQ_TRACK_BADGES;
window.formatRoundedTrackBadge = formatRoundedTrackBadge;
window.syncTrackCountBadges = syncTrackCountBadges;
window.getResumeWorkspaceHref = getResumeWorkspaceHref;
window.formatDuration = formatDuration;

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => syncTrackCountBadges());
  } else {
    syncTrackCountBadges();
  }
}

// Keep window refs in sync when auth changes
Object.defineProperty(window, "currentUser", {
  get() {
    return currentUser;
  },
  set(v) {
    currentUser = v;
  },
  configurable: true,
});
Object.defineProperty(window, "currentSession", {
  get() {
    return currentSession;
  },
  set(v) {
    currentSession = v;
  },
  configurable: true,
});
