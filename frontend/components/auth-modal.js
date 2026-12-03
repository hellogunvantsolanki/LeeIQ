/**
 * Lee IQ — auth-modal.js
 * Injects the shared Log In / Sign Up authentication modal (with live validation,
 * 2-step 6-digit OTP email verification, and in-modal Forgot/Reset Password flow)
 * onto every page.
 *
 * Usage: Add <div id="lintiq-auth-modal"></div> in <body>, then load this script.
 * Depends on: shared.js
 */
(function () {
  const slot = document.getElementById("lintiq-auth-modal");
  if (!slot) return;

  function buildOtpBoxesHtml(inputClass) {
    return Array.from({ length: 6 }, (_, idx) => `
      <input
        type="text"
        inputmode="numeric"
        pattern="[0-9]*"
        maxlength="1"
        autocomplete="${idx === 0 ? "one-time-code" : "off"}"
        data-otp-index="${idx}"
        aria-label="Verification code digit ${idx + 1} of 6"
        class="${inputClass} w-full h-11 text-center text-base font-mono font-semibold text-white bg-surface-dim border border-white/[0.12] rounded-lg focus:outline-none focus:border-emerald-400 focus:ring-1 focus:ring-emerald-400/40 transition"
      />
    `).join("");
  }

  function buildEyeToggleHtml(btnId, targetInputId, openId = "", closedId = "") {
    const openIdAttr = openId ? `id="${openId}"` : "";
    const closedIdAttr = closedId ? `id="${closedId}"` : "";
    return `
      <button
        type="button"
        id="${btnId}"
        onclick="toggleAuthPasswordVisibility('${targetInputId}', '${btnId}')"
        aria-label="Show password"
        aria-pressed="false"
        class="absolute inset-y-0 right-0 px-2.5 flex items-center text-zinc-400 hover:text-zinc-200 transition cursor-pointer"
      >
        <svg ${openIdAttr} class="pw-eye-open w-4 h-4" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" d="M2.25 12s3.75-6.75 9.75-6.75S21.75 12 21.75 12s-3.75 6.75-9.75 6.75S2.25 12 2.25 12z" />
          <circle cx="12" cy="12" r="3" />
        </svg>
        <svg ${closedIdAttr} class="pw-eye-closed w-4 h-4 hidden" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" d="M3 3l18 18M10.58 10.58A2 2 0 0013.42 13.42M9.88 5.09A9.77 9.77 0 0112 4.75c6 0 9.75 7.25 9.75 7.25a16.87 16.87 0 01-4.12 4.86M6.61 6.61A16.72 16.72 0 002.25 12s3.75 7.25 9.75 7.25a9.67 9.67 0 004.39-1.04" />
        </svg>
      </button>
    `;
  }

  function buildPasswordStrengthHtml(wrapperId, prefix, wrapperClass) {
    return `
      <div id="${wrapperId}" class="${wrapperClass}">
        <div class="flex items-center justify-between text-[11px]">
          <span class="text-zinc-400 font-medium">Password strength</span>
          <span id="${prefix}-strength-label" class="text-zinc-500 font-semibold">Too weak</span>
        </div>
        <div class="grid grid-cols-5 gap-1">
          <div id="${prefix}-bar-1" class="h-1 rounded-full bg-white/[0.08] transition-colors"></div>
          <div id="${prefix}-bar-2" class="h-1 rounded-full bg-white/[0.08] transition-colors"></div>
          <div id="${prefix}-bar-3" class="h-1 rounded-full bg-white/[0.08] transition-colors"></div>
          <div id="${prefix}-bar-4" class="h-1 rounded-full bg-white/[0.08] transition-colors"></div>
          <div id="${prefix}-bar-5" class="h-1 rounded-full bg-white/[0.08] transition-colors"></div>
        </div>
        <ul class="grid grid-cols-1 sm:grid-cols-2 gap-1 text-[11px]">
          <li id="${prefix}-rule-length" class="flex items-center gap-1.5 text-zinc-500 transition-colors">
            <span class="pw-rule-icon font-mono">○</span><span>8+ characters</span>
          </li>
          <li id="${prefix}-rule-upper" class="flex items-center gap-1.5 text-zinc-500 transition-colors">
            <span class="pw-rule-icon font-mono">○</span><span>Uppercase (A–Z)</span>
          </li>
          <li id="${prefix}-rule-lower" class="flex items-center gap-1.5 text-zinc-500 transition-colors">
            <span class="pw-rule-icon font-mono">○</span><span>Lowercase (a–z)</span>
          </li>
          <li id="${prefix}-rule-number" class="flex items-center gap-1.5 text-zinc-500 transition-colors">
            <span class="pw-rule-icon font-mono">○</span><span>Number (0–9)</span>
          </li>
          <li id="${prefix}-rule-special" class="flex items-center gap-1.5 text-zinc-500 transition-colors sm:col-span-2">
            <span class="pw-rule-icon font-mono">○</span><span>Special character (!@#$%^&amp;* etc.)</span>
          </li>
        </ul>
      </div>
    `;
  }

  slot.outerHTML = `
  <div id="auth-modal" class="hidden fixed inset-0 bg-black/55 backdrop-blur-md z-50 flex items-center justify-center p-3 sm:p-4" role="dialog" aria-modal="true" aria-labelledby="auth-modal-title">
    <div class="bg-[#0d121b]/75 backdrop-blur-2xl border border-white/[0.12] w-full max-w-sm rounded-2xl p-6 shadow-[0_24px_64px_-12px_rgba(0,0,0,0.85)] relative max-h-[92vh] overflow-y-auto">
      <button type="button" onclick="closeAuthModal()" class="absolute top-4 right-4 text-zinc-400 hover:text-white text-sm cursor-pointer" aria-label="Close authentication modal">✕</button>

      <!-- STEP 1: CREDENTIALS (LOG IN / SIGN UP) -->
      <div id="auth-step-credentials">
        <!-- Mode Switcher: Log In / Sign Up -->
        <div class="inline-flex p-1 rounded-lg bg-surface-dim border border-white/[0.07] mb-4" role="tablist" aria-label="Authentication mode">
          <button type="button" id="auth-tab-login" role="tab" aria-selected="true" onclick="switchAuthTab('login')"
            class="px-3.5 py-1.5 rounded-md text-xs font-medium bg-white/[0.09] text-white transition cursor-pointer">
            Log In
          </button>
          <button type="button" id="auth-tab-signup" role="tab" aria-selected="false" onclick="switchAuthTab('signup')"
            class="px-3.5 py-1.5 rounded-md text-xs font-medium text-zinc-400 hover:text-zinc-200 transition cursor-pointer">
            Sign Up
          </button>
        </div>

        <h3 id="auth-modal-title" class="text-lg font-semibold tracking-[-0.02em] text-white mb-1">Sign in to Lee IQ</h3>
        <p id="auth-modal-subtitle" class="text-xs text-zinc-400 mb-5 leading-relaxed">Save streaks, claim score points, and track your debugging history.</p>

        <div class="space-y-2 mb-4">
          <button type="button" onclick="loginWithOAuth('github')" class="w-full py-2 px-3 bg-white/[0.05] hover:bg-white/[0.09] border border-white/[0.08] text-xs font-medium text-white rounded-lg flex items-center justify-center gap-2 transition cursor-pointer">
            <svg class="w-4 h-4" fill="currentColor" viewBox="0 0 24 24"><path fill-rule="evenodd" clip-rule="evenodd" d="M12 2C6.477 2 2 6.484 2 12.017c0 4.425 2.865 8.18 6.839 9.504.5.092.682-.217.682-.483 0-.237-.008-.868-.013-1.703-2.782.605-3.369-1.343-3.369-1.343-.454-1.158-1.11-1.466-1.11-1.466-.908-.62.069-.608.069-.608 1.003.07 1.53 1.032 1.53 1.032.892 1.53 2.341 1.088 2.91.832.092-.647.35-1.088.636-1.338-2.22-.253-4.555-1.113-4.555-4.951 0-1.093.39-1.988 1.029-2.688-.103-.253-.446-1.272.098-2.65 0 0 .84-.27 2.75 1.026A9.564 9.564 0 0112 6.844c.85.004 1.705.115 2.504.337 1.909-1.296 2.747-1.027 2.747-1.027.546 1.379.202 2.398.1 2.651.64.7 1.028 1.595 1.028 2.688 0 3.848-2.339 4.695-4.566 4.943.359.309.678.92.678 1.855 0 1.338-.012 2.419-.012 2.747 0 .268.18.58.688.482A10.019 10.019 0 0022 12.017C22 6.484 17.522 2 12 2z" /></svg>
            Continue with GitHub
          </button>

          <button type="button" onclick="loginWithOAuth('google')" class="w-full py-2 px-3 bg-white/[0.05] hover:bg-white/[0.09] border border-white/[0.08] text-xs font-medium text-white rounded-lg flex items-center justify-center gap-2 transition cursor-pointer">
            <svg class="w-4 h-4" viewBox="0 0 24 24"><path fill="#EA4335" d="M12 5c1.6 0 3 .6 4.1 1.6l3.1-3.1C17.3 1.7 14.8 1 12 1 7.5 1 3.7 3.6 1.9 7.3l3.7 2.9C6.5 7.4 9 5 12 5z" /><path fill="#4285F4" d="M23.5 12.3c0-.8-.1-1.7-.2-2.3H12v4.5h6.5c-.3 1.5-1.1 2.8-2.4 3.7l3.7 2.9c2.2-2 3.7-5.1 3.7-8.8z" /><path fill="#FBBC05" d="M5.6 14.8c-.2-.7-.4-1.5-.4-2.8 0-1.3.2-2.1.4-2.8L1.9 6.3C.7 8.7 0 10.3 0 12s.7 3.3 1.9 5.7l3.7-2.9z" /><path fill="#34A853" d="M12 23c3.2 0 6-1.1 8-3l-3.7-2.9c-1.1.7-2.5 1.2-4.3 1.2-3 0-5.5-2.4-6.4-5.2L1.9 16C3.7 19.7 7.5 23 12 23z" /></svg>
            Continue with Google
          </button>
        </div>

        <div class="flex items-center my-4">
          <div class="flex-1 border-t border-white/[0.07]"></div>
          <span class="px-2 text-xs text-zinc-500">or email</span>
          <div class="flex-1 border-t border-white/[0.07]"></div>
        </div>

        <form onsubmit="handleEmailAuth(event)" class="space-y-3" novalidate>
          <div>
            <label for="auth-email" class="block text-xs font-medium text-zinc-400 mb-1">Email address</label>
            <input type="email" id="auth-email" required autocomplete="email" placeholder="you@example.com" class="w-full px-3 py-2 bg-surface-dim border border-white/[0.08] rounded-lg text-xs text-white placeholder-zinc-600 focus:outline-none focus:border-white/25 transition" />
            <p id="auth-email-error" class="hidden text-[11px] text-rose-400 mt-1 leading-snug"></p>
          </div>

          <div id="auth-password-row">
            <div class="flex items-center justify-between mb-1">
              <label for="auth-password" id="auth-password-label" class="block text-xs font-medium text-zinc-400">Password</label>
              <button type="button" id="btn-forgot-password-link" onclick="openForgotPasswordView()" class="text-[11px] font-medium text-emerald-400 hover:text-emerald-300 transition cursor-pointer">
                Forgot password?
              </button>
            </div>
            <div class="relative">
              <input type="password" id="auth-password" required autocomplete="current-password" placeholder="Enter your password" class="w-full pl-3 pr-9 py-2 bg-surface-dim border border-white/[0.08] rounded-lg text-xs text-white placeholder-zinc-600 focus:outline-none focus:border-white/25 transition" />
              ${buildEyeToggleHtml("toggle-auth-password", "auth-password", "auth-pw-eye-open", "auth-pw-eye-closed")}
            </div>
            <p id="auth-password-error" class="hidden text-[11px] text-rose-400 mt-1 leading-snug"></p>

            <!-- SIGN-UP ONLY: Live Password Strength Indicator & Checklist -->
            ${buildPasswordStrengthHtml("signup-password-rules", "pw", "hidden mt-2.5 p-2.5 rounded-lg bg-surface-dim border border-white/[0.07] space-y-2")}
          </div>

          <!-- SIGN-UP ONLY: Required Unchecked Legal Consent Checkbox -->
          <div id="signup-consent-row" class="hidden pt-0.5">
            <label id="signup-consent-label" for="signup-terms-consent" class="flex items-start gap-2.5 text-xs text-zinc-400 leading-relaxed cursor-pointer select-none rounded-lg p-2 -mx-2 border border-transparent transition">
              <input type="checkbox" id="signup-terms-consent" class="mt-0.5 h-3.5 w-3.5 rounded border-white/25 bg-surface-dim accent-[#10b981] cursor-pointer shrink-0" />
              <span>
                I agree to the
                <a href="terms.html" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()" class="text-emerald-400 hover:text-emerald-300 hover:underline font-medium">Terms of Service</a>
                and
                <a href="privacy.html" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()" class="text-emerald-400 hover:text-emerald-300 hover:underline font-medium">Privacy Policy</a>
              </span>
            </label>
          </div>

          <button type="submit" id="btn-email-submit" class="w-full py-2.5 bg-accent hover:bg-accent-hover disabled:opacity-45 disabled:hover:bg-accent disabled:cursor-not-allowed text-black text-xs font-semibold rounded-lg transition cursor-pointer">
            Log In
          </button>
          <p id="auth-msg" class="text-[11px] text-center leading-relaxed"></p>

          <!-- LOG-IN UNCONFIRMED EMAIL ONE-CLICK RESEND OTP ACTION -->
          <div id="auth-unconfirmed-box" class="hidden p-2.5 rounded-lg bg-amber-500/10 border border-amber-500/30 space-y-2 text-center">
            <p class="text-[11px] text-amber-200 leading-relaxed">Your email address isn't confirmed yet. Send a new 6-digit verification code to finish signing in.</p>
            <button type="button" id="btn-unconfirmed-resend" onclick="resendAndOpenOtpFromLogin()" class="w-full py-1.5 px-3 bg-emerald-500/20 hover:bg-emerald-500/30 border border-emerald-500/40 text-emerald-300 text-xs font-semibold rounded-md transition cursor-pointer">
              Resend OTP &amp; Verify Email
            </button>
          </div>
        </form>
      </div>

      <!-- STEP 2: 6-DIGIT OTP EMAIL VERIFICATION SCREEN (SIGN UP) -->
      <div id="auth-step-otp" class="hidden">
        <div class="w-10 h-10 rounded-xl bg-emerald-500/15 border border-emerald-500/30 text-emerald-400 flex items-center justify-center mb-4">
          <svg class="w-5 h-5" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" d="M21.75 7.5v9a2.25 2.25 0 01-2.25 2.25H4.5A2.25 2.25 0 012.25 16.5v-9m19.5 0A2.25 2.25 0 0019.5 5.25H4.5A2.25 2.25 0 002.25 7.5m19.5 0l-9.75 6.375L2.25 7.5" />
          </svg>
        </div>

        <h3 class="text-lg font-semibold tracking-[-0.02em] text-white mb-1">Verify Your Email</h3>
        <p class="text-xs text-zinc-400 mb-5 leading-relaxed">
          Enter the 6-digit verification code sent to
          <span id="otp-target-email" class="text-white font-medium break-all"></span>.
        </p>

        <form onsubmit="handleOtpVerifySubmit(event)" class="space-y-4" novalidate>
          <div id="otp-inputs" class="grid grid-cols-6 gap-2" role="group" aria-label="6-digit verification code">
            ${buildOtpBoxesHtml("otp-digit-input")}
          </div>

          <button type="submit" id="btn-verify-otp" disabled class="w-full py-2.5 bg-accent hover:bg-accent-hover disabled:opacity-45 disabled:hover:bg-accent disabled:cursor-not-allowed text-black text-xs font-semibold rounded-lg transition cursor-pointer">
            Verify Code
          </button>

          <p id="auth-otp-msg" class="text-[11px] text-center leading-relaxed min-h-[1rem]"></p>

          <div class="pt-2 border-t border-white/[0.07] flex items-center justify-between gap-2 text-xs">
            <button type="button" id="btn-otp-back" onclick="returnFromOtpStep()" class="text-zinc-400 hover:text-white transition cursor-pointer">
              ← Back / Change Email
            </button>
            <button type="button" id="btn-resend-otp" onclick="handleResendOtp()" disabled class="text-emerald-400 hover:text-emerald-300 disabled:text-zinc-500 disabled:cursor-not-allowed font-medium transition cursor-pointer">
              Resend OTP in 60s
            </button>
          </div>
        </form>
      </div>

      <!-- FORGOT PASSWORD STEP 1: REQUEST RECOVERY CODE -->
      <div id="auth-forgot-view" class="hidden">
        <div class="w-10 h-10 rounded-xl bg-emerald-500/15 border border-emerald-500/30 text-emerald-400 flex items-center justify-center mb-4">
          <svg class="w-5 h-5" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" d="M15.75 5.25a3 3 0 013 3m3 0a6 6 0 01-7.029 5.912c-.563-.097-1.159.026-1.563.43L10.5 17.25H8.25v2.25H6v2.25H2.25v-2.818c0-.597.237-1.17.659-1.591l6.499-6.499c.404-.404.527-1 .43-1.563A6 6 0 1121.75 8.25z" />
          </svg>
        </div>

        <h3 class="text-lg font-semibold tracking-[-0.02em] text-white mb-1">Reset your password</h3>
        <p class="text-xs text-zinc-400 mb-5 leading-relaxed">
          Enter your account email and we'll send a 6-digit reset code.
        </p>

        <form onsubmit="handleForgotPasswordSubmit(event)" class="space-y-3" novalidate>
          <div>
            <label for="auth-forgot-email" class="block text-xs font-medium text-zinc-400 mb-1">Email address</label>
            <input type="email" id="auth-forgot-email" required autocomplete="email" placeholder="you@example.com" class="w-full px-3 py-2 bg-surface-dim border border-white/[0.08] rounded-lg text-xs text-white placeholder-zinc-600 focus:outline-none focus:border-white/25 transition" />
            <p id="auth-forgot-email-error" class="hidden text-[11px] text-rose-400 mt-1 leading-snug"></p>
          </div>

          <button type="submit" id="btn-forgot-submit" class="w-full py-2.5 bg-accent hover:bg-accent-hover disabled:opacity-45 disabled:hover:bg-accent disabled:cursor-not-allowed text-black text-xs font-semibold rounded-lg transition cursor-pointer">
            Send Reset Code
          </button>

          <p id="auth-forgot-msg" class="text-[11px] text-center leading-relaxed min-h-[1rem]"></p>

          <div class="pt-2 border-t border-white/[0.07] flex items-center justify-start text-xs">
            <button type="button" id="btn-forgot-back-login" onclick="returnToLoginFromForgot()" class="text-zinc-400 hover:text-white transition cursor-pointer">
              ← Back to Log In
            </button>
          </div>
        </form>
      </div>

      <!-- FORGOT PASSWORD STEP 2: VERIFY RECOVERY OTP & SET NEW PASSWORD -->
      <div id="auth-reset-view" class="hidden">
        <div class="w-10 h-10 rounded-xl bg-emerald-500/15 border border-emerald-500/30 text-emerald-400 flex items-center justify-center mb-4">
          <svg class="w-5 h-5" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" d="M16.5 10.5V6.75a4.5 4.5 0 10-9 0v3.75m-.75 11.25h10.5a2.25 2.25 0 002.25-2.25v-6.75a2.25 2.25 0 00-2.25-2.25H6.75a2.25 2.25 0 00-2.25 2.25v6.75a2.25 2.25 0 002.25 2.25z" />
          </svg>
        </div>

        <h3 class="text-lg font-semibold tracking-[-0.02em] text-white mb-1">Create new password</h3>
        <p class="text-xs text-zinc-400 mb-4 leading-relaxed">
          Enter the 6-digit code sent to
          <span id="reset-target-email" class="text-white font-medium break-all"></span>
          and choose a new password.
        </p>

        <form onsubmit="handleResetPasswordSubmit(event)" class="space-y-3" novalidate>
          <div>
            <span class="block text-xs font-medium text-zinc-400 mb-1.5">6-digit reset code</span>
            <div id="reset-otp-inputs" class="grid grid-cols-6 gap-2" role="group" aria-label="6-digit password reset code">
              ${buildOtpBoxesHtml("reset-otp-digit-input")}
            </div>
          </div>

          <div>
            <label for="reset-new-password" class="block text-xs font-medium text-zinc-400 mb-1">New Password</label>
            <div class="relative">
              <input type="password" id="reset-new-password" required minlength="8" autocomplete="new-password" placeholder="Create a strong password" class="w-full pl-3 pr-9 py-2 bg-surface-dim border border-white/[0.08] rounded-lg text-xs text-white placeholder-zinc-600 focus:outline-none focus:border-white/25 transition" />
              ${buildEyeToggleHtml("toggle-reset-new-password", "reset-new-password")}
            </div>
            <p id="reset-new-password-error" class="hidden text-[11px] text-rose-400 mt-1 leading-snug"></p>
            ${buildPasswordStrengthHtml("reset-password-rules", "reset-pw", "mt-2 p-2.5 rounded-lg bg-surface-dim border border-white/[0.07] space-y-2")}
          </div>

          <div>
            <label for="reset-confirm-password" class="block text-xs font-medium text-zinc-400 mb-1">Confirm New Password</label>
            <div class="relative">
              <input type="password" id="reset-confirm-password" required minlength="8" autocomplete="new-password" placeholder="Re-enter your new password" class="w-full pl-3 pr-9 py-2 bg-surface-dim border border-white/[0.08] rounded-lg text-xs text-white placeholder-zinc-600 focus:outline-none focus:border-white/25 transition" />
              ${buildEyeToggleHtml("toggle-reset-confirm-password", "reset-confirm-password")}
            </div>
            <p id="reset-confirm-error" class="hidden text-[11px] text-rose-400 mt-1 leading-snug"></p>
          </div>

          <button type="submit" id="btn-reset-submit" class="w-full py-2.5 bg-accent hover:bg-accent-hover disabled:opacity-45 disabled:hover:bg-accent disabled:cursor-not-allowed text-black text-xs font-semibold rounded-lg transition cursor-pointer">
            Update Password
          </button>

          <p id="auth-reset-msg" class="text-[11px] text-center leading-relaxed min-h-[1rem]"></p>

          <div class="pt-2 border-t border-white/[0.07] flex items-center justify-between gap-2 text-xs">
            <button type="button" id="btn-reset-change-email" onclick="returnToForgotFromReset()" class="text-zinc-400 hover:text-white transition cursor-pointer">
              ← Change Email
            </button>
            <button type="button" id="btn-reset-resend-otp" onclick="handleResendResetOtp()" disabled class="text-emerald-400 hover:text-emerald-300 disabled:text-zinc-500 disabled:cursor-not-allowed font-medium transition cursor-pointer">
              Resend Code in 60s
            </button>
          </div>
        </form>
      </div>
    </div>
  </div>
  `;

  if (typeof window.initAuthModalListeners === "function") {
    window.initAuthModalListeners();
  }
})();
