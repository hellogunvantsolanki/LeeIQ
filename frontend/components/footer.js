/**
 * LeeIQ — footer.js
 * Multi-column dark footer rendered exclusively on the Home page (index.html / /).
 */
(function () {
  const pathName = String(window.location?.pathname || "/").toLowerCase();
  const isHomePage =
    pathName === "/" ||
    pathName.endsWith("/index.html") ||
    pathName === "index.html";
  if (!isHomePage) return;

  const navEl = document.getElementById("lintiq-navbar");
  const activePage = navEl?.getAttribute("data-page") || "";
  if (activePage === "workspace") return;

  const container = document.getElementById("lintiq-footer");
  if (!container) return;

  const linkClass =
    "text-[15px] text-zinc-400 hover:text-zinc-100 transition-colors duration-150 inline-block leading-snug";
  const headingClass =
    "text-[14px] font-mono font-semibold uppercase tracking-[0.08em] text-zinc-200 mb-3.5";

  container.className =
    "relative z-10 mt-auto border-t border-white/[0.08] bg-[#07090d]/95 text-[15px] text-zinc-400";

  container.innerHTML = `
    <div class="w-full max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 pt-11 pb-8 sm:pt-12 sm:pb-9">
      <!-- TOP 5-COLUMN GRID (Brand + 4 Link Columns) -->
      <div class="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-x-6 gap-y-9 pb-10">
        <!-- 1. Brand & Trust (Left, wider) -->
        <div class="col-span-2 sm:col-span-4 lg:col-span-2 space-y-3.5 pr-0 lg:pr-6">
          <a href="index.html" class="inline-flex items-center gap-2.5 text-[18px] font-semibold text-white tracking-[-0.01em] hover:opacity-90 transition">
            <span class="w-2.5 h-2.5 rounded-full bg-accent shrink-0" aria-hidden="true"></span>
            <span>Lee<span class="brand-iq text-accent">IQ</span></span>
          </a>
          <p class="text-[15px] text-zinc-400 leading-relaxed max-w-xs">
            Real-world debugging practice and verified engineering signal.
          </p>
          <div class="pt-0.5 space-y-2.5">
            <div class="flex items-center gap-2 flex-wrap">
              <button
                type="button"
                id="footer-copy-email-btn"
                title="Copy support@leeiq.com to clipboard"
                class="text-[15px] text-zinc-300 hover:text-emerald-400 transition-colors font-mono cursor-pointer text-left"
              >
                support@leeiq.com
              </button>
              <span
                id="footer-email-copied-badge"
                class="hidden text-[12px] font-mono text-emerald-300 bg-emerald-500/10 border border-emerald-500/30 px-2 py-0.5 rounded"
              >
                ✓ Copied!
              </span>
            </div>
            <div class="inline-flex items-center gap-2 text-[14px] text-zinc-400">
              <span class="w-2 h-2 rounded-full bg-emerald-400 shrink-0 shadow-[0_0_8px_rgba(52,211,153,0.55)]" aria-hidden="true"></span>
              <span>All systems operational</span>
            </div>
          </div>
        </div>

        <!-- 2. PLATFORM -->
        <div class="col-span-1">
          <h3 class="${headingClass}">PLATFORM</h3>
          <ul class="space-y-3">
            <li><a href="problem-directory.html?mode=practice" class="${linkClass}">Practice Mode</a></li>
            <li><a href="problem-directory.html?mode=interview" class="${linkClass}">Interview Mode</a></li>
            <li><a href="problem-directory.html?mode=real_world" class="${linkClass}">Real World Bugs</a></li>
            <li><a href="leaderboard.html" class="${linkClass}">Leaderboard</a></li>
            <li><a href="profile.html" class="${linkClass}">Profile Stats</a></li>
          </ul>
        </div>

        <!-- 3. DEBUGGING TRACKS -->
        <div class="col-span-1">
          <h3 class="${headingClass}">DEBUGGING TRACKS</h3>
          <ul class="space-y-3">
            <li><a href="problem-directory.html?mode=practice&category=Algorithms" class="${linkClass}">Algorithms</a></li>
            <li><a href="problem-directory.html?mode=practice&category=Data%20Structures" class="${linkClass}">Data Structures</a></li>
            <li><a href="problem-directory.html?mode=practice&category=Concurrency" class="${linkClass}">Concurrency</a></li>
            <li><a href="problem-directory.html?mode=practice&category=Memory%20%26%20State" class="${linkClass}">Memory &amp; State</a></li>
            <li><a href="problem-directory.html?mode=practice&category=Edge%20Cases%20%26%20Off-by-One" class="${linkClass}">Edge Cases &amp; Off-by-One</a></li>
          </ul>
        </div>

        <!-- 4. RESOURCES -->
        <div class="col-span-1">
          <h3 class="${headingClass}">RESOURCES</h3>
          <ul class="space-y-3">
            <li><a href="index.html#minimal-patch-verification" class="${linkClass}">How Patch Grading Works</a></li>
            <li><a href="settings-profile.html" class="${linkClass}">Settings</a></li>
            <li><a href="contact.html?topic=bug" class="${linkClass}">Report a Bug / Feedback</a></li>
          </ul>
        </div>

        <!-- 5. LEGAL -->
        <div class="col-span-1">
          <h3 class="${headingClass}">LEGAL</h3>
          <ul class="space-y-3">
            <li><a href="privacy.html" class="${linkClass}">Privacy Policy</a></li>
            <li><a href="terms.html" class="${linkClass}">Terms of Service</a></li>
            <li><a href="contact.html" class="${linkClass}">Contact</a></li>
          </ul>
        </div>
      </div>

      <!-- BOTTOM STRIP -->
      <div class="pt-6 border-t border-white/[0.06] flex items-center justify-center sm:justify-start text-[14px] text-zinc-500">
        <span>&copy; 2026 LeeIQ. All rights reserved.</span>
      </div>
    </div>
  `;

  let footerCopyTimer = null;
  const footerEmailBtn = document.getElementById("footer-copy-email-btn");
  const footerCopiedBadge = document.getElementById("footer-email-copied-badge");
  if (footerEmailBtn) {
    footerEmailBtn.addEventListener("click", async () => {
      let copied = false;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        try {
          await navigator.clipboard.writeText("support@leeiq.com");
          copied = true;
        } catch (_) {}
      }
      if (!copied) {
        try {
          const ta = document.createElement("textarea");
          ta.value = "support@leeiq.com";
          ta.style.position = "fixed";
          ta.style.opacity = "0";
          ta.style.left = "-9999px";
          document.body.appendChild(ta);
          ta.select();
          document.execCommand("copy");
          ta.remove();
        } catch (_) {}
      }
      if (footerCopiedBadge) {
        clearTimeout(footerCopyTimer);
        footerCopiedBadge.classList.remove("hidden");
        footerCopyTimer = setTimeout(() => {
          footerCopiedBadge.classList.add("hidden");
        }, 2000);
      }
    });
  }
})();
