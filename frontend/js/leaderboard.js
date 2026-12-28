/**
 * LeeIQ — leaderboard.js
 * Fetches authoritative paginated global rankings from GET /api/leaderboard
 * and personal standing from GET /api/profile/me (zero static mockups, zero client localStorage trust).
 */

async function loadLeaderboardPage() {
  const seasonInfo = document.getElementById("lb-season-info");
  const podiumEl = document.getElementById("lb-podium");
  const rowsEl = document.getElementById("lb-full-rows");
  const userRankBar = document.getElementById("lb-user-rank-bar");
  const refreshBtn = document.getElementById("lb-refresh-btn");

  if (refreshBtn) refreshBtn.textContent = "Refreshing...";
  if (seasonInfo) seasonInfo.textContent = "Loading live rankings from LeeIQ backend...";

  let leaders = [];
  let totalRanked = 0;
  let fetchFailed = false;
  let myAuthoritativeProfile = null;

  try {
    const res = await fetch(`${API}/api/leaderboard?limit=50&offset=0`, { cache: "no-store" });
    if (res.ok) {
      const data = await res.json();
      leaders = Array.isArray(data?.leaderboard)
        ? data.leaderboard
        : (Array.isArray(data) ? data : []);
      totalRanked = Number(data?.total ?? leaders.length);
    } else {
      fetchFailed = true;
    }

    if (currentUser?.id && currentSession?.access_token) {
      try {
        const doFetch =
          typeof window.authenticatedFetch === "function"
            ? window.authenticatedFetch
            : fetch;
        const meRes = await doFetch(`${API}/api/profile/me`, {
          cache: "no-store",
          headers: { Authorization: `Bearer ${currentSession.access_token}` },
        });
        if (meRes.ok) {
          myAuthoritativeProfile = await meRes.json();
        }
      } catch (_) {}
    }
  } catch (err) {
    fetchFailed = true;
    console.warn("Leaderboard fetch failed:", err);
  }

  if (refreshBtn) refreshBtn.textContent = "Refresh";

  if (fetchFailed && leaders.length === 0) {
    if (seasonInfo) seasonInfo.textContent = "Could not reach leaderboard service. Check your connection and click Refresh.";
    if (podiumEl) {
      podiumEl.innerHTML = `<div class="md:col-span-3 py-10 text-center text-rose-400 font-mono bg-surface border border-rose-500/30 rounded-xl">Unable to load leaderboard right now. Click Refresh to retry.</div>`;
    }
    if (rowsEl) {
      rowsEl.innerHTML = `<tr><td colspan="5" class="py-10 text-center text-rose-400 font-mono">Leaderboard request failed.</td></tr>`;
    }
    return;
  }

  if (!leaders || leaders.length === 0) {
    if (seasonInfo) seasonInfo.textContent = "No ranked engineers found yet. Solve a bug in the Workspace to claim #1!";
    if (podiumEl) {
      podiumEl.innerHTML = `<div class="md:col-span-3 py-10 text-center text-zinc-400 bg-surface border border-white/[0.07] rounded-xl">No leaderboard entries yet — solve your first bug to claim #1!</div>`;
    }
    if (rowsEl) {
      rowsEl.innerHTML = `<tr><td colspan="5" class="py-10 text-center text-zinc-400">No submissions recorded yet.</td></tr>`;
    }
    if (userRankBar) userRankBar.classList.add("hidden");
    return;
  }

  if (seasonInfo) {
    seasonInfo.textContent = `Showing top ${leaders.length} of ${totalRanked.toLocaleString()} verified engineers ranked by Total XP.`;
  }

  const formatHandle = (rawHandle) => {
    if (typeof window.formatUserHandle === "function") {
      return window.formatUserHandle(rawHandle);
    }
    const clean = String(rawHandle ?? "").trim().replace(/^@+/, "");
    if (!clean || clean.toLowerCase() === "null" || clean.toLowerCase() === "undefined" || clean.toLowerCase() === "engineer") {
      return "";
    }
    return /^[a-zA-Z0-9_-]{3,20}$/.test(clean) ? `@${clean}` : "";
  };

  // Render Logged-in User Rank Bar (authoritative server stats only)
  if (userRankBar) {
    if (currentUser?.id) {
      const uid = currentUser.id;
      const myRow = leaders.find((p) => (p.user_id || p.id) === uid);
      const myName =
        myAuthoritativeProfile?.full_name ||
        myAuthoritativeProfile?.display_name ||
        myRow?.full_name ||
        myRow?.display_name ||
        myAuthoritativeProfile?.username ||
        myRow?.username ||
        getDisplayUsername(currentUser);
      const myHandle =
        formatHandle(myAuthoritativeProfile?.username || myRow?.username) ||
        (typeof window.getSavedUserHandle === "function" ? window.getSavedUserHandle(currentUser) : "");
      const serverRank = myAuthoritativeProfile?.rank ?? myRow?.rank ?? null;
      const myRankLabel = serverRank ? `#${serverRank}` : "Unranked";
      const myScore = Number(myAuthoritativeProfile?.total_xp ?? myAuthoritativeProfile?.score ?? myRow?.total_xp ?? myRow?.score ?? 0);
      const myStreak = Number(myAuthoritativeProfile?.current_streak ?? myRow?.current_streak ?? myRow?.streak ?? 0);
      const myTotalSolved = Number(myAuthoritativeProfile?.total_solved ?? myRow?.total_solved ?? myRow?.solves ?? 0);
      const myPractice = Number(myAuthoritativeProfile?.practice_solved ?? myRow?.practice_solved ?? 0);
      const myInterview = Number(myAuthoritativeProfile?.interview_solved ?? myRow?.interview_solved ?? 0);
      const myRealWorld = Number(myAuthoritativeProfile?.real_world_solved ?? myRow?.real_world_solved ?? 0);

      userRankBar.classList.remove("hidden");
      userRankBar.innerHTML = `
        <div class="flex items-center gap-3">
          <div class="w-10 h-10 rounded-full bg-white/[0.06] border border-white/[0.12] flex items-center justify-center text-white font-semibold text-sm">
            ${escapeHtml(getInitials(myName))}
          </div>
          <div>
            <div class="text-xs font-medium text-zinc-400">Your Standing</div>
            <div class="text-sm font-semibold text-white flex items-center gap-1.5 flex-wrap">
              <span>${escapeHtml(myName)}</span>
              ${myHandle ? `<span class="text-xs font-mono font-normal text-zinc-400">${escapeHtml(myHandle)}</span>` : ""}
              <span class="text-emerald-400 tabular-nums">${escapeHtml(myRankLabel)}</span>
            </div>
          </div>
        </div>
        <div class="flex items-center gap-6 text-xs tabular-nums flex-wrap">
          <div><span class="text-zinc-400 block text-xs">Total XP</span><span class="text-emerald-400 font-semibold">${myScore.toLocaleString()} xp</span></div>
          <div><span class="text-zinc-400 block text-xs">Streak</span><span class="text-amber-400 font-semibold">⚡ ${myStreak}</span></div>
          <div><span class="text-zinc-400 block text-xs">Solved</span><span class="text-white font-semibold">${myTotalSolved} <span class="text-zinc-500 font-normal">(${myPractice}P / ${myInterview}I / ${myRealWorld}RW)</span></span></div>
        </div>
      `;
    } else {
      userRankBar.classList.add("hidden");
    }
  }

  function buildLeaderboardAvatarHtml(isMe, name) {
    const rawAvatar = isMe && typeof getSavedCustomAvatar === "function" ? getSavedCustomAvatar() : "";
    const safeUrl = typeof sanitizeAvatarUrl === "function" ? sanitizeAvatarUrl(rawAvatar) : "";
    if (safeUrl) {
      const escSrc = typeof escapeHtmlAttr === "function" ? escapeHtmlAttr(safeUrl) : escapeHtml(safeUrl);
      const escAlt = typeof escapeHtmlAttr === "function" ? escapeHtmlAttr(name) : escapeHtml(name);
      return `<img src="${escSrc}" alt="${escAlt}" class="w-full h-full object-cover" />`;
    }
    return escapeHtml(getInitials(name));
  }

  // Render Top 3 Podium
  if (podiumEl) {
    const podiumColors = [
      { badge: "🥇 #1", text: "text-amber-300" },
      { badge: "🥈 #2", text: "text-slate-200" },
      { badge: "🥉 #3", text: "text-amber-500" },
    ];

    podiumEl.innerHTML = leaders.slice(0, 3).map((player, idx) => {
      const style = podiumColors[idx];
      const name = player.full_name || player.display_name || player.username || "Engineer";
      const handle = formatHandle(player.username);
      const profileKey = player.user_id || player.id || name;
      const safeUserParam = encodeURIComponent(profileKey).replace(/'/g, "%27");
      const profileHref = `user-profile.html?user=${safeUserParam}`;
      const isMe = currentUser?.id && (player.user_id || player.id) === currentUser.id;
      const totalSolved = Number(player.total_solved ?? player.solves ?? 0);
      const pracSolved = Number(player.practice_solved ?? 0);
      const intSolved = Number(player.interview_solved ?? 0);
      const rwSolved = Number(player.real_world_solved ?? 0);
      const xpVal = Number(player.total_xp ?? player.score ?? 0);
      const streakVal = Number(player.current_streak ?? player.streak ?? 0);

      const avatarHtml = buildLeaderboardAvatarHtml(isMe, name);

      return `
        <a href="${escapeHtml(profileHref)}" class="group bg-surface border ${isMe ? "border-emerald-500/45" : "border-white/[0.08]"} hover:border-white/20 rounded-xl p-6 flex flex-col justify-between gap-4 transition cursor-pointer">
          <div class="flex items-center justify-between">
            <span class="text-xs font-semibold tabular-nums ${style.text}">${style.badge}</span>
            <div class="flex items-center gap-1.5">
              ${isMe ? '<span class="text-[11px] px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 font-medium">You</span>' : ""}
              <span class="text-xs text-zinc-500 group-hover:text-zinc-300 transition">View Profile →</span>
            </div>
          </div>
          <div class="flex items-center gap-3">
            <div class="w-11 h-11 rounded-full bg-white/[0.05] border border-white/[0.1] flex items-center justify-center text-sm font-semibold text-zinc-100 overflow-hidden transition shrink-0">
              ${avatarHtml}
            </div>
            <div class="min-w-0">
              <div class="text-base font-semibold tracking-[-0.01em] text-white group-hover:text-emerald-300 transition truncate">${escapeHtml(name)}</div>
              ${handle ? `<div class="text-xs font-mono text-zinc-400 truncate">${escapeHtml(handle)}</div>` : ""}
              <div class="text-xs text-zinc-400 tabular-nums mt-0.5">${streakVal} streak · ${totalSolved} solved (${pracSolved}P / ${intSolved}I / ${rwSolved}RW)</div>
            </div>
          </div>
          <div class="pt-3.5 border-t border-white/[0.07] flex items-center justify-between text-xs tabular-nums">
            <span class="text-zinc-400">Total XP</span>
            <span class="text-emerald-400 font-semibold text-sm">${xpVal.toLocaleString()} xp</span>
          </div>
        </a>
      `;
    }).join("");
  }

  // Render Full Rankings Table
  if (rowsEl) {
    rowsEl.innerHTML = leaders.map((player, idx) => {
      const rank = Number(player.rank || (idx + 1));
      const name = player.full_name || player.display_name || player.username || "Engineer";
      const handle = formatHandle(player.username);
      const profileKey = player.user_id || player.id || name;
      const safeUserParam = encodeURIComponent(profileKey).replace(/'/g, "%27");
      const profileHref = `user-profile.html?user=${safeUserParam}`;
      const isMe = currentUser?.id && (player.user_id || player.id) === currentUser.id;
      const rankBadge = rank === 1 ? "🥇" : rank === 2 ? "🥈" : rank === 3 ? "🥉" : `#${rank}`;
      const rowBg = isMe ? "bg-emerald-500/[0.06] hover:bg-emerald-500/[0.09]" : "hover:bg-white/[0.03]";
      const xpVal = Number(player.total_xp ?? player.score ?? 0);
      const streakVal = Number(player.current_streak ?? player.streak ?? 0);
      const totalSolved = Number(player.total_solved ?? player.solves ?? 0);
      const pracSolved = Number(player.practice_solved ?? 0);
      const intSolved = Number(player.interview_solved ?? 0);
      const rwSolved = Number(player.real_world_solved ?? 0);

      const rowAvatarHtml = buildLeaderboardAvatarHtml(isMe, name);

      return `
        <tr data-href="${escapeHtml(profileHref)}" onclick="window.location.href=this.getAttribute('data-href')" class="${rowBg} transition cursor-pointer group">
          <td class="py-3.5 px-4 font-medium tabular-nums text-zinc-400">${rankBadge}</td>
          <td class="py-3.5 px-4">
            <div class="flex items-center gap-2.5 min-w-0">
              <span class="w-7 h-7 rounded-full bg-white/[0.05] border border-white/[0.08] flex items-center justify-center text-[11px] font-medium text-zinc-200 overflow-hidden shrink-0 transition">
                ${rowAvatarHtml}
              </span>
              <a href="${escapeHtml(profileHref)}" onclick="event.stopPropagation()" class="font-medium text-zinc-100 group-hover:text-white transition truncate">${escapeHtml(name)}</a>
              ${handle ? `<span class="text-xs font-mono text-zinc-400 truncate">${escapeHtml(handle)}</span>` : ""}
              ${isMe ? '<span class="text-[11px] px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 font-medium shrink-0">You</span>' : ""}
            </div>
          </td>
          <td class="py-3.5 px-4 text-right font-semibold tabular-nums text-emerald-400">${xpVal.toLocaleString()}</td>
          <td class="py-3.5 px-4 text-center tabular-nums text-amber-400">${streakVal}</td>
          <td class="py-3.5 px-4 text-right tabular-nums text-zinc-300">${totalSolved} <span class="text-[11px] text-zinc-500">(${pracSolved}P / ${intSolved}I / ${rwSolved}RW)</span></td>
        </tr>
      `;
    }).join("");
  }
}

window.loadLeaderboardPage = loadLeaderboardPage;

window.addEventListener("DOMContentLoaded", async () => {
  await initAuth();
  await loadLeaderboardPage();
  supabaseClient.auth.onAuthStateChange(() => {
    loadLeaderboardPage();
  });
});
