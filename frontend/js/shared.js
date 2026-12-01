/**
 * Lee IQ — shared.js
 * Single source of truth for: API base URL, Supabase client, Auth state,
 * login/logout handlers, display-name helpers, escapeHtml, and theme toggle.
 * Loaded on EVERY page right after tailwind-config.js + Supabase CDN.
 */

// ─── 1. API BASE URL ────────────────────────────────────────────────────────
const API = (window.location.hostname === "127.0.0.1" || window.location.hostname === "localhost")
  ? "http://127.0.0.1:8000"
  : "https://lintiq.onrender.com";

// ─── 2. SUPABASE CLIENT ─────────────────────────────────────────────────────
const SUPABASE_URL = "https://rqkymtiatlkrndsqmoys.supabase.co";
const SUPABASE_KEY = "sb_publishable_Re4QdRQd83O7RAAAAJBx4g_jc6l23_P";
const supabaseClient = window.supabase.createClient(SUPABASE_URL, SUPABASE_KEY);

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

function normalizeAppMode(rawMode) {
  const norm = String(rawMode || "").trim().toLowerCase();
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
    const rawUrlMode = String(params.get("mode") || "").trim().toLowerCase();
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
    const rawSaved = String(sessionStorage.getItem("lintiq_mode") || "").trim().toLowerCase();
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
  return (
    user.user_metadata?.full_name ||
    user.user_metadata?.user_name ||
    user.email?.split("@")[0] ||
    "Engineer"
  );
}

function getInitials(name) {
  return String(name || "LQ")
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map(p => p[0])
    .join("")
    .toUpperCase()
    .slice(0, 2) || "LQ";
}

