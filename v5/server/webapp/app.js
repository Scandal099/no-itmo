/* NO ITMO Telegram Mini App — 1-Bit Void / Invert Client */
(function () {
  "use strict";

  const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  const params = new URLSearchParams(window.location.search);
  const PREVIEW_MODE = params.get("preview") === "1";

  const state = {
    initData: tg && tg.initData ? tg.initData : "",
    activeTab: "shop",
    activeCat: "sub",
    data: null,
    selectedPlanCode: null,
    pendingInvoiceId: null,
    pendingPayUrl: null,
    firstBootDone: false,
  };

  // ---------------- Theme Management (Meta color-scheme + Telegram chrome sync)

  const colorMeta = document.querySelector('meta[name="color-scheme"]');

  function resolvedScheme() {
    const content = colorMeta ? colorMeta.content : "dark";
    if (content === "dark" || content === "light") return content;
    return window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  }

  function syncThemeUI() {
    const scheme = resolvedScheme();
    const tag = document.getElementById("theme-tag");
    if (tag) tag.textContent = scheme === "dark" ? "VOID // 1-BIT" : "INVERT // 1-BIT";
    if (tg) {
      try {
        const bg = scheme === "dark" ? "#050505" : "#FAFAFA";
        tg.setHeaderColor(bg);
        tg.setBackgroundColor(bg);
      } catch (e) {}
    }
    drawPixelBackdrop();
  }

  function toggleTheme() {
    const prevScheme = resolvedScheme();
    const target = prevScheme === "dark" ? "light" : "dark";
    try {
      localStorage.setItem("noitmo-color-scheme", target);
    } catch (e) {}
    if (colorMeta) colorMeta.content = target;
    haptic("selection");
    syncThemeUI();
    playPixelDissolve({ duration: 540, fillDark: prevScheme === "dark", cell: 4 });
    scrambleElement(document.querySelector(".brand-wordmark"), { duration: 640 });
    scrambleElement(document.getElementById("theme-tag"), { duration: 520, delay: 80 });
  }

  window.addEventListener("storage", (e) => {
    if (e.key === "noitmo-color-scheme") {
      colorMeta.content = e.newValue === "dark" || e.newValue === "light" ? e.newValue : "light dark";
      syncThemeUI();
    }
  });

  // ---------------- Haptics & Toast

  function haptic(kind) {
    if (!tg || !tg.HapticFeedback) return;
    try {
      if (kind === "selection") tg.HapticFeedback.selectionChanged();
      else if (kind === "success") tg.HapticFeedback.notificationOccurred("success");
      else if (kind === "error") tg.HapticFeedback.notificationOccurred("error");
      else tg.HapticFeedback.impactOccurred("light");
    } catch (e) {}
  }

  let toastTimer = null;
  function showToast(msg) {
    const el = document.getElementById("toast");
    if (!el) return;
    el.textContent = msg;
    const canPopover = typeof el.showPopover === "function";
    if (canPopover) {
      try {
        if (el.matches(":popover-open")) el.hidePopover();
        el.showPopover();
      } catch (e) {
        el.classList.add("is-visible");
      }
    } else {
      el.classList.add("is-visible");
    }
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      if (canPopover) {
        try {
          if (el.matches(":popover-open")) el.hidePopover();
        } catch (e) {}
      }
      el.classList.remove("is-visible");
    }, 2600);
  }

  async function copyText(text, label) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      haptic("success");
      showToast(label || "Скопировано");
    } catch (e) {
      showToast("Не удалось скопировать");
    }
  }

  // ---------------- 1-Bit Bayer Edge Dither + Animated Floating '+' Crosses Backdrop

  const BAYER4 = [
    [0, 8, 2, 10],
    [12, 4, 14, 6],
    [3, 11, 1, 9],
    [15, 7, 13, 5],
  ];

  const REDUCED_MOTION = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  let bgParticles = [];
  let bgRaf = null;
  let bgLastTs = 0;

  function initBgParticles(cw, ch) {
    bgParticles = [];
    const count = 28;
    for (let i = 0; i < count; i++) {
      bgParticles.push({
        x: Math.random() * cw,
        y: Math.random() * ch,
        vy: 0.012 + Math.random() * 0.022,
        phase: Math.random() * Math.PI * 2,
        kind: i % 2 === 0 ? "cross" : i % 3 === 0 ? "dot2" : "dot1",
      });
    }
  }

  function drawPixelBackdrop(ts) {
    const canvas = document.getElementById("bg-canvas");
    if (!canvas) return;
    const w = Math.max(1, Math.floor(window.innerWidth));
    const h = Math.max(1, Math.floor(window.innerHeight));
    const cell = 1.5;
    const cw = Math.ceil(w / cell);
    const ch = Math.ceil(h / cell);
    if (canvas.width !== cw || canvas.height !== ch) {
      canvas.width = cw;
      canvas.height = ch;
      initBgParticles(cw, ch);
    } else if (!bgParticles.length) {
      initBgParticles(cw, ch);
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const isDark = resolvedScheme() === "dark";
    ctx.clearRect(0, 0, cw, ch);

    // Floating 1-bit pixel '+' crosses & crisp dots (чистый фон без крайнего дизеринга)
    const now = typeof ts === "number" ? ts : performance.now();
    const dt = bgLastTs ? Math.min(80, now - bgLastTs) : 0;
    bgLastTs = now;
    const animate = !REDUCED_MOTION() && !PREVIEW_MODE;
    const isWinterSale = !!(state.data && state.data.seasonal_sale && state.data.seasonal_sale.active);
    for (let i = 0; i < bgParticles.length; i++) {
      const pt = bgParticles[i];
      if (animate && dt > 0) {
        if (isWinterSale) {
          pt.y += pt.vy * dt * 0.28;
          pt.x += Math.sin(now * 0.001 + pt.phase) * 0.04;
          if (pt.y > ch + 4) {
            pt.y = -4;
            pt.x = Math.random() * cw;
          }
        } else {
          pt.y -= pt.vy * dt * 0.25;
          if (pt.y < -4) {
            pt.y = ch + 4;
            pt.x = Math.random() * cw;
          }
        }
      }
      const pulse = 0.5 + 0.5 * Math.sin(now * 0.0014 + pt.phase);
      const a = isDark ? 0.14 + pulse * 0.30 : 0.12 + pulse * 0.24;
      ctx.fillStyle = isDark ? "rgba(245,245,245," + a.toFixed(2) + ")" : "rgba(8,8,8," + a.toFixed(2) + ")";
      const px = Math.floor(pt.x);
      const py = Math.floor(pt.y);
      if (pt.kind === "cross") {
        ctx.fillRect(px, py - 1, 1, 3);
        ctx.fillRect(px - 1, py, 3, 1);
      } else if (pt.kind === "dot2") {
        ctx.fillRect(px, py, 2, 2);
      } else {
        ctx.fillRect(px, py, 1, 1);
      }
    }
  }

  function startBgLoop() {
    if (bgRaf || REDUCED_MOTION() || PREVIEW_MODE) return;
    let lastDraw = 0;
    function tick(ts) {
      if (!document.hidden && ts - lastDraw >= 55) {
        lastDraw = ts;
        drawPixelBackdrop(ts);
      }
      bgRaf = requestAnimationFrame(tick);
    }
    bgRaf = requestAnimationFrame(tick);
  }

  // ---------------- 1-Bit Random Pixel Dissolve Curtain

  let fxRaf = null;
  function playPixelDissolve(opts) {
    if (REDUCED_MOTION() || PREVIEW_MODE) return;
    const canvas = document.getElementById("fx-canvas");
    if (!canvas) return;
    if (fxRaf) cancelAnimationFrame(fxRaf);

    const cell = (opts && opts.cell) || 8;
    const duration = (opts && opts.duration) || 640;
    const fillDark = opts && typeof opts.fillDark === "boolean" ? opts.fillDark : resolvedScheme() === "dark";
    const cols = Math.ceil(window.innerWidth / cell);
    const rows = Math.ceil(window.innerHeight / cell);
    canvas.width = cols;
    canvas.height = rows;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const total = cols * rows;
    const thresholds = new Float32Array(total);
    for (let i = 0; i < total; i++) {
      const r = Math.random();
      const rowBias = (Math.floor(i / cols) / Math.max(1, rows)) * 0.18;
      thresholds[i] = r * 0.82 + rowBias;
    }

    const bgColor = fillDark ? "#050505" : "#fafafa";
    const glintColor = fillDark ? "#f5f5f5" : "#080808";
    canvas.classList.add("is-active");
    const t0 = performance.now();

    function step(now) {
      const p = Math.min(1, (now - t0) / duration);
      ctx.clearRect(0, 0, cols, rows);
      const bandLo = p;
      const bandHi = Math.min(1, p + 0.085);

      ctx.fillStyle = bgColor;
      for (let i = 0; i < total; i++) {
        if (thresholds[i] > bandLo) {
          ctx.fillRect(i % cols, (i / cols) | 0, 1, 1);
        }
      }
      ctx.fillStyle = glintColor;
      for (let i = 0; i < total; i += 3) {
        const th = thresholds[i];
        if (th >= bandLo && th <= bandHi) {
          ctx.fillRect(i % cols, (i / cols) | 0, 1, 1);
        }
      }

      if (p < 1) {
        fxRaf = requestAnimationFrame(step);
      } else {
        ctx.clearRect(0, 0, cols, rows);
        canvas.classList.remove("is-active");
        fxRaf = null;
      }
    }
    fxRaf = requestAnimationFrame(step);
  }

  // ---------------- Character-by-Character Text Scramble

  const GLYPHS = "01#/+-=*[]_<>";
  const scrambleTimers = new WeakMap();

  function scrambleElement(el, opts) {
    if (!el) return;
    const target = (opts && opts.text) || el.getAttribute("data-scramble") || el.textContent || "";
    if (REDUCED_MOTION() || PREVIEW_MODE || !target.trim()) {
      el.textContent = target;
      return;
    }
    const prev = scrambleTimers.get(el);
    if (prev) cancelAnimationFrame(prev);

    const dur = (opts && opts.duration) || 680;
    const delay = (opts && opts.delay) || 0;
    const t0 = performance.now() + delay;

    function frame(now) {
      if (now < t0) {
        scrambleTimers.set(el, requestAnimationFrame(frame));
        return;
      }
      const p = Math.min(1, (now - t0) / dur);
      const eased = 1 - Math.pow(1 - p, 2);
      const tick = Math.floor(now / 42);
      let out = "";
      for (let i = 0; i < target.length; i++) {
        const ch = target[i];
        if (ch === " " || ch === "·" || ch === "/" || ch === "\n") {
          out += ch;
        } else if (i / Math.max(1, target.length) < eased) {
          out += ch;
        } else {
          out += GLYPHS[(tick + i * 7 + (i % 3) * 5) % GLYPHS.length];
        }
      }
      el.textContent = out;
      if (p < 1) {
        scrambleTimers.set(el, requestAnimationFrame(frame));
      } else {
        el.textContent = target;
        scrambleTimers.delete(el);
      }
    }
    scrambleTimers.set(el, requestAnimationFrame(frame));
  }

  function scrambleVisibleView(viewEl) {
    if (!viewEl || REDUCED_MOTION() || PREVIEW_MODE) return;
    const nodes = viewEl.querySelectorAll(".hero-title, .section-title, .key-code, .metric-val, .plan-name, .plan-rub, .badge-mono");
    let idx = 0;
    nodes.forEach((node) => {
      if (node.offsetParent === null) return;
      scrambleElement(node, { duration: 540, delay: Math.min(260, idx * 42) });
      idx++;
    });
  }

  // ---------------- API Helpers

  async function apiFetch(path, opts) {
    const headers = Object.assign(
      { "Content-Type": "application/json", "X-Telegram-Init-Data": state.initData },
      (opts && opts.headers) || {}
    );
    const resp = await fetch(path, Object.assign({}, opts, { headers }));
    let data = {};
    try {
      data = await resp.json();
    } catch (e) {}
    if (!resp.ok) {
      throw new Error(data.detail || data.message || "Ошибка сервера (" + resp.status + ")");
    }
    return data;
  }

  // ---------------- Preview Fixture (for QA outside Telegram with ?preview=1)

  function buildPreviewData() {
    const byokPreview = params.get("byok") === "1";
    const emptyPreview = params.get("empty") === "1";
    const pendingPreview = params.get("pending") === "1";
    return {
      ok: true,
      user: { id: 6590068857, username: "miniscandal", first_name: "MiniScandal" },
      has_used_trial: !emptyPreview,
      api_url: "https://no-itmo-scandal099.waw0.amvera.tech",
      bot_username: "no_itmo_bot",
      download_url_win: "https://github.com/Scandal099/no-itmo/releases/download/v5.0.0/NO_ITMO_v5_Setup.exe",
      download_url_mac: "https://github.com/Scandal099/no-itmo/releases/download/v4.0.4/NO_ITMO-macOS-arm64.dmg",
      download_url_mac_arm_dmg: "https://github.com/Scandal099/no-itmo/releases/download/v4.0.4/NO_ITMO-macOS-arm64.dmg",
      download_url_mac_arm_pkg: "https://github.com/Scandal099/no-itmo/releases/download/v4.0.4/NO_ITMO-macOS-arm64.pkg",
      download_url_mac_intel_dmg: "https://github.com/Scandal099/no-itmo/releases/download/v4.0.4/NO_ITMO-macOS-x86_64.dmg",
      download_url_mac_intel_pkg: "https://github.com/Scandal099/no-itmo/releases/download/v4.0.4/NO_ITMO-macOS-x86_64.pkg",
      download_win_tg_file: false,
      download_mac_tg_file: false,
      tickets: [
        { code: "T-4821", status: "answered", message: "Как подключить второй ПК?", reply: "Просто войдите по @username на втором ПК — лимит до 2 устройств.", created_at: Date.now() / 1000 - 3600 },
      ],
      cryptobot_enabled: true,
      stars_enabled: true,
      byok_plan_enabled: false,
      sbp_live: true,
      platega_enabled: true,
      seasonal_sale: {
        active: true,
        pct: 50,
        code: "NY2027",
        title: "НОВОГОДНИЕ СКИДКИ",
        until_label: "до 7 января",
        starts_at: Math.floor(Date.UTC(2026, 11, 27, 21, 0, 0) / 1000),
        ends_at: Math.floor(Date.UTC(2027, 0, 7, 20, 59, 59) / 1000),
      },
      referral: {
        link: "https://t.me/no_itmo_bot?start=ref_6590068857",
        invited_count: 3,
        paid_referrals_count: 2,
        total_earned_credits: 35,
        total_earned_fast: 32,
        total_earned_pro: 3,
        total_earned_ultra: 0,
        bonus_rub: 0,
        has_welcome_discount: false,
        welcome_pct: 0,
      },
      byok_hosts: {
        gemini: "https://no-itmo-scandal099.waw0.amvera.tech/byok/gemini",
        openrouter: "https://no-itmo-scandal099.waw0.amvera.tech/byok/openrouter/v1",
        openai: "https://no-itmo-scandal099.waw0.amvera.tech/byok/openai/v1",
        ping: "https://no-itmo-scandal099.waw0.amvera.tech/v1/byok/ping",
      },
      devices: emptyPreview
        ? []
        : [{ device_name: "DESKTOP-ITMO", hwid_short: "a1b2c3d4", last_seen: Date.now() / 1000 }],
      pending_logins: pendingPreview
        ? [{ request_id: "demo123", code: "7K4M", device_name: "WIN11-LAPTOP", hwid: "demo", created_at: Date.now() / 1000 }]
        : [],
      license: emptyPreview
        ? null
        : {
            license_key: byokPreview ? "SL-BYOK-9901" : "NOITMO-TEST-0001",
            plan: byokPreview ? "byok" : "pro",
            plan_title: byokPreview ? "Свой API · Навсегда" : "Pro Ultra · 500 решений (30 дн.)",
            credits_left: byokPreview ? 15 : 440,
            pro_credits_left: byokPreview ? 3 : 45,
            ultra_credits_left: byokPreview ? 0 : 15,
            expires_at: byokPreview ? 4950000000 : Date.now() / 1000 + 28 * 86400,
            max_devices: 2,
            devices_used: 1,
            status: "active",
            allow_byok: byokPreview,
            pro_tier: byokPreview ? "hydrogen" : "argon",
            is_lifetime: byokPreview,
          },
      plans: {
        starter: { code: "starter", category: "sub", title: "Старт · 100 решений", price_rub: 125, orig_price_rub: 250, price_usdt: 1.5, orig_price_usdt: 3, price_stars: 75, orig_price_stars: 150, discount_pct: 50, promo_pct: 50, seasonal_sale_applied: true, seasonal_sale_until: "до 7 января", total_saved_rub: 125, days: 30, credits: 90, pro_credits: 10, ultra_credits: 0, max_devices: 2, pro_tier: "hydrogen", allow_byok: false, is_pack: false, is_lifetime: false },
        standard: { code: "standard", category: "sub", title: "Оптимум · 220 решений", price_rub: 250, orig_price_rub: 500, price_usdt: 3, orig_price_usdt: 6, price_stars: 150, orig_price_stars: 300, discount_pct: 50, promo_pct: 50, seasonal_sale_applied: true, seasonal_sale_until: "до 7 января", total_saved_rub: 250, days: 30, credits: 195, pro_credits: 25, ultra_credits: 0, max_devices: 2, pro_tier: "hydrogen", allow_byok: false, is_pack: false, is_lifetime: false },
        pro: { code: "pro", category: "sub", title: "Pro Ultra · 500 решений", price_rub: 750, orig_price_rub: 1500, price_usdt: 9, orig_price_usdt: 18, price_stars: 450, orig_price_stars: 900, discount_pct: 50, promo_pct: 50, seasonal_sale_applied: true, seasonal_sale_until: "до 7 января", total_saved_rub: 750, days: 30, credits: 440, pro_credits: 45, ultra_credits: 15, max_devices: 2, pro_tier: "argon", allow_byok: false, is_pack: false, is_lifetime: false },
        pack50: { code: "pack50", category: "pack", title: "Пакет 50 решений", price_rub: 100, orig_price_rub: 199, price_usdt: 1.26, orig_price_usdt: 2.5, price_stars: 60, orig_price_stars: 120, discount_pct: 50, promo_pct: 50, seasonal_sale_applied: true, seasonal_sale_until: "до 7 января", total_saved_rub: 99, days: 180, credits: 45, pro_credits: 5, ultra_credits: 0, max_devices: 2, pro_tier: "hydrogen", allow_byok: false, is_pack: true, is_lifetime: false },
        pack100: { code: "pack100", category: "pack", title: "Пакет 100 решений", price_rub: 174, orig_price_rub: 349, price_usdt: 2.09, orig_price_usdt: 4.2, price_stars: 105, orig_price_stars: 210, discount_pct: 50, promo_pct: 50, seasonal_sale_applied: true, seasonal_sale_until: "до 7 января", total_saved_rub: 175, days: 180, credits: 90, pro_credits: 10, ultra_credits: 0, max_devices: 2, pro_tier: "hydrogen", allow_byok: false, is_pack: true, is_lifetime: false },
        pack250: { code: "pack250", category: "pack", title: "Пакет 250 решений", price_rub: 374, orig_price_rub: 749, price_usdt: 4.49, orig_price_usdt: 9, price_stars: 225, orig_price_stars: 450, discount_pct: 50, promo_pct: 50, seasonal_sale_applied: true, seasonal_sale_until: "до 7 января", total_saved_rub: 375, days: 180, credits: 225, pro_credits: 25, ultra_credits: 0, max_devices: 2, pro_tier: "hydrogen", allow_byok: false, is_pack: true, is_lifetime: false },
        pack_ultra: { code: "pack_ultra", category: "pack", title: "Пакет 10 Ultra (Carbon)", price_rub: 195, orig_price_rub: 390, price_usdt: 2.35, orig_price_usdt: 4.7, price_stars: 118, orig_price_stars: 235, discount_pct: 50, promo_pct: 50, seasonal_sale_applied: true, seasonal_sale_until: "до 7 января", total_saved_rub: 195, days: 180, credits: 0, pro_credits: 0, ultra_credits: 10, max_devices: 2, pro_tier: "argon", allow_byok: false, is_pack: true, is_lifetime: false },
      },
    };
  }

  // ---------------- Rendering

  function fmtDate(ts) {
    const d = new Date(ts * 1000);
    const dd = String(d.getDate()).padStart(2, "0");
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const yy = d.getFullYear();
    return dd + "." + mm + "." + yy;
  }

  function renderPendingLogins(list) {
    const panel = document.getElementById("pending-logins-panel");
    const box = document.getElementById("pending-logins-list");
    if (!panel || !box) return;
    if (!Array.isArray(list) || list.length === 0) {
      panel.hidden = true;
      box.textContent = "";
      return;
    }
    panel.hidden = false;
    box.textContent = "";
    for (const item of list) {
      const el = document.createElement("div");
      el.className = "pending-item";
      el.innerHTML =
        '<div class="pending-meta">' +
          "<span>ПК: <strong>" + escapeHtml(item.device_name || "Windows PC") + "</strong></span>" +
          '<span class="pending-code">КОД ' + escapeHtml(item.code || "----") + "</span>" +
        "</div>" +
        '<div class="action-row">' +
          '<button type="button" class="btn btn-primary btn-sm" data-auth-act="approve" data-req="' + escapeHtml(item.request_id) + '">ПОДТВЕРДИТЬ</button>' +
          '<button type="button" class="btn btn-outline btn-sm" data-auth-act="reject" data-req="' + escapeHtml(item.request_id) + '">ОТКЛОНИТЬ</button>' +
        "</div>";
      el.querySelectorAll("[data-auth-act]").forEach((btn) => {
        btn.addEventListener("click", () => handleAuthDecision(btn.dataset.req, btn.dataset.authAct, btn));
      });
      box.appendChild(el);
    }
  }

  async function handleAuthDecision(requestId, action, btn) {
    if (PREVIEW_MODE) {
      showToast(action === "approve" ? "Превью: вход подтверждён" : "Превью: вход отклонён");
      return;
    }
    btn.disabled = true;
    try {
      const res = await apiFetch("/v1/webapp/auth_decision", {
        method: "POST",
        body: JSON.stringify({ request_id: requestId, action: action }),
      });
      haptic(action === "approve" ? "success" : "impact");
      showToast(res.message || "Готово");
      await loadBootstrap();
    } catch (err) {
      haptic("error");
      showToast(err.message);
    } finally {
      btn.disabled = false;
    }
  }

  async function pingByokHost(silent) {
    const badge = document.getElementById("host-ping-badge");
    const btn = document.getElementById("ping-host-btn");
    if (!badge) return;
    if (PREVIEW_MODE) {
      badge.textContent = "ONLINE · 42 MS";
      if (!silent) showToast("РФ-хост доступен · 42 мс (без VPN)");
      return;
    }
    if (btn) btn.disabled = true;
    badge.textContent = "PING...";
    try {
      const t0 = performance.now();
      const resp = await fetch("/v1/byok/ping");
      const res = await resp.json();
      const ms = res.rtt_ms || Math.round(performance.now() - t0);
      badge.textContent = res.google_reachable ? "ONLINE · " + ms + " MS" : "SERVER OK";
      if (!silent) showToast("РФ-хост работает без VPN · " + ms + " мс");
    } catch (e) {
      badge.textContent = "OFFLINE";
      if (!silent) showToast("Не удалось проверить хост");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function renderAll() {
    const d = state.data;
    if (!d) return;

    document.getElementById("no-tg-notice").hidden = true;
    const subGateEl = document.getElementById("sub-gate-notice");
    const tabBarEl = document.querySelector(".tab-bar");
    if (d.sub_required && !PREVIEW_MODE) {
      if (subGateEl) {
        subGateEl.hidden = false;
        const gateTitle = document.getElementById("sub-gate-title");
        if (gateTitle) {
          const chTitle = String(d.sub_channel_title || "").trim();
          gateTitle.textContent = chTitle ? ("ПОДПИШИТЕСЬ НА «" + chTitle.toUpperCase() + "»") : "ПОДПИШИТЕСЬ НА КАНАЛ";
        }
        const joinBtn = document.getElementById("sub-gate-join-btn");
        if (joinBtn && d.sub_channel_url && /^https:\/\/t\.me\//i.test(String(d.sub_channel_url))) {
          joinBtn.href = d.sub_channel_url;
        }
      }
      if (tabBarEl) tabBarEl.hidden = true;
      document.getElementById("app-main").hidden = true;
      document.getElementById("live-chip").textContent = "SUB REQ";
      return;
    }
    if (subGateEl) subGateEl.hidden = true;
    if (tabBarEl) tabBarEl.hidden = false;
    document.getElementById("app-main").hidden = false;
    document.getElementById("live-chip").textContent = "ONLINE";

    const macDlBlock = document.getElementById("mac-download-block");
    const macGuideBlock = document.getElementById("mac-guide-block");
    const macWipStrip = document.getElementById("mac-wip-strip");
    const showMac = Boolean(d.macos_download_enabled);
    if (macDlBlock) macDlBlock.hidden = !showMac;
    if (macGuideBlock) macGuideBlock.hidden = !showMac;
    if (macWipStrip) macWipStrip.hidden = showMac;

    const supLinkEl = document.getElementById("support-direct-link");
    if (supLinkEl && d.legal && d.legal.support_username) {
      const su = String(d.legal.support_username).replace(/^@+/, "");
      supLinkEl.href = d.legal.support_url || ("https://t.me/" + su);
      supLinkEl.textContent = "@" + su.toUpperCase();
    }

    const u = d.user || {};
    const handle = u.username ? "@" + u.username : "ID " + (u.id || "—");
    const tgHandleEl = document.getElementById("tg-handle-text");
    if (tgHandleEl) tgHandleEl.textContent = handle;

    const lic = d.license;
    const activeBlock = document.getElementById("lic-active-block");
    const emptyBlock = document.getElementById("lic-empty-block");
    const badge = document.getElementById("lic-plan-badge");
    const shopTrialBanner = document.getElementById("shop-trial-banner");
    if (shopTrialBanner) shopTrialBanner.hidden = !!(lic || d.has_used_trial);

    const expiredStrip = document.getElementById("lic-expired-strip");
    const expiredText = document.getElementById("lic-expired-text");
    const tgHintEl = document.getElementById("tg-id-hint");

    if (lic) {
      const isBanned = !!(lic.status && lic.status !== "active");
      const isExpired = !!lic.expired;
      activeBlock.hidden = false;
      emptyBlock.hidden = true;
      if (isBanned) {
        badge.textContent = "ЗАБЛОКИРОВАН";
      } else if (isExpired) {
        badge.textContent = "ИСТЁК";
      } else {
        badge.textContent = (lic.plan_title || lic.plan || "ACTIVE").toUpperCase();
      }
      if (expiredStrip) expiredStrip.hidden = !(isExpired || isBanned);
      if (expiredText) {
        expiredText.textContent = isBanned
          ? "КЛЮЧ ЗАБЛОКИРОВАН — ОБРАТИТЕСЬ В ПОДДЕРЖКУ"
          : "ПОДПИСКА ИСТЕКЛА — ПРОДЛИТЕ ТАРИФ ИЛИ ВВЕДИТЕ ПРОМОКОД В ШОПЕ";
      }
      if (tgHintEl) {
        if (isBanned) {
          tgHintEl.textContent = "Ключ заблокирован — вход в приложение недоступен.";
        } else if (isExpired) {
          tgHintEl.textContent = "Подписка истекла — вход откроется сразу после покупки тарифа или ввода промокода в «01 ШОП».";
        } else {
          tgHintEl.innerHTML = "Введите этот <strong>@username</strong> в приложении NO ITMO и нажмите «Подтвердить» в боте или прямо здесь.";
        }
      }
      document.getElementById("lic-key-text").textContent = lic.license_key;
      document.getElementById("m-base").textContent = String(lic.credits_left);
      document.getElementById("m-pro").textContent = String(lic.pro_credits_left);
      const mUltra = document.getElementById("m-ultra");
      if (mUltra) mUltra.textContent = String(lic.ultra_credits_left || 0);
      document.getElementById("m-exp").textContent = lic.is_lifetime
        ? "НАВСЕГДА"
        : (isExpired ? "ИСТЁК " + fmtDate(lic.expires_at) : fmtDate(lic.expires_at));
      document.getElementById("m-devs").textContent = "ПК: " + (lic.devices_used || 0) + "/" + (lic.max_devices || 2);
      document.getElementById("byok-active-strip").hidden = !(lic.allow_byok && !isExpired && !isBanned);

      const devBox = document.getElementById("devices-list");
      const devs = d.devices || [];
      if (devBox) {
        if (devs.length > 0) {
          devBox.hidden = false;
          devBox.textContent = "";
          for (const dv of devs) {
            const row = document.createElement("div");
            row.className = "device-row";
            const dName = String(dv.device_name || "").trim();
            const devLabel = (!dName || dName.toUpperCase() === "ПК") ? "Устройство" : ("ПК: " + dName);
            row.innerHTML =
              "<span>" + escapeHtml(devLabel) + "</span>" +
              "<span>#" + escapeHtml(dv.hwid_short || "") + "</span>";
            devBox.appendChild(row);
          }
        } else {
          devBox.hidden = true;
        }
      }
    } else {
      activeBlock.hidden = true;
      emptyBlock.hidden = false;
      badge.textContent = "НЕТ ТАРИФА";
      if (expiredStrip) expiredStrip.hidden = true;
      if (tgHintEl) {
        tgHintEl.innerHTML = "Введите этот <strong>@username</strong> в приложении NO ITMO и нажмите «Подтвердить» в боте или прямо здесь.";
      }
      const trialBtn = document.getElementById("activate-trial-btn");
      if (trialBtn) trialBtn.hidden = !!d.has_used_trial;
    }

    renderPendingLogins(d.pending_logins || []);

    if (d.api_url) {
      document.getElementById("server-url-row").hidden = false;
      document.getElementById("server-url-val").textContent = d.api_url;
    }

    const hosts = d.byok_hosts || {};
    const hostGem = document.getElementById("host-gemini-url");
    const hostOr = document.getElementById("host-or-url");
    if (hostGem) hostGem.textContent = hosts.gemini || ((d.api_url || "") + "/byok/gemini");
    if (hostOr) hostOr.textContent = hosts.openrouter || ((d.api_url || "") + "/byok/openrouter/v1");

    const hasByok = !!(lic && lic.allow_byok && lic.status === "active" && !lic.expired);
    const byokEnabled = !!(d.byok_plan_enabled && d.plans && d.plans.byok);
    const byokCatBtn = document.querySelector('.cat-btn[data-cat="byok"]');
    if (byokCatBtn) {
      byokCatBtn.hidden = !byokEnabled;
      if (!byokEnabled && state.activeCat === "byok") {
        state.activeCat = "sub";
        document.querySelectorAll(".cat-btn").forEach((b) => {
          const act = b.dataset.cat === "sub";
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-selected", act ? "true" : "false");
        });
      }
    }
    const byokSection = document.getElementById("byok-host-section");
    if (byokSection) byokSection.hidden = !(hasByok || byokEnabled);
    const hostUnlocked = document.getElementById("byok-host-unlocked");
    if (hostUnlocked) hostUnlocked.hidden = !hasByok;
    document.getElementById("byok-guide-unlocked").hidden = !hasByok;
    document.getElementById("byok-guide-locked").hidden = hasByok || !byokEnabled;
    const byokPlan = d.plans && d.plans.byok;
    if (byokPlan) {
      const bp = Number(byokPlan.price_rub || 2500);
      const lockedTitle = document.getElementById("locked-byok-title");
      const unlockBtn = document.getElementById("unlock-byok-btn");
      if (lockedTitle) {
        const lbl = "СВОЙ API + РФ-ХОСТ · " + bp + " ₽";
        lockedTitle.textContent = lbl;
        lockedTitle.setAttribute("data-scramble", lbl);
      }
      if (unlockBtn) {
        unlockBtn.textContent = "ОТКРЫТЬ «СВОЙ API» + РФ-ХОСТ · " + bp + " ₽ →";
      }
    }

    const ref = d.referral || null;
    if (ref) {
      const elInv = document.getElementById("ref-invited");
      const elPaid = document.getElementById("ref-paid");
      const elBon = document.getElementById("ref-bonus-rub");
      const elBadge = document.getElementById("ref-bonus-badge");
      const elLink = document.getElementById("ref-link-text");
      const elWel = document.getElementById("ref-welcome-strip");
      if (elInv) elInv.textContent = String(ref.invited_count || 0);
      if (elPaid) elPaid.textContent = String(ref.paid_referrals_count || 0);
      const earnedCr = Number(ref.total_earned_credits || 0);
      if (elBon) elBon.textContent = "+" + earnedCr;
      if (elBadge) elBadge.textContent = (earnedCr > 0 ? "+" + earnedCr + " ЗАПР." : ref.has_welcome_discount ? "-10% ОТ ДРУГА" : "+1 FAST · +10%");
      if (elLink && ref.link) elLink.textContent = ref.link;
      if (elWel) elWel.hidden = !ref.has_welcome_discount;
    }

    if (!state.firstBootDone && !PREVIEW_MODE) {
      state.firstBootDone = true;
      if ((d.pending_logins && d.pending_logins.length > 0) || lic) {
        switchTab("cabinet");
      } else {
        switchTab("shop");
      }
    }

    renderSeasonalSale();
    renderPlans();
    renderTicketsList();
    scrambleVisibleView(document.getElementById("view-" + state.activeTab));
  }

  let saleCountdownTimer = null;
  function formatSaleCountdown(endsAtSec) {
    const left = Math.max(0, Math.floor(Number(endsAtSec || 0) - Date.now() / 1000));
    if (left <= 0) return "ДО 7 ЯНВАРЯ";
    const d = Math.floor(left / 86400);
    const h = Math.floor((left % 86400) / 3600);
    const m = Math.floor((left % 3600) / 60);
    const s = left % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return (d > 0 ? d + "Д " : "") + pad(h) + ":" + pad(m) + ":" + pad(s);
  }

  function renderSeasonalSale() {
    const banner = document.getElementById("ny-sale-banner");
    if (!banner) return;
    if (saleCountdownTimer) {
      clearInterval(saleCountdownTimer);
      saleCountdownTimer = null;
    }
    const sale = state.data && state.data.seasonal_sale && state.data.seasonal_sale.active ? state.data.seasonal_sale : null;
    if (!sale) {
      banner.hidden = true;
      return;
    }
    banner.hidden = false;
    const titleEl = document.getElementById("ny-sale-title");
    const subEl = document.getElementById("ny-sale-sub");
    const stampEl = document.getElementById("ny-sale-stamp");
    const timerEl = document.getElementById("ny-sale-timer");
    const pct = Number(sale.pct || 50);
    const until = String(sale.until_label || "до 7 января");
    if (titleEl) {
      const t = String(sale.title || "НОВОГОДНИЕ СКИДКИ");
      titleEl.textContent = t;
      titleEl.setAttribute("data-scramble", t);
    }
    if (subEl) subEl.textContent = "Половина цены на все подписки и пакеты " + until;
    if (stampEl) stampEl.textContent = "-" + pct + "%";
    if (timerEl && sale.ends_at) {
      const updateTimer = () => {
        timerEl.textContent = formatSaleCountdown(sale.ends_at);
      };
      updateTimer();
      if (!PREVIEW_MODE) {
        saleCountdownTimer = setInterval(updateTimer, 1000);
      }
    }
  }

  const CAT_CAPTIONS = {
    sub: "Подписка на 30 дней · без VPN в РФ · до 2 ПК · продление суммирует остаток",
    pack: "Пакеты по штукам на 180 дней · добавляются прямо на ваш текущий ключ",
    byok: "Свой API навсегда · наш РФ-хост для Google Gemini / OpenRouter без VPN + гайд 0 ₽",
  };

  function planPerks(p) {
    const ultraC = Number(p.ultra_credits || 0);
    if (p.code === "byok") {
      return [
        "Навсегда открывает «Свой API» + наш РФ-хост без VPN (до 2 ПК)",
        "Свой бесплатный Google Gemini API работает в РФ без VPN (0 ₽ / запрос)",
        "Режимы Fast (Helium MEDIUM), Pro (Helium HIGH) и Ultra (Carbon)",
        "Бонус: +" + p.credits + " Fast и +" + p.pro_credits + " Pro запросов через наш сервер",
      ];
    }
    if (p.code === "pack_ultra") {
      return [
        "+" + ultraC + " Ultra-разборов на старшем флагмане Gemini 4 Carbon",
        "Открывает кнопку Ultra в приложении для самых сложных задач",
        "Срок 180 дней · добавляется на действующий ключ",
      ];
    }
    const total = Number(p.credits) + Number(p.pro_credits) + ultraC;
    const ultraStr = ultraC > 0 ? " + " + ultraC + " Ultra (Carbon)" : "";
    const list = [
      total + " решений: " + p.credits + " Fast (Helium) + " + p.pro_credits + " Pro (Helium HIGH)" + ultraStr,
      "Работает в РФ напрямую, без VPN и своих API-ключей",
      "Срок: " + p.days + " дн. · привязка до " + p.max_devices + " ПК",
    ];
    if (p.is_pack) list.push("Добавляется прямо к вашему текущему ключу");
    return list;
  }

  const PLAN_ART = {
    starter: "art_jester",
    standard: "art_chimp_phones",
    pro: "art_chimp_ak",
    pack50: "art_pack50",
    pack100: "art_chimp_think",
    pack250: "art_chimp_phones",
    pack_ultra: "art_chimp_ak",
    byok: "art_fangs",
  };

  function renderPlans() {
    const d = state.data;
    if (!d || !d.plans) return;
    const container = document.getElementById("plans-list");
    document.getElementById("cat-caption").textContent = CAT_CAPTIONS[state.activeCat] || "";
    container.textContent = "";

    const order =
      state.activeCat === "sub"
        ? ["starter", "standard", "pro"]
        : state.activeCat === "pack"
        ? ["pack50", "pack100", "pack250", "pack_ultra"]
        : ["byok"];

    for (const code of order) {
      const p = d.plans[code];
      if (!p) continue;
      const featured = code === "pro" || code === "byok" || code === "standard";
      const ultraC = Number(p.ultra_credits || 0);
      const total = Number(p.credits) + Number(p.pro_credits) + ultraC;
      let desc = "";
      if (code === "byok") {
        desc = "Бессрочный режим «Свой API» + наш РФ-хост без VPN + гайд бесплатного Google Gemini (0 ₽) + 18 решений.";
      } else if (code === "pack_ultra") {
        desc = "+" + ultraC + " Ultra-разборов на флагмане Gemini 4 Carbon. Идеально для матана, кода и ГОСТов.";
      } else {
        const uStr = ultraC > 0 ? " + " + ultraC + " Ultra (Carbon)" : "";
        desc = total + " решений (" + p.credits + " Fast Helium + " + p.pro_credits + " Pro Helium HIGH" + uStr + ").";
      }

      const hasDisc = Number(p.discount_pct || 0) > 0 && Number(p.orig_price_rub || 0) > Number(p.price_rub || 0);
      const savedRub = hasDisc ? Math.max(0, Number(p.orig_price_rub) - Number(p.price_rub)) : 0;
      const kickerTxt =
        code === "standard"
          ? (hasDisc ? "ХИТ · ВЫГОДНЫЙ ВЫБОР" : "ХИТ")
          : code === "pro"
          ? (hasDisc ? "ФЛАГМАН · ULTRA" : "PRO ULTRA")
          : "";
      const kickerHtml = kickerTxt ? '<span class="plan-kicker">' + kickerTxt + "</span>" : "";
      const rubHtml = hasDisc
        ? '<div class="plan-price-old-row"><s class="plan-rub-old">' + p.orig_price_rub + ' ₽</s><span class="plan-disc-tag">-' + p.discount_pct + '%</span></div>' +
          '<span class="plan-rub plan-rub-sale">' + p.price_rub + " ₽</span>"
        : '<span class="plan-rub">' + p.price_rub + " ₽</span>";
      const altHtml = '<span class="plan-alt">$' + p.price_usdt + " · " + p.price_stars + "★</span>";
      const saveFootHtml = savedRub > 0 ? '<span class="plan-save-pill">ЭКОНОМИЯ ' + savedRub + " ₽</span>" : "";
      const artStem = PLAN_ART[code] || "art_jester";
      const card = document.createElement("button");
      card.type = "button";
      card.className = "plan-card" + (featured ? " is-featured" : "");
      card.dataset.plan = code;
      card.innerHTML =
        '<img class="card-art art-dark" src="/app/assets/' + artStem + '_dark.png" alt="" aria-hidden="true">' +
        '<img class="card-art art-light" src="/app/assets/' + artStem + '_light.png" alt="" aria-hidden="true">' +
        '<div class="plan-top">' +
          '<div class="plan-title-col">' +
            kickerHtml +
            '<div class="plan-name">' + escapeHtml(p.title) + "</div>" +
          "</div>" +
          '<div class="plan-price-col">' +
            rubHtml +
            altHtml +
          "</div>" +
        "</div>" +
        '<div class="plan-desc">' + escapeHtml(desc) + "</div>" +
        '<div class="plan-foot">' +
          '<span class="plan-foot-meta"><span>' + (p.is_lifetime ? "НАВСЕГДА · 2 ПК" : p.days + " ДН · " + p.max_devices + " ПК") + "</span>" + saveFootHtml + "</span>" +
          '<span class="plan-cta">ВЫБРАТЬ →</span>' +
        "</div>";
      card.addEventListener("click", () => openCheckout(code));
      container.appendChild(card);
    }
    renderPromoState();
  }

  function renderPromoState() {
    const d = state.data;
    const badge = document.getElementById("promo-active-badge");
    const note = document.getElementById("promo-active-note");
    if (!badge || !note) return;
    const disc = d && d.active_discount ? d.active_discount : null;
    const ref = d && d.referral ? d.referral : null;
    const parts = [];
    let badgeTxt = "";
    if (disc && Number(disc.discount_pct || 0) > 0) {
      badgeTxt = "-" + disc.discount_pct + "%";
      const scopePlan = disc.plan_code && d.plans && d.plans[disc.plan_code] ? " · " + d.plans[disc.plan_code].title : " · ВСЕ ТАРИФЫ";
      parts.push("ПРОМО " + disc.code + " (-" + disc.discount_pct + "%" + scopePlan + ")");
    }
    if (ref && ref.has_welcome_discount && Number(ref.welcome_pct || 0) > 0) {
      if (!badgeTxt) badgeTxt = "-" + ref.welcome_pct + "%";
      parts.push("СКИДКА ОТ ДРУГА -" + ref.welcome_pct + "%");
    }
    if (ref && Number(ref.bonus_rub || 0) > 0) {
      badgeTxt = badgeTxt ? badgeTxt + " · -" + ref.bonus_rub + "₽" : "-" + ref.bonus_rub + " ₽";
      parts.push("РЕФ. БАЛАНС -" + ref.bonus_rub + " ₽");
    }
    if (parts.length > 0) {
      badge.textContent = badgeTxt;
      badge.hidden = false;
      note.textContent = "✓ " + parts.join(" + ");
      note.hidden = false;
    } else {
      badge.hidden = true;
      note.hidden = true;
    }
  }

  async function redeemPromoCode() {
    const inp = document.getElementById("promo-code-input");
    const btn = document.getElementById("promo-apply-btn");
    if (!inp || !btn) return;
    const raw = (inp.value || "").trim().toUpperCase();
    if (raw.length < 2) {
      showToast("Введите промокод");
      inp.focus();
      return;
    }
    if (PREVIEW_MODE) {
      if (state.data && state.data.plans) {
        state.data.active_discount = { code: raw, discount_pct: 30, plan_code: "" };
        for (const k of Object.keys(state.data.plans)) {
          const p = state.data.plans[k];
          const baseRub = p.orig_price_rub || p.price_rub;
          const baseUsdt = p.orig_price_usdt || p.price_usdt;
          const baseStars = p.orig_price_stars || p.price_stars;
          p.orig_price_rub = baseRub;
          p.orig_price_usdt = baseUsdt;
          p.orig_price_stars = baseStars;
          p.price_rub = Math.max(1, Math.round(baseRub * 0.7));
          p.price_usdt = Math.max(0.1, Math.round(baseUsdt * 70) / 100);
          p.price_stars = Math.max(1, Math.round(baseStars * 0.7));
          p.discount_pct = 30;
          p.discount_code = raw;
        }
        renderPlans();
        inp.value = "";
        showToast("Превью: скидка -30% по " + raw + " применена");
      }
      return;
    }
    btn.disabled = true;
    btn.textContent = "…";
    try {
      const res = await apiFetch("/v1/webapp/promo", {
        method: "POST",
        body: JSON.stringify({ code: raw }),
      });
      haptic("success");
      inp.value = "";
      showToast(res.message || "Промокод применён!");
      await loadBootstrap();
      if (res.kind === "free_plan") {
        switchTab("cabinet");
      }
    } catch (err) {
      haptic("error");
      showToast(err.message || "Неверный промокод");
    } finally {
      btn.disabled = false;
      btn.textContent = "ПРИМЕНИТЬ";
    }
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // ---------------- Navigation

  function switchTab(tab) {
    const mapped = tab === "access" || tab === "host" || tab === "guide" ? "cabinet" : tab;
    state.activeTab = mapped;
    haptic("selection");
    document.querySelectorAll(".tab-btn").forEach((b) => {
      const on = b.dataset.tab === mapped;
      b.classList.toggle("is-active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll(".view").forEach((v) => {
      const on = v.id === "view-" + mapped;
      v.hidden = !on;
      v.classList.toggle("is-active", on);
      if (on) scrambleVisibleView(v);
    });
    if (mapped === "cabinet" && state.data && state.data.license && state.data.license.allow_byok) {
      pingByokHost(true);
    }
    if (mapped === "support") {
      renderTicketsList();
    }
  }

  function switchCat(cat) {
    state.activeCat = cat;
    haptic("selection");
    document.querySelectorAll(".cat-btn").forEach((b) => {
      const on = b.dataset.cat === cat;
      b.classList.toggle("is-active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    renderPlans();
    scrambleVisibleView(document.getElementById("view-shop"));
  }

  // ---------------- Native <dialog> Checkout Sheet & HWID Confirm

  const checkoutDialog = document.getElementById("checkout-dialog");
  const confirmDialog = document.getElementById("confirm-dialog");
  const supportDialog = document.getElementById("support-dialog");

  function renderTicketsList() {
    const box = document.getElementById("tickets-history-box");
    const listEl = document.getElementById("tickets-history-list");
    const cntEl = document.getElementById("tickets-count-badge");
    if (!box || !listEl) return;
    const items = (state.data && state.data.tickets) || [];
    if (cntEl) cntEl.textContent = String(items.length);
    if (!items.length) {
      box.hidden = true;
      listEl.textContent = "";
      return;
    }
    box.hidden = false;
    listEl.textContent = "";
    const stLabel = { open: "ОТКРЫТ", answered: "ОТВЕЧЕН", closed: "ЗАКРЫТ" };
    for (const t of items) {
      const card = document.createElement("div");
      card.className = "ticket-item";
      const head =
        '<div class="ticket-item-head"><strong>#' +
        escapeHtml(t.code) +
        "</strong><span>" +
        escapeHtml(stLabel[t.status] || t.status) +
        "</span></div>";
      const msg = "<div>" + escapeHtml(t.message || "") + "</div>";
      const rep = t.reply
        ? '<div class="ticket-reply"><strong>Поддержка:</strong> ' + escapeHtml(t.reply) + "</div>"
        : "";
      card.innerHTML = head + msg + rep;
      listEl.appendChild(card);
    }
  }

  function openSupportDialog() {
    if (!supportDialog) return;
    renderTicketsList();
    haptic("impact");
    supportDialog.showModal();
  }

  async function submitSupportTicket() {
    const inp = document.getElementById("ticket-input");
    const btn = document.getElementById("submit-ticket-btn");
    const text = (inp ? inp.value : "").trim();
    if (text.length < 3) {
      showToast("Опишите вопрос (минимум 3 символа)");
      return;
    }
    if (PREVIEW_MODE) {
      state.data.tickets = [{ code: "T-DEMO", status: "open", message: text, reply: "" }].concat(state.data.tickets || []);
      if (inp) inp.value = "";
      renderTicketsList();
      showToast("Превью: тикет #T-DEMO создан");
      return;
    }
    if (btn) btn.disabled = true;
    try {
      const res = await apiFetch("/v1/webapp/ticket", {
        method: "POST",
        body: JSON.stringify({ message: text }),
      });
      if (inp) inp.value = "";
      if (res.tickets && state.data) state.data.tickets = res.tickets;
      renderTicketsList();
      haptic("success");
      showToast("Тикет #" + (res.ticket ? res.ticket.code : "") + " отправлен!");
    } catch (err) {
      haptic("error");
      showToast(err.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function openCheckout(code) {
    const p = state.data && state.data.plans && state.data.plans[code];
    if (!p) return;
    state.selectedPlanCode = code;
    state.pendingInvoiceId = null;
    state.pendingPayUrl = null;

    const artStem = PLAN_ART[code] || "art_chimp_ak";
    const sDark = document.getElementById("sheet-art-dark");
    const sLight = document.getElementById("sheet-art-light");
    if (sDark) sDark.src = "/app/assets/" + artStem + "_dark.png";
    if (sLight) sLight.src = "/app/assets/" + artStem + "_light.png";

    const isSale = !!(p.seasonal_sale_applied && Number(p.discount_pct || 0) > 0);
    document.getElementById("sheet-eyebrow").textContent = isSale
      ? "НОВОГОДНЯЯ СКИДКА -" + p.discount_pct + "% · " + String(p.seasonal_sale_until || "ДО 7 ЯНВАРЯ").toUpperCase()
      : p.category === "byok"
      ? "БЕССРОЧНЫЙ ДОСТУП"
      : p.is_pack
      ? "ПОШТУЧНЫЙ ПАКЕТ"
      : "ПОДПИСКА 30 ДНЕЙ";
    document.getElementById("sheet-title").textContent = p.title;
    const hasDisc = Number(p.discount_pct || 0) > 0 && Number(p.orig_price_rub || 0) > Number(p.price_rub || 0);
    const savedRub = hasDisc ? Math.max(0, Number(p.orig_price_rub) - Number(p.price_rub)) : 0;
    const oldEl = document.getElementById("sheet-rub-old");
    const badgeEl = document.getElementById("sheet-disc-badge");
    if (oldEl) {
      oldEl.textContent = p.orig_price_rub + " ₽";
      oldEl.hidden = !hasDisc;
    }
    if (badgeEl) {
      badgeEl.textContent = "-" + p.discount_pct + "%";
      badgeEl.hidden = !hasDisc;
    }
    document.getElementById("sheet-rub").textContent = p.price_rub + " ₽";
    document.getElementById("sheet-alt").textContent =
      (savedRub > 0 ? "Экономия " + savedRub + " ₽ · " : "") + "$" + p.price_usdt + " USDT/TON · " + p.price_stars + "★ Stars";

    const perksEl = document.getElementById("sheet-perks");
    perksEl.textContent = "";
    for (const line of planPerks(p)) {
      const li = document.createElement("li");
      li.textContent = line;
      perksEl.appendChild(li);
    }

    document.getElementById("sheet-pay-methods").hidden = false;
    document.getElementById("sheet-sbp-stub").hidden = true;
    document.getElementById("sheet-invoice-box").hidden = true;

    const refBonusBtn = document.getElementById("pay-ref-bonus-btn");
    const sbpBtn = document.getElementById("pay-sbp-btn");
    const cryptoBtn = document.getElementById("pay-crypto-btn");
    const starsBtn = document.getElementById("pay-stars-btn");
    const freeRef = !!p.free_by_ref_bonus;
    if (refBonusBtn) {
      refBonusBtn.hidden = !freeRef;
      if (freeRef) {
        refBonusBtn.textContent = "ЗАБРАТЬ ЗА 0 ₽ (СПИСАТЬ -" + (p.ref_bonus_applied_rub || p.orig_price_rub) + " ₽)";
      }
    }
    if (sbpBtn) {
      sbpBtn.hidden = freeRef;
      sbpBtn.textContent = "ОПЛАТИТЬ " + p.price_rub + " ₽ (СБП)";
    }
    cryptoBtn.hidden = freeRef || state.data.cryptobot_enabled === false;
    cryptoBtn.className = "btn btn-outline btn-block";
    starsBtn.hidden = freeRef || state.data.stars_enabled === false || !p.price_stars;
    cryptoBtn.textContent = "ОПЛАТИТЬ $" + p.price_usdt + " (USDT / TON)";
    starsBtn.textContent = "ОПЛАТИТЬ " + p.price_stars + " TELEGRAM STARS ★";

    haptic("impact");
    checkoutDialog.showModal();
    scrambleElement(document.getElementById("sheet-title"), { duration: 480 });
    scrambleElement(document.getElementById("sheet-rub"), { duration: 420, delay: 60 });
  }

  function showSbpStubMessage(planObj, msg) {
    document.getElementById("sheet-pay-methods").hidden = true;
    document.getElementById("sheet-invoice-box").hidden = true;
    const stubBox = document.getElementById("sheet-sbp-stub");
    const stubText = document.getElementById("sbp-stub-text");
    const title = planObj ? planObj.title + " · " + planObj.price_rub + " ₽" : "Оплата СБП";
    stubText.textContent =
      title +
      " — " +
      (msg || "Оплата через СБП временно недоступна: платёжная система проходит подключение.");
    stubBox.hidden = false;
  }

  async function startPayment(provider) {
    const code = state.selectedPlanCode;
    if (!code) return;
    const planObj = state.data && state.data.plans ? state.data.plans[code] : null;
    if (PREVIEW_MODE) {
      if (provider === "sbp") {
        showSbpStubMessage(
          planObj,
          "Оплата через СБП временно недоступна — платёжная система проходит подключение. Реальная транзакция не выполняется."
        );
        return;
      }
      showToast("Превью-режим: оплата " + code + " (" + provider + ")");
      return;
    }
    const btn =
      provider === "ref_bonus"
        ? document.getElementById("pay-ref-bonus-btn")
        : provider === "sbp"
        ? document.getElementById("pay-sbp-btn")
        : provider === "stars"
        ? document.getElementById("pay-stars-btn")
        : document.getElementById("pay-crypto-btn");
    if (btn) btn.disabled = true;
    try {
      const res = await apiFetch("/v1/webapp/buy", {
        method: "POST",
        body: JSON.stringify({ plan: code, provider: provider }),
      });
      if (res.provider === "ref_bonus" && res.paid) {
        haptic("success");
        showToast(res.message || "Тариф оплачен реферальной скидкой!");
        checkoutDialog.close();
        await loadBootstrap();
        switchTab("cabinet");
      } else if (provider === "sbp" && res.stub) {
        haptic("impact");
        showSbpStubMessage(planObj, res.message);
      } else if ((provider === "sbp" || provider === "platega") && res.pay_url) {
        state.pendingInvoiceId = res.invoice_id;
        state.pendingPayUrl = res.pay_url;
        document.getElementById("sheet-pay-methods").hidden = true;
        document.getElementById("sheet-sbp-stub").hidden = true;
        document.getElementById("sheet-invoice-box").hidden = false;
        const openBtn = document.getElementById("open-invoice-btn");
        document.getElementById("invoice-status-text").textContent =
          "Счёт СБП #" + res.invoice_id + " на " + (res.price_rub || "") + " ₽ создан. После оплаты нажмите «Проверить оплату».";
        if (openBtn) openBtn.textContent = "ПЕРЕЙТИ К ОПЛАТЕ ПО СБП →";
        openPayLink(res.pay_url);
      } else if (provider === "stars" && res.invoice_link) {
        if (tg && typeof tg.openInvoice === "function") {
          tg.openInvoice(res.invoice_link, async (status) => {
            if (status === "paid") {
              haptic("success");
              showToast("Оплата Stars получена!");
              checkoutDialog.close();
              await loadBootstrap();
              switchTab(state.selectedPlanCode === "byok" ? "host" : "cabinet");
            }
          });
        } else {
          window.open(res.invoice_link, "_blank");
        }
      } else if (provider === "cryptobot" && res.pay_url) {
        state.pendingInvoiceId = res.invoice_id;
        state.pendingPayUrl = res.pay_url;
        document.getElementById("sheet-pay-methods").hidden = true;
        document.getElementById("sheet-sbp-stub").hidden = true;
        document.getElementById("sheet-invoice-box").hidden = false;
        const openBtn = document.getElementById("open-invoice-btn");
        document.getElementById("invoice-status-text").textContent =
          "Счёт #" + res.invoice_id + " создан. Оплатите в @CryptoBot и нажмите «Проверить оплату».";
        if (openBtn) openBtn.textContent = "ПЕРЕЙТИ К ОПЛАТЕ В @CRYPTOBOT →";
        openPayLink(res.pay_url);
      }
    } catch (err) {
      haptic("error");
      showToast(err.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function openPayLink(url) {
    if (!url || !/^https:\/\//i.test(String(url))) return;
    if (tg && typeof tg.openTelegramLink === "function" && /^https:\/\/t\.me\//i.test(url)) {
      tg.openTelegramLink(url);
    } else if (tg && typeof tg.openLink === "function") {
      tg.openLink(url);
    } else {
      window.open(url, "_blank", "noopener,noreferrer");
    }
  }

  async function verifyCryptoInvoice() {
    if (!state.pendingInvoiceId) return;
    const btn = document.getElementById("verify-invoice-btn");
    btn.disabled = true;
    try {
      const res = await apiFetch("/v1/webapp/check_invoice", {
        method: "POST",
        body: JSON.stringify({ invoice_id: state.pendingInvoiceId }),
      });
      if (res.paid) {
        haptic("success");
        showToast("Оплата подтверждена · ключ обновлён!");
        checkoutDialog.close();
        await loadBootstrap();
        switchTab(state.selectedPlanCode === "byok" ? "host" : "cabinet");
      } else {
        showToast("Оплата ещё не поступила — подождите 5–10 сек.");
      }
    } catch (err) {
      haptic("error");
      showToast(err.message);
    } finally {
      btn.disabled = false;
    }
  }

  async function activateTrial() {
    if (PREVIEW_MODE) {
      showToast("Превью: триал активирован");
      return;
    }
    const btns = [
      document.getElementById("activate-trial-btn"),
      document.getElementById("shop-trial-btn"),
    ].filter(Boolean);
    btns.forEach((b) => { b.disabled = true; });
    try {
      await apiFetch("/v1/webapp/trial", { method: "POST", body: "{}" });
      haptic("success");
      showToast("Тестовый доступ активирован (12 решений)!");
      await loadBootstrap();
    } catch (err) {
      haptic("error");
      showToast(err.message);
    } finally {
      btns.forEach((b) => { b.disabled = false; });
    }
  }

  async function confirmResetHwid() {
    if (PREVIEW_MODE) {
      showToast("Превью: привязка ПК сброшена");
      return;
    }
    try {
      const res = await apiFetch("/v1/webapp/reset_hwid", { method: "POST", body: "{}" });
      haptic("success");
      showToast(res.message || "Привязка ПК сброшена");
      await loadBootstrap();
    } catch (err) {
      haptic("error");
      showToast(err.message);
    }
  }

  async function loadBootstrap(forceCheckSub) {
    if (PREVIEW_MODE) {
      state.data = buildPreviewData();
      renderAll();
      return;
    }
    if (!state.initData) {
      document.getElementById("no-tg-notice").hidden = false;
      const subGateEl = document.getElementById("sub-gate-notice");
      if (subGateEl) subGateEl.hidden = true;
      const tabBarEl = document.querySelector(".tab-bar");
      if (tabBarEl) tabBarEl.hidden = true;
      document.getElementById("app-main").hidden = true;
      document.getElementById("live-chip").textContent = "LOCKED";
      return;
    }
    try {
      const qs = forceCheckSub ? "?check_sub=1" : "";
      state.data = await apiFetch("/v1/webapp/bootstrap" + qs, { method: "GET" });
      renderAll();
    } catch (err) {
      document.getElementById("live-chip").textContent = "ERR";
      showToast(err.message);
    }
  }

  // ---------------- Safari/iOS Fallback for <dialog closedby="any">

  if (!("closedBy" in HTMLDialogElement.prototype)) {
    const outside = (e, dialog) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
      let pressedOutside = false;
      dialog.addEventListener("pointerdown", (e) => {
        pressedOutside = outside(e, dialog);
      });
      dialog.addEventListener("pointerup", (e) => {
        if (pressedOutside && outside(e, dialog)) dialog.close();
      });
    }
  }

  // ---------------- Event Wiring & Boot

  document.getElementById("theme-toggle").addEventListener("click", toggleTheme);

  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.addEventListener("click", () => switchTab(b.dataset.tab));
  });

  document.querySelectorAll(".cat-btn").forEach((b) => {
    b.addEventListener("click", () => switchCat(b.dataset.cat));
  });

  document.querySelectorAll("[data-goto]").forEach((b) => {
    b.addEventListener("click", () => switchTab(b.dataset.goto));
  });

  document.getElementById("copy-key-btn").addEventListener("click", () => {
    const key = document.getElementById("lic-key-text").textContent.trim();
    if (key) copyText(key, "Ключ скопирован");
  });

  const copyRefBtn = document.getElementById("copy-ref-btn");
  if (copyRefBtn) {
    copyRefBtn.addEventListener("click", () => {
      const link = (document.getElementById("ref-link-text") || {}).textContent;
      if (link) copyText(link.trim(), "Реферальная ссылка скопирована");
    });
  }
  const shareRefBtn = document.getElementById("share-ref-btn");
  if (shareRefBtn) {
    shareRefBtn.addEventListener("click", () => {
      const link = ((state.data && state.data.referral && state.data.referral.link) || (document.getElementById("ref-link-text") || {}).textContent || "").trim();
      if (!link) return;
      const txt = "Лови скидку -10% на первую покупку в NO ITMO — AI-ассистент для тестов с ответами возле заданий (без VPN):";
      const shareUrl = "https://t.me/share/url?url=" + encodeURIComponent(link) + "&text=" + encodeURIComponent(txt);
      openPayLink(shareUrl);
    });
  }
  const payRefBonusBtn = document.getElementById("pay-ref-bonus-btn");
  if (payRefBonusBtn) payRefBonusBtn.addEventListener("click", () => startPayment("ref_bonus"));

  document.getElementById("copy-tg-btn").addEventListener("click", () => {
    const h = document.getElementById("tg-handle-text").textContent.trim();
    if (h) copyText(h, "Скопировано: " + h);
  });

  document.getElementById("copy-host-gemini-btn").addEventListener("click", () => {
    const u = document.getElementById("host-gemini-url").textContent.trim();
    if (u) copyText(u, "РФ-хост Gemini скопирован");
  });

  document.getElementById("copy-host-or-btn").addEventListener("click", () => {
    const u = document.getElementById("host-or-url").textContent.trim();
    if (u) copyText(u, "РФ-хост OpenRouter скопирован");
  });

  document.getElementById("ping-host-btn").addEventListener("click", () => pingByokHost(false));

  document.getElementById("copy-server-btn").addEventListener("click", () => {
    const srv = document.getElementById("server-url-val").textContent.trim();
    if (srv) copyText(srv, "Адрес сервера скопирован");
  });

  document.getElementById("activate-trial-btn").addEventListener("click", activateTrial);
  const shopTrialBtn = document.getElementById("shop-trial-btn");
  if (shopTrialBtn) shopTrialBtn.addEventListener("click", activateTrial);

  document.getElementById("reset-hwid-btn").addEventListener("click", () => {
    haptic("impact");
    confirmDialog.showModal();
  });

  confirmDialog.addEventListener("close", () => {
    const val = confirmDialog.returnValue;
    confirmDialog.returnValue = "";
    if (val === "confirm") confirmResetHwid();
  });
  document.getElementById("confirm-close-btn").addEventListener("click", () => confirmDialog.close("cancel"));

  function openAppDownload(osKey) {
    haptic("impact");
    const d = state.data || {};
    const botUser = d.bot_username || "no_itmo_bot";
    let url = "";
    if (osKey === "win") {
      url = d.download_url_win || "https://github.com/Scandal099/no-itmo/releases/download/v5.0.0/NO_ITMO_v5_Setup.exe";
    } else if (osKey === "mac_arm_pkg") {
      url = d.download_url_mac_arm_pkg || "https://github.com/Scandal099/no-itmo/releases/download/v4.0.4/NO_ITMO-macOS-arm64.pkg";
    } else if (osKey === "mac_intel") {
      url = d.download_url_mac_intel_dmg || "https://github.com/Scandal099/no-itmo/releases/download/v4.0.4/NO_ITMO-macOS-x86_64.dmg";
    } else if (osKey === "mac_intel_pkg") {
      url = d.download_url_mac_intel_pkg || "https://github.com/Scandal099/no-itmo/releases/download/v4.0.4/NO_ITMO-macOS-x86_64.pkg";
    } else {
      url = d.download_url_mac_arm_dmg || d.download_url_mac || "https://github.com/Scandal099/no-itmo/releases/download/v4.0.4/NO_ITMO-macOS-arm64.dmg";
    }
    const hasFile = osKey === "win" ? d.download_win_tg_file : d.download_mac_tg_file;
    if (url && /^https?:\/\//i.test(url) && !/t\.me\/no_itmo_bot\/?$/i.test(url)) {
      openPayLink(url);
      return;
    }
    if (hasFile) {
      openPayLink("https://t.me/" + botUser + "?start=dl_" + (osKey === "win" ? "win" : "mac"));
      return;
    }
    openPayLink("https://t.me/" + botUser + "?start=dl_" + (osKey === "win" ? "win" : "mac"));
  }

  document.getElementById("sheet-close-btn").addEventListener("click", () => checkoutDialog.close());
  const scrollHostBtn = document.getElementById("scroll-to-host-btn");
  if (scrollHostBtn) {
    scrollHostBtn.addEventListener("click", () => {
      const sec = document.getElementById("byok-host-section");
      if (sec) sec.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }
  const submitTicketBtn = document.getElementById("submit-ticket-btn");
  if (submitTicketBtn) submitTicketBtn.addEventListener("click", submitSupportTicket);
  const promoApplyBtn = document.getElementById("promo-apply-btn");
  if (promoApplyBtn) promoApplyBtn.addEventListener("click", redeemPromoCode);
  const promoInput = document.getElementById("promo-code-input");
  if (promoInput) {
    promoInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        redeemPromoCode();
      }
    });
  }
  const dlWinBtn = document.getElementById("dl-win-btn");
  if (dlWinBtn) dlWinBtn.addEventListener("click", () => openAppDownload("win"));
  const dlMacBtn = document.getElementById("dl-mac-btn");
  if (dlMacBtn) dlMacBtn.addEventListener("click", () => openAppDownload("mac_arm"));
  const dlMacArmBtn = document.getElementById("dl-mac-arm-btn");
  if (dlMacArmBtn) dlMacArmBtn.addEventListener("click", () => openAppDownload("mac_arm"));
  const dlMacArmPkgBtn = document.getElementById("dl-mac-arm-pkg-btn");
  if (dlMacArmPkgBtn) dlMacArmPkgBtn.addEventListener("click", () => openAppDownload("mac_arm_pkg"));
  const dlMacIntelBtn = document.getElementById("dl-mac-intel-btn");
  if (dlMacIntelBtn) dlMacIntelBtn.addEventListener("click", () => openAppDownload("mac_intel"));
  const dlMacIntelPkgBtn = document.getElementById("dl-mac-intel-pkg-btn");
  if (dlMacIntelPkgBtn) dlMacIntelPkgBtn.addEventListener("click", () => openAppDownload("mac_intel_pkg"));

  const subGateJoinBtn = document.getElementById("sub-gate-join-btn");
  if (subGateJoinBtn) {
    subGateJoinBtn.addEventListener("click", (e) => {
      const url = (state.data && state.data.sub_channel_url) || subGateJoinBtn.href;
      if (tg && typeof tg.openTelegramLink === "function" && /^https:\/\/t\.me\//i.test(url)) {
        e.preventDefault();
        try {
          tg.openTelegramLink(url);
        } catch (err) {
          window.open(url, "_blank", "noopener");
        }
      }
    });
  }
  const subGateCheckBtn = document.getElementById("sub-gate-check-btn");
  if (subGateCheckBtn) {
    subGateCheckBtn.addEventListener("click", async () => {
      subGateCheckBtn.disabled = true;
      subGateCheckBtn.textContent = "ПРОВЕРЯЮ…";
      try {
        await loadBootstrap(true);
        if (state.data && state.data.sub_required) {
          haptic("error");
          showToast("Подписка ещё не найдена. Подпишитесь и проверьте снова.");
        } else {
          haptic("success");
          showToast("Подписка подтверждена! Добро пожаловать.");
        }
      } finally {
        subGateCheckBtn.disabled = false;
        subGateCheckBtn.textContent = "✓ ПРОВЕРИТЬ ПОДПИСКУ";
      }
    });
  }
  const sbpBtnEl = document.getElementById("pay-sbp-btn");
  if (sbpBtnEl) sbpBtnEl.addEventListener("click", () => startPayment("sbp"));
  const sbpStubBack = document.getElementById("sbp-stub-back-btn");
  if (sbpStubBack) {
    sbpStubBack.addEventListener("click", () => {
      document.getElementById("sheet-sbp-stub").hidden = true;
      document.getElementById("sheet-pay-methods").hidden = false;
    });
  }
  document.getElementById("pay-crypto-btn").addEventListener("click", () => startPayment("cryptobot"));
  document.getElementById("pay-stars-btn").addEventListener("click", () => startPayment("stars"));
  document.getElementById("open-invoice-btn").addEventListener("click", () => openPayLink(state.pendingPayUrl));
  document.getElementById("verify-invoice-btn").addEventListener("click", verifyCryptoInvoice);

  document.getElementById("unlock-byok-btn").addEventListener("click", () => {
    switchTab("shop");
    switchCat("byok");
    openCheckout("byok");
  });

  document.querySelectorAll(".model-chip").forEach((chip) => {
    chip.addEventListener("click", () => copyText(chip.dataset.copy, "Скопировано: " + chip.dataset.copy));
  });

  window.addEventListener("resize", drawPixelBackdrop);

  // Boot Telegram WebApp SDK cleanly
  if (tg) {
    try {
      tg.ready();
      tg.expand();
    } catch (e) {}
  }

  syncThemeUI();
  startBgLoop();
  playPixelDissolve({ duration: 680, cell: 4 });
  scrambleElement(document.querySelector(".brand-wordmark"), { duration: 760, delay: 90 });
  scrambleElement(document.getElementById("theme-tag"), { duration: 640, delay: 140 });

  // Allow direct preview tab/cat via query params (?preview=1&tab=shop&cat=sub)
  if (PREVIEW_MODE) {
    const initTab = params.get("tab");
    const initCat = params.get("cat");
    const initTheme = params.get("theme");
    if (initTheme === "light" || initTheme === "dark") {
      colorMeta.content = initTheme;
      syncThemeUI();
    }
    if (initCat) state.activeCat = initCat;
    loadBootstrap().then(() => {
      if (initTab) switchTab(initTab);
      if (initCat) switchCat(initCat);
      if (params.get("sheet")) openCheckout(params.get("sheet"));
    });
  } else {
    loadBootstrap();
  }
})();
