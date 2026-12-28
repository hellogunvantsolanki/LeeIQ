/**
 * LeeIQ — contact.js
 * Handles /contact form validation, honeypot spam filter, Supabase submission
 * into public.contact_messages, auth prefill, ?topic=bug subject prefill,
 * 2,000-char live counter, clipboard email copy, and 15s submit cooldown.
 */
(function () {
  const SUPPORT_EMAIL = "support@leeiq.com";
  const MAX_MESSAGE_LEN = 2000;
  const COOLDOWN_MS = 15000;
  const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

  let cooldownUntil = 0;
  let cooldownTimer = null;
  let copyFeedbackTimer = null;
  let userTouchedName = false;
  let userTouchedEmail = false;
  let userTouchedSubject = false;

  async function writeClipboardText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_) {}
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      return true;
    } catch (_) {
      return false;
    }
  }

  async function copyContactSupportEmail() {
    const btn = document.getElementById("contact-copy-email-btn");
    await writeClipboardText(SUPPORT_EMAIL);
    if (btn) {
      clearTimeout(copyFeedbackTimer);
      btn.textContent = "✓ Copied!";
      btn.classList.add("text-emerald-300", "border-emerald-500/40");
      copyFeedbackTimer = setTimeout(() => {
        btn.textContent = "Copy";
        btn.classList.remove("text-emerald-300", "border-emerald-500/40");
      }, 2000);
    }
  }
  window.copyContactSupportEmail = copyContactSupportEmail;

  function updateMessageCounter() {
    const msgEl = document.getElementById("contact-message");
    const counterEl = document.getElementById("contact-char-counter");
    if (!msgEl || !counterEl) return;
    const len = String(msgEl.value || "").length;
    counterEl.textContent = `${len.toLocaleString()} / 2,000`;
    counterEl.classList.toggle("text-amber-300", len >= 1800 && len < MAX_MESSAGE_LEN);
    counterEl.classList.toggle("text-rose-400", len >= MAX_MESSAGE_LEN);
    counterEl.classList.toggle("text-zinc-400", len < 1800);
  }

  function clearContactFieldErrors() {
    const map = [
      ["contact-name", "err-contact-name"],
      ["contact-email", "err-contact-email"],
      ["contact-subject", "err-contact-subject"],
      ["contact-message", "err-contact-message"],
    ];
    map.forEach(([inputId, errId]) => {
      const inputEl = document.getElementById(inputId);
      const errEl = document.getElementById(errId);
      inputEl?.classList.remove("border-rose-500/70", "focus:border-rose-400");
      if (errEl) {
        errEl.textContent = "";
        errEl.classList.add("hidden");
      }
    });
  }

  function showContactFieldErrors(errors) {
    const pairs = {
      name: ["contact-name", "err-contact-name"],
      email: ["contact-email", "err-contact-email"],
      subject: ["contact-subject", "err-contact-subject"],
      message: ["contact-message", "err-contact-message"],
    };
    let firstInvalid = null;
    Object.entries(errors || {}).forEach(([field, msg]) => {
      const pair = pairs[field];
      if (!pair) return;
      const inputEl = document.getElementById(pair[0]);
      const errEl = document.getElementById(pair[1]);
      if (inputEl) {
        inputEl.classList.add("border-rose-500/70", "focus:border-rose-400");
        if (!firstInvalid) firstInvalid = inputEl;
      }
      if (errEl) {
        errEl.textContent = msg;
        errEl.classList.remove("hidden");
      }
    });
    if (firstInvalid && typeof firstInvalid.focus === "function") {
      firstInvalid.focus();
    }
  }

  function setStatusBanner(type, message, showSendAnother = false) {
    const banner = document.getElementById("contact-status-banner");
    const textEl = document.getElementById("contact-status-text");
    const anotherBtn = document.getElementById("contact-send-another-btn");
    if (!banner || !textEl) return;

    if (!message) {
      banner.classList.add("hidden");
      textEl.textContent = "";
      anotherBtn?.classList.add("hidden");
      return;
    }

    banner.className =
      type === "success"
        ? "rounded-xl px-4 py-3 text-xs sm:text-[13px] flex flex-wrap items-center justify-between gap-2 bg-emerald-500/10 border border-emerald-500/30 text-emerald-300"
        : "rounded-xl px-4 py-3 text-xs sm:text-[13px] flex flex-wrap items-center justify-between gap-2 bg-rose-500/10 border border-rose-500/30 text-rose-300";
    textEl.textContent = message;
    if (anotherBtn) {
      anotherBtn.classList.toggle("hidden", !showSendAnother);
    }
    banner.classList.remove("hidden");
  }

  function validateContactInput(raw) {
    const name = String(raw?.name ?? "").replace(/[\x00-\x1f\x7f]/g, "").trim();
    const email = String(raw?.email ?? "").replace(/[\x00-\x1f\x7f]/g, "").trim();
    const subject = String(raw?.subject ?? "").replace(/[\x00-\x1f\x7f]/g, "").trim();
    const message = String(raw?.message ?? "").replace(/\r\n?/g, "\n").trim();

    const errors = {};
    if (!name) {
      errors.name = "Please enter your name.";
    } else if (name.length > 120) {
      errors.name = "Name must be 120 characters or fewer.";
    }

    if (!email) {
      errors.email = "Please enter your email address.";
    } else if (email.length > 254 || !EMAIL_REGEX.test(email)) {
      errors.email = "Please enter a valid email address.";
    }

    if (!subject) {
      errors.subject = "Please enter a subject.";
    } else if (subject.length > 200) {
      errors.subject = "Subject must be 200 characters or fewer.";
    }

    if (!message) {
      errors.message = "Please enter a message.";
    } else if (message.length > MAX_MESSAGE_LEN) {
      errors.message = `Message must be ${MAX_MESSAGE_LEN.toLocaleString()} characters or fewer.`;
    }

    return {
      valid: Object.keys(errors).length === 0,
      errors,
      cleaned: { name, email, subject, message },
    };
  }

  function startCooldown() {
    cooldownUntil = Date.now() + COOLDOWN_MS;
    const submitBtn = document.getElementById("contact-submit-btn");
    const noteEl = document.getElementById("contact-cooldown-note");

    const tick = () => {
      const remainingSec = Math.ceil((cooldownUntil - Date.now()) / 1000);
      if (remainingSec <= 0) {
        clearInterval(cooldownTimer);
        cooldownTimer = null;
        cooldownUntil = 0;
        if (submitBtn) {
          submitBtn.disabled = false;
          submitBtn.textContent = "Send Message";
        }
        if (noteEl) noteEl.textContent = "";
        return;
      }
      if (submitBtn) {
        submitBtn.disabled = true;
        submitBtn.textContent = `Sent (${remainingSec}s)`;
      }
      if (noteEl) {
        noteEl.textContent = `You can send another message in ${remainingSec}s.`;
      }
    };

    clearInterval(cooldownTimer);
    tick();
    cooldownTimer = setInterval(tick, 1000);
  }

  function resetContactAnother() {
    setStatusBanner("", "", false);
    const subjectEl = document.getElementById("contact-subject");
    const messageEl = document.getElementById("contact-message");
    if (subjectEl) {
      const topic = (new URLSearchParams(window.location.search).get("topic") || "").trim().toLowerCase();
      subjectEl.value = topic === "bug" ? "Bug Report: " : "";
    }
    if (messageEl) messageEl.value = "";
    updateMessageCounter();
    clearContactFieldErrors();
    subjectEl?.focus();
  }
  window.resetContactAnother = resetContactAnother;

  async function handleContactSubmit(event) {
    if (event) event.preventDefault();
    clearContactFieldErrors();
    setStatusBanner("", "", false);

    if (Date.now() < cooldownUntil) {
      const waitSec = Math.max(1, Math.ceil((cooldownUntil - Date.now()) / 1000));
      setStatusBanner("error", `Please wait ${waitSec}s before sending another message.`);
      return;
    }

    const nameEl = document.getElementById("contact-name");
    const emailEl = document.getElementById("contact-email");
    const subjectEl = document.getElementById("contact-subject");
    const messageEl = document.getElementById("contact-message");
    const honeypotEl = document.getElementById("contact-website");
    const submitBtn = document.getElementById("contact-submit-btn");

    const validation = validateContactInput({
      name: nameEl?.value,
      email: emailEl?.value,
      subject: subjectEl?.value,
      message: messageEl?.value,
    });

    if (!validation.valid) {
      showContactFieldErrors(validation.errors);
      return;
    }

    // Honeypot check: bots filling hidden "website" field get silent fake success without DB write
    if (honeypotEl && String(honeypotEl.value || "").trim() !== "") {
      if (subjectEl) subjectEl.value = "";
      if (messageEl) messageEl.value = "";
      updateMessageCounter();
      setStatusBanner("success", "Message sent! We'll get back to you soon.", true);
      startCooldown();
      return;
    }

    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = "Sending...";
    }

    try {
      let userId = null;
      if (window.supabaseClient?.auth?.getSession) {
        const { data } = await window.supabaseClient.auth.getSession();
        userId = data?.session?.user?.id || null;
      }

      if (!window.supabaseClient) {
        throw new Error("Supabase client is unavailable.");
      }

      const payload = {
        user_id: userId,
        name: validation.cleaned.name,
        email: validation.cleaned.email,
        subject: validation.cleaned.subject,
        message: validation.cleaned.message,
      };

      const { error } = await window.supabaseClient
        .from("contact_messages")
        .insert([payload]);

      if (error) {
        throw new Error(error.message || "Could not submit your message.");
      }

      if (subjectEl) subjectEl.value = "";
      if (messageEl) messageEl.value = "";
      updateMessageCounter();
      setStatusBanner("success", "Message sent! We'll get back to you soon.", true);
      startCooldown();
    } catch (err) {
      console.warn("Contact submission failed:", err);
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = "Send Message";
      }
      setStatusBanner(
        "error",
        err?.message
          ? `Could not send message (${err.message}). You can also copy ${SUPPORT_EMAIL} from the left.`
          : `Could not send message right now. Please try again or copy ${SUPPORT_EMAIL}.`,
      );
    }
  }
  window.handleContactSubmit = handleContactSubmit;

  function applyAuthPrefill(user) {
    if (!user) return;
    const nameEl = document.getElementById("contact-name");
    const emailEl = document.getElementById("contact-email");

    if (nameEl && !userTouchedName && !nameEl.value.trim()) {
      let preferredName = "";
      try {
        const cached = JSON.parse(localStorage.getItem(`lintiq_user_profile_${user.id}`) || "null");
        preferredName =
          (cached?.full_name || "").trim() ||
          (cached?.username || "").trim();
      } catch (_) {}
      if (!preferredName && typeof window.getDisplayUsername === "function") {
        preferredName = window.getDisplayUsername(user);
      }
      if (preferredName && preferredName !== "Engineer") {
        nameEl.value = preferredName;
      }
    }

    if (emailEl && !userTouchedEmail && !emailEl.value.trim() && user.email) {
      emailEl.value = String(user.email).trim();
    }
  }

  function applyUrlTopicPrefill() {
    const subjectEl = document.getElementById("contact-subject");
    if (!subjectEl || userTouchedSubject || subjectEl.value.trim()) return;
    const topic = (new URLSearchParams(window.location.search).get("topic") || "")
      .trim()
      .toLowerCase();
    if (topic === "bug") {
      subjectEl.value = "Bug Report: ";
    }
  }

  async function initContactPage() {
    const nameEl = document.getElementById("contact-name");
    const emailEl = document.getElementById("contact-email");
    const subjectEl = document.getElementById("contact-subject");
    const messageEl = document.getElementById("contact-message");

    nameEl?.addEventListener("input", () => { userTouchedName = true; });
    emailEl?.addEventListener("input", () => { userTouchedEmail = true; });
    subjectEl?.addEventListener("input", () => { userTouchedSubject = true; });
    messageEl?.addEventListener("input", updateMessageCounter);

    applyUrlTopicPrefill();
    updateMessageCounter();

    if (typeof window.initAuth === "function") {
      const authState = await window.initAuth();
      applyAuthPrefill(authState?.user || window.currentUser || null);
    }

    if (window.supabaseClient?.auth?.onAuthStateChange) {
      window.supabaseClient.auth.onAuthStateChange((_event, session) => {
        applyAuthPrefill(session?.user || null);
      });
    }
  }

  window._contactTestHooks = {
    validateContactInput,
    handleContactSubmit,
    applyUrlTopicPrefill,
    applyAuthPrefill,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initContactPage);
  } else {
    initContactPage();
  }
})();