function showToast(message, type = "info") {
  let container = document.getElementById("lintiq-toast-container");
  if (!container) {
    container = document.createElement("div");
    container.id = "lintiq-toast-container";
    container.className = "fixed bottom-4 right-4 z-[9999] flex flex-col gap-2 max-w-sm pointer-events-none";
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
  ];
  staticKeys.forEach(k => localStorage.removeItem(k));
  const toDelete = [];
  for (let i = 0; i < localStorage.length; i++) {
    const k = localStorage.key(i);
    if (k && (k.startsWith("lintiq_solved_map_") || k.startsWith("lintiq_last_active_problem_"))) {
      toDelete.push(k);
    }
  }
  toDelete.forEach(k => localStorage.removeItem(k));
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
  (timestamps || []).forEach(ts => {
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
  sorted.forEach(k => {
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
  let cursorKey = daySet.has(todayStr) ? todayStr : (daySet.has(yesterdayStr) ? yesterdayStr : null);
  while (cursorKey && daySet.has(cursorKey)) {
    currentStreak += 1;
    const prevDate = new Date(Date.parse(`${cursorKey}T00:00:00Z`) - 86400000);
    cursorKey = prevDate.toISOString().slice(0, 10);
  }

  return { currentStreak, maxStreak, lastStreakDate };
}

function getEffectiveLocalStreak() {
  const rawStreak = parseInt(localStorage.getItem("lintiq_streak") || "0", 10);
  const lastDate = (localStorage.getItem("lintiq_last_streak_date") || "").trim();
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

// ─── 6. AUTH: OPEN / CLOSE MODAL, VALIDATION & 2-STEP OTP ────────────────────
let activeAuthTab = "login";
let pendingOtpEmail = "";
let pendingUnconfirmedEmail = "";
let _authEmailTouched = false;
let _isAuthSubmitting = false;
let _otpResendSeconds = 0;
let _otpResendTimerId = null;
let _holdAuthModalClose = false;
let _otpSuccessRedirectTimer = null;

const _EMAIL_STRICT_RE =
  /^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.[a-z]{2,}$/;

function normalizeAuthEmail(rawEmail) {
  return String(rawEmail || "").trim().toLowerCase();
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
  const code = String(error?.code || "").trim().toLowerCase();
  const lower = rawMsg.toLowerCase();

  if (code === "email_not_confirmed" || lower.includes("email not confirmed")) {
    return {
      isUnconfirmed: true,
      message: "Email not confirmed yet. Please verify your email with the 6-digit code.",
    };
  }
  if (
    code === "invalid_credentials" ||
    lower.includes("invalid login credentials") ||
    lower.includes("invalid_credentials")
  ) {
    return {
      isUnconfirmed: false,
      message: "Invalid email or password. Please check your credentials and try again.",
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
      message: "An account with this email already exists. Try logging in instead.",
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
    context === "otp" &&
    (code === "otp_expired" ||
      lower.includes("expired") ||
      lower.includes("invalid") ||
      lower.includes("token"))
  ) {
    return {
      isUnconfirmed: false,
      message: "Invalid or expired 6-digit code. Check the digits or click Resend OTP.",
    };
  }
  return {
    isUnconfirmed: false,
    message: rawMsg || "Authentication failed. Please try again.",
  };
}

function updatePasswordStrengthUI() {
  const pw = document.getElementById("auth-password")?.value || "";
  const evalResult = evaluatePasswordStrength(pw);

  const ruleMap = [
    ["pw-rule-length", evalResult.rules.length],
    ["pw-rule-upper", evalResult.rules.upper],
    ["pw-rule-lower", evalResult.rules.lower],
    ["pw-rule-number", evalResult.rules.number],
    ["pw-rule-special", evalResult.rules.special],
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
  const labelEl = document.getElementById("pw-strength-label");
  if (labelEl) {
    labelEl.textContent = tier.label;
    labelEl.className = `font-semibold ${tier.text}`;
  }

  for (let i = 1; i <= 5; i += 1) {
    const bar = document.getElementById(`pw-bar-${i}`);
    if (!bar) continue;
    bar.className = `h-1 rounded-full transition-colors ${
      evalResult.score >= i ? tier.bar : "bg-white/[0.08]"
    }`;
  }

  return evalResult;
}

function updateEmailFieldUI({ showError = _authEmailTouched } = {}) {
  const emailInput = document.getElementById("auth-email");
  const emailErrEl = document.getElementById("auth-email-error");
  const res = validateAuthEmail(emailInput?.value || "");

  if (emailErrEl) {
    const shouldShow = Boolean(showError && !res.valid);
    emailErrEl.textContent = shouldShow ? res.error : "";
    emailErrEl.classList.toggle("hidden", !shouldShow);
  }
  if (emailInput) {
    const hasError = Boolean(showError && !res.valid);
    emailInput.classList.toggle("border-rose-500/60", hasError);
    emailInput.classList.toggle("border-white/[0.08]", !hasError);
  }
  return res;
}

function updateAuthFormValidity({ showEmailError = _authEmailTouched } = {}) {
  const emailCheck = updateEmailFieldUI({ showError: showEmailError });
  const pwEval = updatePasswordStrengthUI();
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

function resetAuthPasswordVisibility() {
  const input = document.getElementById("auth-password");
  const toggleBtn = document.getElementById("toggle-auth-password");
  const eyeOpen = document.getElementById("auth-pw-eye-open");
  const eyeClosed = document.getElementById("auth-pw-eye-closed");
  if (input) input.type = "password";
  if (toggleBtn) {
    toggleBtn.setAttribute("aria-label", "Show password");
    toggleBtn.setAttribute("aria-pressed", "false");
  }
  eyeOpen?.classList.remove("hidden");
  eyeClosed?.classList.add("hidden");
}

function toggleAuthPasswordVisibility() {
  const input = document.getElementById("auth-password");
  const toggleBtn = document.getElementById("toggle-auth-password");
  const eyeOpen = document.getElementById("auth-pw-eye-open");
  const eyeClosed = document.getElementById("auth-pw-eye-closed");
  if (!input) return;
  const showing = input.type === "text";
  input.type = showing ? "password" : "text";
  if (toggleBtn) {
    toggleBtn.setAttribute("aria-label", showing ? "Show password" : "Hide password");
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

function getOtpInputs() {
  return Array.from(document.querySelectorAll("#otp-inputs .otp-digit-input"));
}

function getOtpCodeValue() {
  return getOtpInputs().map((el) => el.value.trim()).join("");
}

function syncOtpVerifyButtonState() {
  const verifyBtn = document.getElementById("btn-verify-otp");
  if (!verifyBtn) return;
  const code = getOtpCodeValue();
  verifyBtn.disabled = !/^\d{6}$/.test(code);
}

function clearOtpInputs() {
  getOtpInputs().forEach((input) => {
    input.value = "";
    input.disabled = false;
  });
  syncOtpVerifyButtonState();
}

function showOtpVerificationStep(
  email,
  { startCooldown = true, message = "", messageType = "info" } = {},
) {
  pendingOtpEmail = normalizeAuthEmail(email);
  const credStep = document.getElementById("auth-step-credentials");
  const otpStep = document.getElementById("auth-step-otp");
  const targetEmailEl = document.getElementById("otp-target-email");
  const otpMsgEl = document.getElementById("auth-otp-msg");
  const verifyBtn = document.getElementById("btn-verify-otp");
  const backBtn = document.getElementById("btn-otp-back");

  credStep?.classList.add("hidden");
  otpStep?.classList.remove("hidden");
  if (targetEmailEl) targetEmailEl.textContent = pendingOtpEmail;
  if (verifyBtn) verifyBtn.textContent = "Verify Code";
  if (backBtn) backBtn.disabled = false;

  clearOtpInputs();

  if (otpMsgEl) {
    const cls =
      messageType === "error"
        ? "text-rose-400"
        : messageType === "success"
          ? "text-emerald-400"
          : "text-zinc-400";
    otpMsgEl.className = `text-[11px] text-center leading-relaxed min-h-[1rem] ${cls}`;
    otpMsgEl.textContent = message || "";
  }

  if (startCooldown) {
    startOtpResendCooldown(60);
  } else {
    stopOtpResendCooldown();
  }

  setTimeout(() => {
    getOtpInputs()[0]?.focus();
  }, 40);
}

function returnFromOtpStep() {
  const savedEmail = pendingOtpEmail;
  document.getElementById("auth-step-otp")?.classList.add("hidden");
  document.getElementById("auth-step-credentials")?.classList.remove("hidden");
  stopOtpResendCooldown();
  clearOtpInputs();
  const otpMsgEl = document.getElementById("auth-otp-msg");
  if (otpMsgEl) otpMsgEl.textContent = "";

  switchAuthTab("signup");
  const emailInput = document.getElementById("auth-email");
  if (emailInput && savedEmail) {
    emailInput.value = savedEmail;
  }
  _authEmailTouched = false;
  updateAuthFormValidity({ showEmailError: false });
  emailInput?.focus();
}

function clearSignupConsentHighlight() {
  const labelEl = document.getElementById("signup-consent-label");
  if (labelEl) {
    labelEl.classList.remove("border-rose-500/60", "bg-rose-500/10", "text-rose-200");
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

function setAuthPasswordError(message = "") {
  const pwInput = document.getElementById("auth-password");
  const pwErrEl = document.getElementById("auth-password-error");
  const hasError = Boolean(message);
  if (pwErrEl) {
    pwErrEl.textContent = message || "";
    pwErrEl.classList.toggle("hidden", !hasError);
  }
  if (pwInput) {
    pwInput.classList.toggle("border-rose-500/60", hasError);
    pwInput.classList.toggle("border-white/[0.08]", !hasError);
  }
}

function switchAuthTab(tab) {
  activeAuthTab = tab === "signup" ? "signup" : "login";
  const isSignup = activeAuthTab === "signup";

  document.getElementById("auth-step-otp")?.classList.add("hidden");
  document.getElementById("auth-step-credentials")?.classList.remove("hidden");

  const loginTabBtn = document.getElementById("auth-tab-login");
  const signupTabBtn = document.getElementById("auth-tab-signup");
  const titleEl = document.getElementById("auth-modal-title");
  const subtitleEl = document.getElementById("auth-modal-subtitle");
  const passwordLabel = document.getElementById("auth-password-label");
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
    titleEl.textContent = isSignup ? "Create your Lee IQ account" : "Sign in to Lee IQ";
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
  if (passwordInput) {
    passwordInput.autocomplete = isSignup ? "new-password" : "current-password";
    passwordInput.placeholder = isSignup ? "Create a strong password" : "Enter your password";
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
  resetAuthPasswordVisibility();
  resetSignupConsentCheckbox();
  updateAuthFormValidity({ showEmailError: _authEmailTouched });
}

function openAuthModal(tab = "login") {
  _authEmailTouched = false;
  _isAuthSubmitting = false;
  _holdAuthModalClose = false;
  if (_otpSuccessRedirectTimer) {
    clearTimeout(_otpSuccessRedirectTimer);
    _otpSuccessRedirectTimer = null;
  }
  const emailInput = document.getElementById("auth-email");
  const passwordInput = document.getElementById("auth-password");
  if (emailInput) emailInput.value = "";
  if (passwordInput) passwordInput.value = "";
  document.getElementById("auth-modal")?.classList.remove("hidden");
  switchAuthTab(tab === "signup" ? "signup" : "login");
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
  stopOtpResendCooldown();
  clearOtpInputs();
  hideUnconfirmedLoginBox();
  setAuthPasswordError("");
  resetAuthPasswordVisibility();
  const passwordInput = document.getElementById("auth-password");
  if (passwordInput) passwordInput.value = "";
  document.getElementById("auth-step-otp")?.classList.add("hidden");
  document.getElementById("auth-step-credentials")?.classList.remove("hidden");
  document.getElementById("auth-modal")?.classList.add("hidden");
  resetSignupConsentCheckbox();
}

function initAuthModalListeners() {
  const emailInput = document.getElementById("auth-email");
  const passwordInput = document.getElementById("auth-password");
  const consentBox = document.getElementById("signup-terms-consent");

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
          labelEl.classList.remove("border-rose-500/60", "bg-rose-500/10", "text-rose-200");
          labelEl.classList.add("border-transparent", "text-zinc-400");
        }
        if (msgEl && msgEl.textContent.includes("Terms of Service")) {
          msgEl.textContent = "";
        }
      }
    });
  }

  const otpInputs = getOtpInputs();
  otpInputs.forEach((input, idx) => {
    if (input.dataset.boundOtp) return;
    input.dataset.boundOtp = "1";

    input.addEventListener("focus", () => {
      input.select();
    });

    input.addEventListener("input", (e) => {
      const digits = String(e.target.value || "").replace(/\D/g, "");
      if (!digits) {
        e.target.value = "";
        syncOtpVerifyButtonState();
        return;
      }
      if (digits.length > 1) {
        for (let i = 0; i < digits.length && idx + i < otpInputs.length; i += 1) {
          otpInputs[idx + i].value = digits[i];
        }
        const nextIdx = Math.min(otpInputs.length - 1, idx + digits.length);
        otpInputs[nextIdx]?.focus();
      } else {
        e.target.value = digits;
        if (idx < otpInputs.length - 1) {
          otpInputs[idx + 1]?.focus();
        }
      }
      syncOtpVerifyButtonState();
    });

    input.addEventListener("keydown", (e) => {
      if (e.key === "Backspace") {
        if (input.value) {
          input.value = "";
          syncOtpVerifyButtonState();
          e.preventDefault();
          return;
        }
        if (idx > 0) {
          e.preventDefault();
          otpInputs[idx - 1].value = "";
          otpInputs[idx - 1].focus();
          syncOtpVerifyButtonState();
        }
      } else if (e.key === "ArrowLeft" && idx > 0) {
        e.preventDefault();
        otpInputs[idx - 1].focus();
      } else if (e.key === "ArrowRight" && idx < otpInputs.length - 1) {
        e.preventDefault();
        otpInputs[idx + 1].focus();
      } else if (e.key === "Enter") {
        if (/^\d{6}$/.test(getOtpCodeValue())) {
          e.preventDefault();
          document.getElementById("btn-verify-otp")?.click();
        }
      }
    });

    input.addEventListener("paste", (e) => {
      const text = e.clipboardData?.getData("text") || "";
      const digits = text.replace(/\D/g, "").slice(0, 6);
      if (!digits) return;
      e.preventDefault();
      const startIdx = digits.length >= 6 || idx === 0 ? 0 : idx;
      for (let i = 0; i < digits.length && startIdx + i < otpInputs.length; i += 1) {
        otpInputs[startIdx + i].value = digits[i];
      }
      const focusIdx = Math.min(otpInputs.length - 1, startIdx + digits.length - 1);
      otpInputs[focusIdx]?.focus();
      syncOtpVerifyButtonState();
    });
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
    labelEl.classList.add("border-rose-500/60", "bg-rose-500/10", "text-rose-200");
  }
  if (msgEl) {
    msgEl.className = "text-[11px] text-center text-rose-400 leading-relaxed";
    msgEl.textContent = "Please agree to the Terms of Service and Privacy Policy to create an account.";
  }
  checkbox?.focus();
  return false;
}

// ─── 7. AUTH: OAUTH + EMAIL / PASSWORD / OTP ─────────────────────────────────
function getCurrentAuthRedirectUrl() {
  return window.location.origin + window.location.pathname + window.location.search;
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
  const { error } = await supabaseClient.auth.signInWithOAuth({
    provider,
    options: { redirectTo: getCurrentAuthRedirectUrl() },
  });
  if (error) showToast(`${provider} sign-in error: ${error.message}`, "error");
}

async function handleEmailAuth(event) {
  event.preventDefault();
  const emailInput = document.getElementById("auth-email");
  const password = document.getElementById("auth-password")?.value || "";
  const msgEl = document.getElementById("auth-msg");
  const btn = document.getElementById("btn-email-submit");

  _authEmailTouched = true;
  hideUnconfirmedLoginBox();

  const { emailCheck, pwEval } = updateAuthFormValidity({ showEmailError: true });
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
        msgEl.textContent = "Please meet all strong password requirements above.";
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

    if (data?.user && Array.isArray(data.user.identities) && data.user.identities.length === 0) {
      if (msgEl) {
        msgEl.className = "text-[11px] text-center text-rose-400";
        msgEl.textContent = "An account with this email already exists. Try logging in instead.";
      }
      return;
    }

    if (data?.session) {
      if (msgEl) {
        msgEl.className = "text-[11px] text-center text-emerald-400";
        msgEl.textContent = "Account created! Signing you in...";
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

  let authError = null;
  try {
    const res = await supabaseClient.auth.signInWithPassword({ email, password });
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
      document.getElementById("auth-unconfirmed-box")?.classList.remove("hidden");
    } else if (msgEl) {
      msgEl.className = "text-[11px] text-center text-rose-400";
      msgEl.textContent = formatted.message;
    }
  }
}

async function resendAndOpenOtpFromLogin() {
  const email = normalizeAuthEmail(
    pendingUnconfirmedEmail || document.getElementById("auth-email")?.value || "",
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
    resendError = { message: err?.message || "Could not resend verification code." };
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
        message: "A code was recently sent. Enter your 6-digit code or wait to resend.",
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
      otpMsgEl.className = "text-[11px] text-center text-rose-400 leading-relaxed min-h-[1rem]";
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
    otpMsgEl.className = "text-[11px] text-center text-zinc-400 leading-relaxed min-h-[1rem]";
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
      otpMsgEl.className = "text-[11px] text-center text-rose-400 leading-relaxed min-h-[1rem]";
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
    otpMsgEl.className = "text-[11px] text-center text-emerald-400 font-medium leading-relaxed min-h-[1rem]";
    otpMsgEl.textContent = "Email verified! Signing you into Lee IQ...";
  }

  if (data?.session) {
    currentSession = data.session;
    currentUser = data.session.user || data.user || currentUser;
  } else if (data?.user) {
    currentUser = data.user;
  }

  _otpSuccessRedirectTimer = setTimeout(() => {
    _otpSuccessRedirectTimer = null;
    _holdAuthModalClose = false;
    const verifiedUser = data?.user || data?.session?.user || currentUser;
    if (verifiedUser) {
      updateAuthUI(verifiedUser);
      showToast("Email verified! Welcome to Lee IQ.", "success");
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
      otpMsgEl.className = "text-[11px] text-center text-rose-400 leading-relaxed min-h-[1rem]";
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
    otpMsgEl.className = "text-[11px] text-center text-emerald-400 leading-relaxed min-h-[1rem]";
    otpMsgEl.textContent = "A new 6-digit verification code was sent.";
  }
  clearOtpInputs();
  startOtpResendCooldown(60);
  getOtpInputs()[0]?.focus();
}

// ─── 8. AUTH: LOGOUT ─────────────────────────────────────────────────────────
async function logout() {
  clearUserScopedStorage();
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

// ─── 9. AUTH UI UPDATE (called by navbar.js after injection) ─────────────────
function updateAuthUI(user) {
  currentUser = user || null;
  const loginBtn = document.getElementById("btn-login");
  const userProfile = document.getElementById("user-profile");
  const userDisplayName = document.getElementById("user-display-name");
  const headerAvatar = document.getElementById("header-user-avatar");
  const settingsLogoutBtn = document.getElementById("settings-logout-btn");
  const settingsLogoutDivider = document.getElementById("settings-logout-divider");
  const settingsPageLogoutBtn = document.getElementById("settings-page-logout-btn");

  if (user) {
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
      headerAvatar.textContent = getInitials(name);
    }
  } else {
    loginBtn?.classList.remove("hidden");
    userProfile?.classList.add("hidden");
    settingsLogoutBtn?.classList.add("hidden");
    settingsLogoutDivider?.classList.add("hidden");
    settingsPageLogoutBtn?.classList.add("hidden");
  }

  if (typeof window.syncSettingsModalAuth === "function") {
    window.syncSettingsModalAuth();
  }
}

// ─── 10. BOOTSTRAP AUTH (called by each page's main JS) ──────────────────────
function _syncPendingTermsAcceptance(user) {
  if (!user) return;
  try {
    const raw = sessionStorage.getItem("lintiq_pending_terms_acceptance");
    if (!raw) return;
    sessionStorage.removeItem("lintiq_pending_terms_acceptance");
    if (user.user_metadata?.terms_accepted) return;
    const parsed = JSON.parse(raw);
    if (parsed && parsed.terms_accepted === true && supabaseClient?.auth?.updateUser) {
      supabaseClient.auth.updateUser({
        data: {
          terms_accepted: true,
          terms_accepted_at: parsed.terms_accepted_at || new Date().toISOString(),
        },
      }).catch(() => {});
    }
  } catch (_) {}
}

let _authListenerRegistered = false;

async function initAuth() {
  const { data: { session } } = await supabaseClient.auth.getSession();
  currentSession = session || null;
  currentUser = session?.user || null;

  const prevUid = localStorage.getItem("lintiq_active_user_id");
  const nextUid = currentUser?.id || null;
  if (prevUid && prevUid !== nextUid) {
    clearUserScopedStorage();
  }
  if (nextUid) {
    localStorage.setItem("lintiq_active_user_id", nextUid);
    _syncPendingTermsAcceptance(currentUser);
  }

  updateAuthUI(currentUser);

  if (!_authListenerRegistered) {
    _authListenerRegistered = true;
    supabaseClient.auth.onAuthStateChange((event, newSession) => {
      const previousStored = localStorage.getItem("lintiq_active_user_id");
      currentSession = newSession || null;
      currentUser = newSession?.user || null;
      const incomingUid = currentUser?.id || null;

      if (event === "SIGNED_OUT" || (previousStored && previousStored !== incomingUid)) {
        clearUserScopedStorage();
      }
      if (incomingUid) {
        localStorage.setItem("lintiq_active_user_id", incomingUid);
        _syncPendingTermsAcceptance(currentUser);
      }

      updateAuthUI(currentUser);
    });
  }

  return { user: currentUser, session: currentSession };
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
  document.getElementById("open-settings-btn")?.setAttribute("aria-expanded", "false");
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

function exportLintIQData() {
  const uid = currentUser?.id || "guest";
  const profileKey = `lintiq_user_profile_${uid}`;
  const prefsKey = "lintiq_editor_prefs_v1";
  const metricsKey = currentUser?.id ? `lintiq_user_metrics_${currentUser.id}` : null;

  const safeJson = (k, fallback) => {
    try {
      const raw = localStorage.getItem(k);
      return raw ? JSON.parse(raw) : fallback;
    } catch (_) {
      return fallback;
    }
  };

  const defaultProfile = {
    full_name: currentUser ? getDisplayUsername(currentUser) : "Guest Engineer",
    github: currentUser?.user_metadata?.user_name || "",
    email: currentUser?.email || "",
    location: "",
    bio: "Lee IQ Bug Hunter",
    website: "",
    language: "python",
  };

  const bundle = {
    exported_at: new Date().toISOString(),
    user_id: uid,
    profile: safeJson(profileKey, null) || defaultProfile,
    preferences: safeJson(prefsKey, {}),
    metrics: metricsKey ? safeJson(metricsKey, null) : null,
  };

  const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "leeiq-profile-backup.json";
  a.click();
  URL.revokeObjectURL(url);
}

// ─── EXPOSE GLOBALS ──────────────────────────────────────────────────────────
window.API = API;
window.supabaseClient = supabaseClient;
window.currentUser = null;        // Will be kept in sync via initAuth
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
window.loginWithOAuth = loginWithOAuth;
window.handleEmailAuth = handleEmailAuth;
window.logout = logout;
window.updateAuthUI = updateAuthUI;
window.initAuth = initAuth;
window.toggleTheme = toggleTheme;
window.toggleSettingsDropdown = toggleSettingsDropdown;
window.closeSettingsDropdown = closeSettingsDropdown;
window.exportLintIQData = exportLintIQData;

// Keep window refs in sync when auth changes
Object.defineProperty(window, 'currentUser', {
  get() { return currentUser; },
  set(v) { currentUser = v; },
  configurable: true
});
Object.defineProperty(window, 'currentSession', {
  get() { return currentSession; },
  set(v) { currentSession = v; },
  configurable: true
});
