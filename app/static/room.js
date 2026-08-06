(function () {
  const CODE = window.LOADOUTDRAFT_CODE;
  const TOKEN_KEY = `loadoutdraft:${CODE}:token`;

  const TIER_LABEL = { common: "Common", uncommon: "Uncommon", rare: "Rare", epic: "Epic", legendary: "Legendary" };
  const TIER_COLOR = {
    common: "var(--tier-common)",
    uncommon: "var(--tier-uncommon)",
    rare: "var(--tier-rare)",
    epic: "var(--tier-epic)",
    legendary: "var(--tier-legendary)",
  };

  const loadingView = document.getElementById("loading-view");
  const nameGateView = document.getElementById("name-gate-view");
  const notFoundView = document.getElementById("not-found-view");
  const roomView = document.getElementById("room-view");
  const roomBody = document.getElementById("room-body");
  const spectatorBanner = document.getElementById("spectator-banner");
  const errorBanner = document.getElementById("error-banner");
  const reconnectingBadge = document.getElementById("reconnecting-badge");

  let ws = null;
  let room = null;
  let yourPlayerId = null;
  let spectator = false;
  let bidAmount = 0;
  let lastMinBid = null;
  let countdownInterval = null;
  let lastDangerSecond = null;
  let lastResolvedCount = null;
  let lastWonCount = null;

  // Short vibration for key beats. Silent on desktop and on iOS Safari, which
  // does not implement the API - purely additive, never required.
  function buzz(ms) {
    try {
      if (navigator.vibrate) navigator.vibrate(ms);
    } catch {
      /* ignore */
    }
  }
  let quickFailCount = 0;
  let rejected = false;

  /** Terminal state: show why we cannot join, and stop retrying. */
  function showRejection(reason, message) {
    const view = document.getElementById("not-found-view");
    const title = document.getElementById("reject-title");
    const body = document.getElementById("reject-body");
    const titles = {
      room_full: "This room is full",
      rate_limited: "Too many attempts",
      not_found: "Room not found",
      unreachable: "Could not reach that room",
    };
    if (title) title.textContent = titles[reason] || titles.not_found;
    if (body) body.textContent = message;
    showView(view);
  }

  function showView(view) {
    [loadingView, nameGateView, notFoundView, roomView].forEach((v) => (v.hidden = v !== view));
  }

  function connect(name) {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const params = new URLSearchParams();
    const token = window.localStorage.getItem(TOKEN_KEY);
    if (token) params.set("token", token);
    else if (name) params.set("name", name);

    const connectStartedAt = Date.now();
    const socket = new WebSocket(`${proto}//${window.location.host}/ws/room/${CODE}?${params}`);
    ws = socket;

    socket.addEventListener("open", () => {
      quickFailCount = 0;
      reconnectingBadge.hidden = true;
    });

    socket.addEventListener("message", (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }
      if (msg.type === "welcome") {
        yourPlayerId = msg.playerId;
        spectator = msg.spectator;
        if (msg.playerId) window.localStorage.setItem(TOKEN_KEY, msg.playerId);
        errorBanner.hidden = true;
        showView(roomView);
        spectatorBanner.hidden = !spectator;
      } else if (msg.type === "state") {
        room = msg.room;
        render();
      } else if (msg.type === "rejected") {
        // The server explained why it will not let us in. Reconnecting would
        // just fail the same way, so stop and show the actual reason.
        rejected = true;
        showRejection(msg.reason, msg.message);
      } else if (msg.type === "error") {
        errorBanner.textContent = msg.message;
        errorBanner.hidden = false;
        setTimeout(() => (errorBanner.hidden = true), 4000);
      }
    });

    socket.addEventListener("close", () => {
      if (rejected) return;

      if (Date.now() - connectStartedAt < 800) quickFailCount += 1;
      else quickFailCount = 0;

      if (quickFailCount >= 3) {
        showRejection("unreachable", "Could not reach that room. Check the code, or try again in a moment.");
        return;
      }
      reconnectingBadge.hidden = roomView.hidden;
      setTimeout(() => connect(name), 1500);
    });
  }

  function send(message) {
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(message));
  }

  const RECENT_NAMES_KEY = "loadoutdraft:recentNames";

  function getRecentNames() {
    try {
      const raw = window.localStorage.getItem(RECENT_NAMES_KEY);
      return raw ? JSON.parse(raw) : [];
    } catch {
      return [];
    }
  }

  function saveRecentName(name) {
    const names = getRecentNames().filter((n) => n.toLowerCase() !== name.toLowerCase());
    names.unshift(name);
    window.localStorage.setItem(RECENT_NAMES_KEY, JSON.stringify(names.slice(0, 6)));
  }

  function init() {
    const token = window.localStorage.getItem(TOKEN_KEY);
    if (token) {
      connect(null);
      return;
    }
    showView(nameGateView);
    const form = document.getElementById("name-form");
    const input = document.getElementById("name-input");
    const submit = document.getElementById("name-submit");
    const recentBox = document.getElementById("recent-names");

    const recentNames = getRecentNames();
    if (recentNames.length) {
      recentBox.hidden = false;
      recentBox.innerHTML = recentNames
        .map((n) => `<button type="button" class="recent-chip">${escapeHtml(n)}</button>`)
        .join("");
      recentBox.querySelectorAll(".recent-chip").forEach((chip) => {
        chip.addEventListener("click", () => {
          input.value = chip.textContent;
          submit.disabled = false;
          input.focus();
        });
      });
    }

    input.addEventListener("input", () => (submit.disabled = !input.value.trim()));
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const name = input.value.trim().slice(0, 24);
      if (!name) return;
      saveRecentName(name);
      showView(loadingView);
      connect(name);
    });
  }

  function render() {
    if (!room) return;
    announceResolution();
    if (room.status === "lobby") renderLobby();
    else if (room.status === "active") renderActive();
    else renderResults();
  }

  /** Surface the result of the round that just ended, so items do not simply
   *  vanish. Fires once per resolution, never on the initial state. */
  function announceResolution() {
    const resolved = room.itemsResolved;
    if (lastResolvedCount === null) {
      lastResolvedCount = resolved;
      lastWonCount = wonCount();
      return;
    }
    if (resolved <= lastResolvedCount) return;
    lastResolvedCount = resolved;

    const sold = room.lastSold;
    if (!sold) return;

    if (sold.winnerId && sold.winnerId === yourPlayerId) {
      showToast(`${sold.emoji} You won ${sold.name} for $${sold.price}`, "win");
      buzz([18, 60, 18]);
    } else if (sold.winnerId) {
      showToast(`${sold.emoji} ${sold.name} went to ${sold.winnerName} for $${sold.price}`);
    } else {
      showToast(`${sold.emoji} ${sold.name} went unsold`);
    }
    lastWonCount = wonCount();
  }

  function wonCount() {
    const you = room && room.players.find((p) => p.id === yourPlayerId);
    return you ? you.wonItems.length : 0;
  }

  let toastTimer = null;
  function showToast(text, kind) {
    let el = document.getElementById("toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "toast";
      document.body.appendChild(el);
    }
    el.className = `toast show ${kind || ""}`;
    el.textContent = text;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  function tierBadge(tier) {
    // Custom-pool items have no rarity, so they render without a badge.
    const color = TIER_COLOR[tier];
    if (!color) return "";
    return `<span class="tier-badge" style="color:${color};border-color:${color};background:color-mix(in oklab, ${color} 14%, transparent);">
      <span class="tier-dot" style="background:${color};"></span>${TIER_LABEL[tier]}
    </span>`;
  }

  function renderLobby() {
    clearInterval(countdownInterval);
    const you = room.players.find((p) => p.id === yourPlayerId) || null;
    const canStart = room.players.length >= 2;
    const openSeats = Math.max(0, room.maxPlayers - room.players.length);

    let playersHtml = room.players
      .map(
        (p) => `<div class="player-row"><span>${escapeHtml(p.name)}</span>${p.isHost ? '<span class="host-tag">Host</span>' : ""}</div>`,
      )
      .join("");
    for (let i = 0; i < openSeats; i++) {
      playersHtml += `<div class="player-row empty">Open seat</div>`;
    }

    const startHtml = you && you.isHost
      ? `<button id="start-btn" class="btn btn-primary start-btn" ${canStart ? "" : "disabled"}>
           <span class="ready-dot ${canStart ? "" : "pulse"}"></span>
           ${canStart ? "Start game" : "Need 2 players"}
         </button>`
      : `<p class="muted" style="margin-top: 2rem;">Waiting on the host to start the game.</p>`;

    roomBody.innerHTML = `
      <p class="eyebrow">${room.subcategoryEmoji} ${escapeHtml(room.subcategoryName)}</p>
      <h1 style="margin-top: 0.5rem;">Waiting for players</h1>
      <p class="muted" style="margin-top: 0.5rem;">
        Budget $${room.budget} per player, ${room.slots} loadout slots, up to ${room.maxPlayers} players,
        ${room.roundSeconds}s per item.
      </p>
      <div class="invite-row">
        <button type="button" id="copy-link" class="btn btn-outline">Copy invite link</button>
        <span class="muted" style="font-size: 0.85rem;">or share the code <strong class="mono">${room.code}</strong></span>
      </div>
      <input id="copy-fallback" class="text-input copy-fallback" readonly hidden />
      <div class="player-list">${playersHtml}</div>
      ${startHtml}
    `;

    const startBtn = document.getElementById("start-btn");
    if (startBtn) startBtn.addEventListener("click", () => send({ type: "start_game" }));

    const copyBtn = document.getElementById("copy-link");
    const copyFallback = document.getElementById("copy-fallback");
    if (copyBtn) {
      copyBtn.addEventListener("click", async () => {
        const url = `${window.location.origin}/room/${room.code}`;

        const succeeded = () => {
          copyFallback.hidden = true;
          copyBtn.textContent = "Link copied";
          copyBtn.classList.add("copied");
          setTimeout(() => {
            copyBtn.textContent = "Copy invite link";
            copyBtn.classList.remove("copied");
          }, 1800);
        };

        // Clipboard access can be unavailable (insecure context) or refused
        // (permission/policy). Either way the user still needs the link, so
        // reveal it pre-selected rather than leaving them stuck.
        const revealForManualCopy = () => {
          copyFallback.value = url;
          copyFallback.hidden = false;
          copyFallback.focus();
          copyFallback.select();
          copyBtn.textContent = "Copy the link above";
        };

        try {
          if (navigator.clipboard && window.isSecureContext) {
            await navigator.clipboard.writeText(url);
            succeeded();
            return;
          }
          const tmp = document.createElement("textarea");
          tmp.value = url;
          tmp.setAttribute("readonly", "");
          tmp.style.position = "fixed";
          tmp.style.opacity = "0";
          document.body.appendChild(tmp);
          tmp.select();
          const ok = document.execCommand("copy");
          document.body.removeChild(tmp);
          if (ok) succeeded();
          else revealForManualCopy();
        } catch {
          revealForManualCopy();
        }
      });
    }
  }

  function renderActive() {
    const you = room.players.find((p) => p.id === yourPlayerId) || null;
    const bidder = room.players.find((p) => p.id === room.currentBidderId) || null;
    const item = room.currentItem;
    const minBid = room.currentBid + 1;
    const youAreLeading = !!you && room.currentBidderId === yourPlayerId;
    // You cannot outbid yourself, so the controls go away while you lead.
    const canBid = !!you && !youAreLeading && you.slotsRemaining > 0 && you.budgetRemaining >= minBid;

    if (lastMinBid !== minBid) {
      bidAmount = minBid;
      lastMinBid = minBid;
    }
    const maxAllowed = you ? Math.max(minBid, you.budgetRemaining) : minBid;
    bidAmount = Math.min(Math.max(bidAmount, minBid), maxAllowed);

    const itemHtml = item
      ? `<div class="item-card">
           <span class="item-emoji">${item.emoji}</span>
           <h2 class="item-name">${escapeHtml(item.name)}</h2>
           ${tierBadge(item.tier)}
           <p class="item-blurb">${escapeHtml(item.blurb)}</p>
           <div class="bid-panel">
             <p class="bid-amount ${youAreLeading ? "yours" : ""}">$${room.currentBid}</p>
             <p class="bid-status ${youAreLeading ? "leading" : ""}">
               ${
                 youAreLeading
                   ? `You are leading at $${room.currentBid}`
                   : bidder
                     ? `${escapeHtml(bidder.name)} is leading`
                     : "No bids yet"
               }
             </p>
           </div>
         </div>`
      : `<div class="item-card"><p class="muted">Waiting for the next item...</p></div>`;

    // One tap per bid. A stepper needed six taps to raise by $5, which does not
    // fit inside an 8 second round.
    const quickBids = [];
    if (you) {
      const budget = you.budgetRemaining;
      quickBids.push({ amount: minBid, label: `Bid $${minBid}`, primary: true });
      for (const bump of [2, 5]) {
        const amount = minBid + bump;
        if (amount <= budget) quickBids.push({ amount, label: `+$${bump}` });
      }
      // Going all-in is a real tactic, and awkward to reach by tapping.
      if (budget > minBid && !quickBids.some((q) => q.amount === budget)) {
        quickBids.push({ amount: budget, label: `All in $${budget}`, allIn: true });
      }
    }

    let bidControlHtml;
    if (!you) {
      bidControlHtml = `<p class="muted" style="margin-top: 1.5rem; text-align: center;">You are watching this round.</p>`;
    } else if (youAreLeading) {
      bidControlHtml = `<div class="bid-control leading-state">
           <span class="leading-check">✓</span>
           <span>Top bid is yours. Wait for someone to outbid you.</span>
         </div>`;
    } else if (canBid) {
      bidControlHtml = `<div class="quick-bids">
        ${quickBids
          .map(
            (q) =>
              `<button type="button" class="quick-bid ${q.primary ? "primary" : ""} ${q.allIn ? "all-in" : ""}"
                 data-amount="${q.amount}">${q.label}</button>`,
          )
          .join("")}
      </div>`;
    } else {
      // canBid is false: out of slots, or cannot afford the next bid.
      const reason =
        you.slotsRemaining <= 0
          ? "Your loadout is full. Sit back and watch."
          : `You need $${minBid} to bid and have $${you.budgetRemaining}.`;
      bidControlHtml = `<div class="bid-control out-state"><span>${reason}</span></div>`;
    }

    const sidebarHtml = room.players
      .map((p) => {
        const pct = Math.max(0, Math.min(100, (p.budgetRemaining / room.budget) * 100));
        const wonHtml = p.wonItems
          .map(
            (w) => `<li><span>${w.emoji} ${escapeHtml(w.name)}</span><span class="mono">$${w.price}</span></li>`,
          )
          .join("");
        const isLeader = p.id === room.currentBidderId;
        return `<div class="player-card ${p.id === yourPlayerId ? "you" : ""} ${isLeader ? "leading" : ""}">
          <div class="player-card-head">
            <span>${escapeHtml(p.name)}${p.id === yourPlayerId ? " (you)" : ""}</span>
            <span class="mono" style="color: var(--gold-500);">$${p.budgetRemaining}</span>
          </div>
          ${isLeader ? `<p class="leading-tag">Leading at $${room.currentBid}</p>` : ""}
          <div class="budget-bar"><div class="budget-bar-fill" style="width:${pct}%;"></div></div>
          ${wonHtml ? `<ul class="won-list">${wonHtml}</ul>` : ""}
        </div>`;
      })
      .join("");

    roomBody.innerHTML = `
      <div class="auction-layout">
        <div>
          <div class="round-head">
            <p class="eyebrow">Item ${room.itemsResolved + 1} of ${room.itemsTotal}</p>
            <div class="timer-ring" id="timer">
              <svg viewBox="0 0 44 44" aria-hidden="true">
                <circle class="timer-track" cx="22" cy="22" r="19" />
                <circle class="timer-progress" id="timer-arc" cx="22" cy="22" r="19" />
              </svg>
              <span class="timer-num" id="timer-num">0</span>
            </div>
          </div>
          ${itemHtml}
          ${bidControlHtml}
        </div>
        <aside class="sidebar">${sidebarHtml}</aside>
      </div>
    `;

    roomBody.querySelectorAll(".quick-bid").forEach((btn) => {
      btn.addEventListener("click", () => {
        const amount = Number(btn.dataset.amount);
        // Disable the whole row immediately: a double-tap on a laggy phone
        // would otherwise fire two bids and overshoot.
        roomBody.querySelectorAll(".quick-bid").forEach((b) => (b.disabled = true));
        buzz(12);
        send({ type: "place_bid", amount });
      });
    });

    clearInterval(countdownInterval);
    tickTimer();
    countdownInterval = setInterval(tickTimer, 100);
  }

  const RING_CIRCUMFERENCE = 2 * Math.PI * 19; // r=19 in the SVG viewBox

  function tickTimer() {
    const el = document.getElementById("timer");
    const num = document.getElementById("timer-num");
    const arc = document.getElementById("timer-arc");
    if (!el || !num || !arc || !room || !room.roundEndsAt) return;

    const msLeft = Math.max(0, room.roundEndsAt - Date.now());
    const secondsLeft = Math.ceil(msLeft / 1000);
    const total = (room.roundSeconds || 8) * 1000;
    const fraction = Math.max(0, Math.min(1, msLeft / total));

    num.textContent = String(secondsLeft);
    arc.style.strokeDasharray = `${RING_CIRCUMFERENCE}`;
    arc.style.strokeDashoffset = `${RING_CIRCUMFERENCE * (1 - fraction)}`;

    const danger = secondsLeft <= 3;
    el.classList.toggle("danger", danger);
    // One pulse per second in the final seconds, not once per animation frame.
    if (danger && secondsLeft !== lastDangerSecond) {
      lastDangerSecond = secondsLeft;
      el.classList.remove("pulse");
      void el.offsetWidth; // restart the CSS animation
      el.classList.add("pulse");
      buzz(8);
    }
    if (!danger) lastDangerSecond = null;
  }

  function renderResults() {
    clearInterval(countdownInterval);
    const verdict = room.verdict;
    const sorted = [...room.players].sort((a, b) => b.wonItems.length - a.wonItems.length);

    const verdictHtml = verdict
      ? `<div class="card verdict-card">
           <p class="eyebrow">AI analysis</p>
           <p class="verdict-headline">${escapeHtml(verdict.headline)}</p>
         </div>`
      : "";

    const cardsHtml = sorted
      .map((p) => {
        const spent = room.budget - p.budgetRemaining;
        const isWinner = verdict && verdict.winnerId === p.id;
        const itemsHtml = p.wonItems.length
          ? p.wonItems
              .map(
                (w) =>
                  `<div class="result-item-row"><span>${w.emoji} ${escapeHtml(w.name)} ${tierBadge(w.tier)}</span><span class="mono">$${w.price}</span></div>`,
              )
              .join("")
          : `<p class="muted" style="margin-top: 0.6rem; font-size: 0.9rem;">Walked away empty-handed.</p>`;
        const line = verdict && verdict.lines[p.id];
        return `<div class="card ${p.id === yourPlayerId ? "you" : ""}" style="${p.id === yourPlayerId ? "border-color: var(--gold-500);" : ""}">
          <div class="result-card-head">
            <h3>${isWinner ? "\u{1F3C6} " : ""}${escapeHtml(p.name)}${p.id === yourPlayerId ? " (you)" : ""}</h3>
            <span class="mono muted" style="font-size: 0.85rem;">$${spent} spent</span>
          </div>
          ${itemsHtml}
          ${line ? `<p class="verdict-line">${escapeHtml(line)}</p>` : ""}
        </div>`;
      })
      .join("");

    roomBody.innerHTML = `
      <p class="eyebrow">${room.subcategoryEmoji} ${escapeHtml(room.subcategoryName)}</p>
      <h1 style="margin-top: 0.5rem;">Final loadouts</h1>
      <p class="muted" style="margin-top: 0.5rem;">The draft is over. Here is what everyone walked away with.</p>
      ${verdictHtml}
      <div class="results-grid">${cardsHtml}</div>
    `;
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  init();
})();
