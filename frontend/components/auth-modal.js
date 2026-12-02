/**
 * LeeIQ — auth-modal.js
 * Injects the shared Log In / Sign Up authentication modal onto every page.
 *
 * Usage: Add <div id="lintiq-auth-modal"></div> in <body>, then load this script.
 * Depends on: shared.js (openAuthModal, closeAuthModal, switchAuthTab, loginWithOAuth, handleEmailAuth)
 */
(function () {
  const slot = document.getElementById("lintiq-auth-modal");
  if (!slot) return;

  slot.outerHTML = `
  <div id="auth-modal" class="hidden fixed inset-0 bg-black/55 backdrop-blur-md z-50 flex items-center justify-center p-3 sm:p-4" role="dialog" aria-modal="true" aria-labelledby="auth-modal-title">
    <div class="bg-[#0d121b]/75 backdrop-blur-2xl border border-white/[0.12] w-full max-w-sm rounded-2xl p-6 shadow-[0_24px_64px_-12px_rgba(0,0,0,0.85)] relative">
      <button type="button" onclick="closeAuthModal()" class="absolute top-4 right-4 text-zinc-400 hover:text-white text-sm cursor-pointer" aria-label="Close authentication modal">✕</button>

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

      <h3 id="auth-modal-title" class="text-lg font-semibold tracking-[-0.02em] text-white mb-1">Sign in to LeeIQ</h3>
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
          <input type="email" id="auth-email" required placeholder="you@example.com" class="w-full px-3 py-2 bg-surface-dim border border-white/[0.08] rounded-lg text-xs text-white placeholder-zinc-600 focus:outline-none focus:border-white/25" />
        </div>

        <div id="auth-password-row">
          <label for="auth-password" id="auth-password-label" class="block text-xs font-medium text-zinc-400 mb-1">Password <span class="text-zinc-500 font-normal">(optional for magic link)</span></label>
          <input type="password" id="auth-password" minlength="6" autocomplete="current-password" placeholder="Leave blank for magic link" class="w-full px-3 py-2 bg-surface-dim border border-white/[0.08] rounded-lg text-xs text-white placeholder-zinc-600 focus:outline-none focus:border-white/25" />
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

        <button type="submit" id="btn-email-submit" class="w-full py-2.5 bg-accent hover:bg-accent-hover text-black text-xs font-semibold rounded-lg transition cursor-pointer">
          Send Magic Sign-In Link
        </button>
        <p id="auth-msg" class="text-[11px] text-center leading-relaxed"></p>
      </form>
    </div>
  </div>
  `;

  const consentBox = document.getElementById("signup-terms-consent");
  if (consentBox) {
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
})();
