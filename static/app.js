(() => {
  const SUBJECT_META = [
    { key: "vocab", name: "英语单词", priority: "最主要", badge: "badge-blue", cls: "primary-subject" },
    { key: "anatomy", name: "解剖学", priority: "其次", badge: "badge-purple", cls: "anatomy" },
    { key: "politics", name: "政治", priority: "再其次", badge: "badge-red", cls: "politics" },
    { key: "physiology", name: "生理学", priority: "最次", badge: "badge-green", cls: "physiology" },
  ];

  const SUBJECT_SPECIALTY = {
    vocab: "高频词汇 · 极速提取",
    anatomy: "图谱定位 · 方位辨析",
    physiology: "因果通路 · 机制完形",
    politics: "时政考点 · 精准辨析",
  };

  const DEFAULT_HOTKEYS = {
    reveal: "Space",
    rate1: "1",
    rate2: "2",
    rate3: "3",
    rate4: "4",
    known: "k",
    speak: "r",
    undo: "z",
  };

  const HOTKEY_META = [
    { key: "reveal", label: "查看意思 / 显示答案" },
    { key: "rate1", label: "忘记（Again）" },
    { key: "rate2", label: "模糊（Hard）" },
    { key: "rate3", label: "认识（Good）" },
    { key: "rate4", label: "太简单（Easy）" },
    { key: "known", label: "一键标熟知" },
    { key: "speak", label: "朗读发音" },
    { key: "undo", label: "撤回上一题" },
  ];

  function loadHotkeys() {
    try {
      const raw = localStorage.getItem("medstudy_hotkeys_v1");
      if (!raw) return { ...DEFAULT_HOTKEYS };
      const parsed = JSON.parse(raw);
      return { ...DEFAULT_HOTKEYS, ...(parsed && typeof parsed === "object" ? parsed : {}) };
    } catch (_) {
      return { ...DEFAULT_HOTKEYS };
    }
  }

  function saveHotkeys(hk) {
    state.hotkeys = { ...DEFAULT_HOTKEYS, ...hk };
    try {
      localStorage.setItem("medstudy_hotkeys_v1", JSON.stringify(state.hotkeys));
    } catch (_) {}
  }

  function normalizeKeyEvent(e) {
    if (!e || !e.key) return "";
    if (e.code === "Space" || e.key === " ") return "Space";
    if (e.key.length === 1) return e.key.toLowerCase();
    return e.key;
  }

  function formatKeyLabel(k) {
    if (!k) return "未设";
    if (k === "Space") return "Space";
    if (k === "Enter") return "Enter";
    if (k === "ArrowLeft") return "←";
    if (k === "ArrowRight") return "→";
    if (k === "ArrowUp") return "↑";
    if (k === "ArrowDown") return "↓";
    if (k.length === 1) return k.toUpperCase();
    return k;
  }

  const state = {
    tab: "home",
    theme: localStorage.getItem("medstudy_theme") || "light",
    autoSpeak: localStorage.getItem("medstudy_autospeak") === "true",
    hotkeys: loadHotkeys(),
    recordingHotkey: null,
    user: null,
    dashboard: null,
    neuro: null,
    study: {
      deckId: null,
      deckName: "",
      mode: "plan", // plan | starred | all
      strategy: "mix", // mix | review_only | today_recap | leech
      step: 0,
      allowExtraNew: false,
      earlyShort: false,
      status: "card", // card | waiting | done
      reason: null,
      card: null,
      stats: null,
      revealed: false,
      vocabMode: "recall", // recall | choice | spell
      showExampleHint: false,
      spellHintLen: 0,
      spellResultHtml: "",
      vocabChoices: [],
      vocabChoicePicked: null,
      selectedChoices: new Set(),
      choiceSubmitted: false,
      revealedClozes: new Set(),
      checkedAnatPoints: new Set(),
      polMasked: false,
      sessionReviewed: 0,
      lastCardId: null,
      lastUndo: null,
    },
    bank: {
      subject: "all",
      deckId: "all",
      decks: [],
      starredOnly: false,
      query: "",
      subView: "list",
      uploadedImageUrl: "",
    },
  };

  let clockTimer = null;
  let currentAudio = null;
  let ttsSessionToken = 0;

  const $ = (sel) => document.querySelector(sel);

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  let toastTimer = null;
  function showToast(msg) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2300);
  }

  function formatCountdown(sec) {
    const s = Math.max(0, Math.floor(sec));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }

  function stopStudyClock() {
    if (clockTimer) {
      clearInterval(clockTimer);
      clockTimer = null;
    }
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      credentials: "same-origin",
      headers: opts.body instanceof FormData ? undefined : { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    if (res.status === 401) {
      stopStudyClock();
      showAuthScreen();
      throw new Error("未登录或会话已过期");
    }
    if (!res.ok) {
      let detail = `请求失败 (${res.status})`;
      try {
        const data = await res.json();
        if (data.detail) detail = data.detail;
      } catch (_) {}
      throw new Error(detail);
    }
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) return res.json();
    return res;
  }

  function showAuthScreen() {
    $("#auth-screen").classList.remove("hidden");
    $("#app-shell").classList.add("hidden");
    $("#login-password").value = "";
  }

  function showAppShell() {
    $("#auth-screen").classList.add("hidden");
    $("#app-shell").classList.remove("hidden");
  }

  function applyTheme(theme) {
    state.theme = theme === "dark" ? "dark" : "light";
    localStorage.setItem("medstudy_theme", state.theme);
    document.documentElement.setAttribute("data-theme", state.theme);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", state.theme === "dark" ? "#0b1120" : "#f4f6fb");
  }

  function setTopbar(title, actionsHtml = "") {
    $("#topbar-title").textContent = title;
    const themeBtn = `<button class="btn btn-secondary btn-sm" id="theme-toggle-btn" title="切换深色/浅色">${state.theme === "dark" ? "☀️" : "🌙"}</button>`;
    $("#topbar-actions").innerHTML = `${actionsHtml}${themeBtn}`;
    $("#theme-toggle-btn")?.addEventListener("click", () => {
      applyTheme(state.theme === "dark" ? "light" : "dark");
      const btn = $("#theme-toggle-btn");
      if (btn) btn.textContent = state.theme === "dark" ? "☀️" : "🌙";
    });
  }

  function switchTab(tab) {
    if (tab !== "study") stopStudyClock();
    if (tab !== "study" && tab !== "reading") stopSpeaking();
    state.tab = tab;
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    document.querySelectorAll(".nav-item").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
    });
    if (tab === "study" || tab === "reading") {
      $("#bottom-nav").classList.add("hidden");
      $(`#view-${tab}`).classList.add("active");
    } else {
      $("#bottom-nav").classList.remove("hidden");
      $(`#view-${tab}`).classList.add("active");
    }
    if (tab === "home") loadDashboard();
    if (tab === "bank") renderBank();
    if (tab === "pool") renderPool();
    if (tab === "reading") openReadingView();
    if (tab === "settings") renderSettings();
  }

  // ---------------- HOME & PLANS ----------------
  function neuroStageLabel(stage) {
    if (stage === "personalized") return "已为你大脑个性化";
    if (stage === "warming") return "热身自适应";
    return "冷启动 · 群体先验";
  }

  function renderNeuroCurveSvg(curvePoints) {
    const pts = Array.isArray(curvePoints) ? curvePoints : [];
    if (!pts.length) {
      return `<div class="muted" style="font-size:12px;padding:12px 0;">暂无曲线数据，完成几次复习后将生成双曲线对比</div>`;
    }
    const W = 320;
    const H = 128;
    const padL = 28;
    const padR = 10;
    const padT = 10;
    const padB = 22;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const maxDay = Math.max(30, ...pts.map((p) => Number(p.day || 0)));
    const normR = (v) => {
      const n = Number(v ?? 0);
      return Math.max(0, Math.min(1, n > 1 ? n / 100 : n));
    };
    const toX = (d) => padL + (Number(d || 0) / maxDay) * plotW;
    const toY = (r) => padT + (1 - normR(r)) * plotH;

    const buildPath = (key) =>
      pts
        .map((p, i) => `${i === 0 ? "M" : "L"}${toX(p.day).toFixed(1)},${toY(p[key]).toFixed(1)}`)
        .join(" ");

    const popPath = buildPath("population_r");
    const perPath = buildPath("personal_r");
    const axisDays = [0, 7, 15, 30];

    return `
      <div class="neuro-curve-wrap">
        <svg viewBox="0 0 ${W} ${H}" width="100%" style="display:block;overflow:visible;" role="img" aria-label="NeuroMem 双遗忘曲线对比图">
          ${[0.25, 0.5, 0.75, 1.0].map((r) => {
            const y = toY(r).toFixed(1);
            return `
              <line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="currentColor" stroke-opacity="0.09" stroke-width="1" />
              <text x="${padL - 4}" y="${Number(y) + 3}" text-anchor="end" font-size="9" fill="currentColor" opacity="0.45">${Math.round(r * 100)}%</text>
            `;
          }).join("")}
          <path d="${popPath}" fill="none" stroke="currentColor" stroke-opacity="0.38" stroke-width="1.6" stroke-dasharray="4 3" />
          <path d="${perPath}" fill="none" stroke="var(--primary, #9e3b2d)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />
          ${axisDays.map((d) => `
            <text x="${toX(d).toFixed(1)}" y="${H - 5}" text-anchor="middle" font-size="9.5" fill="currentColor" opacity="0.55">${d}d</text>
          `).join("")}
        </svg>
        <div class="neuro-curve-legend">
          <span><i style="display:inline-block;width:14px;height:2.5px;background:var(--primary, #9e3b2d);vertical-align:middle;margin-right:4px;"></i>你的个人遗忘曲线</span>
          <span><i style="display:inline-block;width:14px;height:0;border-top:2px dashed currentColor;opacity:0.45;vertical-align:middle;margin-right:4px;"></i>群体先验基准</span>
        </div>
      </div>
    `;
  }

  function renderNeuroDashboard(neuro) {
    if (!neuro) return "";
    const prof = neuro.profile || {};
    const stage = prof.calibration_stage || "cold_start";
    const calReviews = Number(prof.calibrated_reviews ?? neuro.total_reviews ?? 0);
    const nextAt = Number(prof.next_auto_at || 0);
    const progPct = nextAt > 0 ? Math.min(100, Math.round((calReviews / nextAt) * 100)) : 100;
    const peakHours =
      Array.isArray(prof.peak_hours) && prof.peak_hours.length
        ? prof.peak_hours.map((h) => `${h}:00`).join(" / ")
        : "收集数据中";
    const subjects = Array.isArray(neuro.subjects) ? neuro.subjects : [];
    const medianRt = neuro.median_rt_ms ? `${(Number(neuro.median_rt_ms) / 1000).toFixed(2)}s` : "—";
    const impPct = prof.improvement_pct != null ? `${Number(prof.improvement_pct).toFixed(1)}%` : "—";

    return `
      <div class="card neuro-card">
        <div class="neuro-header">
          <div>
            <div style="font-weight:800;font-size:15px;">🧠 NeuroMem 大脑记忆模型</div>
            <div class="muted" style="font-size:12px;margin-top:2px;">已追踪 ${neuro.tracked_cards || 0} 张卡片 · 累计 ${neuro.total_reviews || 0} 次提取</div>
          </div>
          <span class="neuro-stage-badge">${escapeHtml(neuroStageLabel(stage))}</span>
        </div>

        <div style="margin:10px 0 6px;">
          <div style="display:flex;justify-content:space-between;font-size:11.5px;" class="muted">
            <span>校准进度 (${calReviews}${nextAt > 0 ? ` / ${nextAt}` : ""} 次有效复习)</span>
            <span>${nextAt > 0 ? `距下次自动微调 ${Math.max(0, nextAt - calReviews)} 次` : "已达个性化稳态"}</span>
          </div>
          <div class="neuro-progress-track">
            <div class="neuro-progress-fill" style="width:${progPct}%;"></div>
          </div>
        </div>

        ${renderNeuroCurveSvg(neuro.curve_points)}

        <div class="neuro-kpi-grid">
          <div class="neuro-kpi-box">
            <div class="muted" style="font-size:11px;">平均稳定度</div>
            <div style="font-size:16px;font-weight:800;">${Number(neuro.avg_stability_days || 0).toFixed(1)} 天</div>
          </div>
          <div class="neuro-kpi-box">
            <div class="muted" style="font-size:11px;">平均难度</div>
            <div style="font-size:16px;font-weight:800;">${Number(neuro.avg_difficulty || 0).toFixed(2)}</div>
          </div>
          <div class="neuro-kpi-box">
            <div class="muted" style="font-size:11px;">中位提取耗时</div>
            <div style="font-size:16px;font-weight:800;">${medianRt}</div>
          </div>
          <div class="neuro-kpi-box">
            <div class="muted" style="font-size:11px;">预测误差改善</div>
            <div style="font-size:16px;font-weight:800;">${impPct}</div>
          </div>
        </div>

        <div class="neuro-insight-box">
          <div style="font-size:12px;"><b>⏰ 最佳背诵时段：</b>${escapeHtml(peakHours)}</div>
          <div class="muted" style="font-size:12px;margin-top:4px;">${escapeHtml(prof.brain_summary || "持续复习后，NeuroMem 将自动拟合你的个人记忆衰减特征。")}</div>
        </div>

        ${subjects.length ? `
          <div class="neuro-subj-grid">
            ${subjects.map((s) => `
              <div class="neuro-subj-item" data-subject="${escapeHtml(s.key)}">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:4px;">
                  <b style="font-size:12.5px;">${escapeHtml(s.name)}</b>
                  <span class="muted" style="font-size:10.5px;">${escapeHtml(s.specialty_tag || "")}</span>
                </div>
                <div class="muted" style="font-size:11px;margin-top:4px;">
                  追踪 ${s.tracked || 0} · S ${Number(s.avg_stability || 0).toFixed(1)}d · D ${Number(s.avg_difficulty || 0).toFixed(2)} · 目标 ${(Number(s.target_retention || 0.85) * 100).toFixed(0)}%
                </div>
              </div>
            `).join("")}
          </div>
        ` : ""}

        <button class="btn btn-soft btn-block neuro-btn-calibrate" id="neuro-calibrate-btn" style="margin-top:10px;">
          🧠 立即校准我的大脑模型
        </button>
      </div>
    `;
  }

  function bindNeuroCalibrate(container, onUpdated) {
    const btn = container?.querySelector("#neuro-calibrate-btn");
    if (!btn) return;
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "正在拟合大脑参数...";
      try {
        const res = await api("/api/neuro/calibrate", { method: "POST" });
        state.neuro = res;
        showToast("🧠 大脑记忆模型已完成校准");
        if (onUpdated) onUpdated(res);
      } catch (err) {
        showToast(err.message);
        btn.disabled = false;
        btn.textContent = "🧠 立即校准我的大脑模型";
      }
    });
  }

  async function loadDashboard() {
    const userChip = state.user
      ? `<span class="badge ${state.user.role === "admin" ? "badge-blue" : "badge-green"}">${escapeHtml(state.user.username)}</span>`
      : "";
    setTopbar("NeuroMem 神经复习", userChip);
    const el = $("#view-home");
    el.innerHTML = `<div class="card muted">正在加载词书模块与 NeuroMem 神经记忆模型...</div>`;
    try {
      const [data, neuro] = await Promise.all([
        api("/api/dashboard"),
        api("/api/neuro/stats").catch(() => null),
      ]);
      state.dashboard = data;
      state.neuro = neuro;
      renderDashboard(data);
    } catch (err) {
      el.innerHTML = `<div class="card error-text">${escapeHtml(err.message)}</div>`;
    }
  }

  function openPlanModal(deck) {
    const modal = document.createElement("div");
    modal.className = "plan-modal-backdrop";
    const unlearned = deck.unlearned || 0;
    modal.innerHTML = `
      <div class="plan-modal">
        <h3 style="margin:0 0 6px;">⚙️ 制定学习计划</h3>
        <div class="muted" style="margin-bottom:14px;">${escapeHtml(deck.name)} · 剩余未学 <b>${unlearned}</b> 题</div>
        <div class="form-group">
          <label>计划几天刷完剩余内容？（例如：40 天）</label>
          <input id="plan-days-input" type="number" min="1" max="365" value="${deck.target_days}" />
        </div>
        <div class="form-group">
          <label>每日新学数量（自动换算，也可直接修改）</label>
          <input id="plan-daily-input" type="number" min="1" max="1000" value="${deck.daily_new_limit}" />
        </div>
        <div id="plan-preview-text" class="detail-block" style="margin-bottom:14px;"></div>
        <div style="display:flex;gap:8px;">
          <button class="btn btn-secondary" style="flex:1;" id="plan-cancel-btn">取消</button>
          <button class="btn btn-primary" style="flex:1;" id="plan-save-btn">保存计划</button>
        </div>
      </div>
    `;
    document.body.appendChild(modal);

    const daysInput = modal.querySelector("#plan-days-input");
    const dailyInput = modal.querySelector("#plan-daily-input");
    const preview = modal.querySelector("#plan-preview-text");

    const updatePreview = (source) => {
      if (source === "days") {
        const d = Math.max(1, parseInt(daysInput.value || "1", 10));
        const daily = unlearned > 0 ? Math.max(1, Math.ceil(unlearned / d)) : 10;
        dailyInput.value = daily;
      } else if (source === "daily") {
        const daily = Math.max(1, parseInt(dailyInput.value || "1", 10));
        const d = unlearned > 0 ? Math.max(1, Math.ceil(unlearned / daily)) : 1;
        daysInput.value = d;
      }
      const d = Math.max(1, parseInt(daysInput.value || "1", 10));
      const daily = Math.max(1, parseInt(dailyInput.value || "1", 10));
      preview.innerHTML = `系统每天将为你安排 <b>${daily}</b> 个新词/新题，并由 NeuroMem 动态遗忘曲线根据你的稳定度与提取速度实时调度复习，预计 <b>${d} 天</b>内刷完一轮。`;
    };
    updatePreview();

    daysInput.addEventListener("input", () => updatePreview("days"));
    dailyInput.addEventListener("input", () => updatePreview("daily"));
    modal.querySelector("#plan-cancel-btn").addEventListener("click", () => modal.remove());
    modal.addEventListener("click", (e) => {
      if (e.target === modal) modal.remove();
    });
    modal.querySelector("#plan-save-btn").addEventListener("click", async () => {
      const target_days = Math.max(1, parseInt(daysInput.value || "1", 10));
      try {
        await api(`/api/decks/${deck.id}/plan`, {
          method: "PUT",
          body: JSON.stringify({ target_days }),
        });
        modal.remove();
        showToast("学习计划已更新");
        loadDashboard();
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  function renderDashboard(data) {
    const el = $("#view-home");
    const upcoming = Array.isArray(data.upcoming_7days) ? data.upcoming_7days : [];
    const maxForecast = Math.max(1, ...upcoming.map((d) => d.count));
    const decks = Array.isArray(data.decks) ? data.decks : [];

    const forecastHtml = upcoming.length
      ? `
        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <b style="font-size:14px;">📈 NeuroMem 未来 7 天复习预报</b>
            <span class="muted" style="font-size:12px;">已进入曲线的卡片</span>
          </div>
          <div class="forecast-bars">
            ${upcoming
              .map((d) => {
                const h = d.count === 0 ? 4 : Math.max(12, Math.round((d.count / maxForecast) * 58));
                return `
                  <div class="forecast-col">
                    <div class="forecast-count">${d.count}</div>
                    <div class="forecast-bar-wrap">
                      <div class="forecast-bar" style="height:${h}px;opacity:${d.count ? 1 : 0.25};"></div>
                    </div>
                    <div class="forecast-label">${escapeHtml(d.label)}</div>
                  </div>
                `;
              })
              .join("")}
          </div>
        </div>
      `
      : "";

    const subjectSectionsHtml = SUBJECT_META.map((m) => {
      const subjDecks = decks.filter((d) => d.subject === m.key);
      if (!subjDecks.length) return "";
      const neuroSubj = (state.neuro?.subjects || []).find((s) => s.key === m.key);
      const specialtyTag = neuroSubj?.specialty_tag || SUBJECT_SPECIALTY[m.key] || "";
      const deckCardsHtml = subjDecks
        .map((dk) => {
          const todayTodo = (dk.due_short || 0) + (dk.due_review || 0) + (dk.today_new_left || 0);
          const pct = dk.total > 0 ? Math.round((dk.learned / dk.total) * 100) : 0;
          const waitHint =
            dk.waiting_short > 0 && dk.next_short_in_seconds !== null
              ? `<span class="badge badge-amber">⏱ ${dk.waiting_short}词待5/30m巩固 (${formatCountdown(dk.next_short_in_seconds)})</span>`
              : "";
          return `
            <div class="subject-card deck-card ${m.cls}" data-subject="${escapeHtml(dk.subject)}">
              <div class="subject-header">
                <div>
                  <div class="subject-title">
                    <span>${escapeHtml(dk.name)}</span>
                    <span class="badge ${m.badge}">${m.priority}</span>
                    ${specialtyTag ? `<span class="deck-specialty-tag">${escapeHtml(specialtyTag)}</span>` : ""}
                  </div>
                  <div class="muted" style="margin-top:3px;">
                    已学 ${dk.learned} / ${dk.total} (${pct}%) · 已掌握 ${dk.mastered}${dk.known_count ? ` · 已熟知 ${dk.known_count}` : ""}
                  </div>
                </div>
                <div style="text-align:right;">
                  <div style="font-size:22px;font-weight:800;color:${todayTodo > 0 ? "var(--primary)" : "var(--green)"};">${todayTodo}</div>
                  <div class="muted" style="font-size:11px;">今日待学</div>
                </div>
              </div>

              <div class="deck-plan-strip">
                <div>
                  <b>计划：</b>每日 <b>${dk.daily_new_limit}</b> 词 · 约 <b>${dk.target_days}</b> 天刷完
                  ${dk.unlearned > 0 ? `<span class="muted">（预计 ${escapeHtml(dk.est_finish_date)}）</span>` : `<span style="color:var(--green);font-weight:700;">（全部已开背）</span>`}
                </div>
                <button class="btn btn-secondary btn-sm" data-plan-deck="${dk.id}">⚙️ 定计划</button>
              </div>

              <div class="subject-stats" style="flex-wrap:wrap;gap:8px;margin:8px 0 12px;">
                <span>到点巩固 <b style="color:${dk.due_short > 0 ? "var(--red)" : "inherit"};">${dk.due_short}</b></span>
                <span>到期复习 <b>${dk.due_review}</b></span>
                <span>今日新词 <b>${dk.today_new_done}/${dk.daily_new_limit}</b></span>
                ${dk.leech_count > 0 ? `<span style="color:var(--red);">🔥 顽固词 <b>${dk.leech_count}</b></span>` : ""}
                ${waitHint}
              </div>

              <div class="subject-actions" style="flex-wrap:wrap;">
                <button class="btn btn-primary btn-sm" style="flex:1;min-width:140px;" data-start-deck="${dk.id}" data-mode="plan" data-strategy="mix">
                  ${todayTodo > 0 ? `开始学习 (${todayTodo})` : dk.waiting_short > 0 ? "查看 5/30m 倒计时" : "今日已完成 · 自由练习"}
                </button>
                <button class="btn btn-soft btn-sm" data-start-deck="${dk.id}" data-mode="plan" data-strategy="today_recap" ${dk.today_recap_count === 0 ? "disabled style='opacity:.45'" : ""}>
                  🌙 速览 (${dk.today_recap_count || 0})
                </button>
                <button class="btn btn-soft btn-sm" data-start-deck="${dk.id}" data-mode="starred" ${dk.starred === 0 ? "disabled style='opacity:.45'" : ""}>
                  错题 (${dk.starred})
                </button>
              </div>
              <div class="subject-actions" style="margin-top:8px;flex-wrap:wrap;">
                <button class="btn btn-secondary btn-sm" data-shuffle-deck="${dk.id}">🔀 乱序</button>
                ${dk.leech_count > 0 ? `<button class="btn btn-danger btn-sm" data-start-deck="${dk.id}" data-mode="plan" data-strategy="leech">🔥 抢救顽固词 (${dk.leech_count})</button>` : ""}
                ${dk.due_review >= 30 ? `<button class="btn btn-secondary btn-sm" data-smooth-deck="${dk.id}">🛟 平滑积压 (${dk.due_review})</button>` : ""}
              </div>
            </div>
          `;
        })
        .join("");

      return `
        <div class="section-title">
          <span>${m.name}（独立模块）</span>
          <span class="badge ${m.badge}">${m.priority}</span>
        </div>
        ${deckCardsHtml}
      `;
    }).join("");

    el.innerHTML = `
      <div class="hero-stats">
        <div class="hero-row">
          <div>
            <div class="hero-sub">今日计划待学总计</div>
            <div class="hero-num">${data.total_due}</div>
          </div>
          <div style="text-align:right;">
            <div class="hero-sub">连续打卡</div>
            <div class="hero-num">${data.streak_days} <span style="font-size:15px;font-weight:600;">天</span></div>
          </div>
        </div>
        <div class="hero-pills">
          <div class="hero-pill">今日已巩固<strong>${data.today_reviews} 次</strong></div>
          <div class="hero-pill">总题库量<strong>${data.total_cards} 题</strong></div>
        </div>
      </div>
      <div class="card" style="display:flex;align-items:center;justify-content:space-between;gap:12px;border:1.5px solid var(--primary);background:linear-gradient(135deg, rgba(16,185,129,0.07), rgba(14,165,233,0.06));">
        <div>
          <div style="font-weight:700;font-size:15px;">📰 今日单词变阅读</div>
          <div class="muted" style="margin-top:2px;">把今天背过的英语单词串成一篇阅读短文，语境巩固记忆</div>
        </div>
        <button class="btn btn-primary btn-sm" id="home-open-reading" style="white-space:nowrap;">生成/查看</button>
      </div>
      ${renderNeuroDashboard(state.neuro)}
      ${forecastHtml}
      ${subjectSectionsHtml}
    `;

    bindNeuroCalibrate(el, () => renderDashboard(state.dashboard));
    $("#home-open-reading")?.addEventListener("click", () => switchTab("reading"));

    el.querySelectorAll("[data-plan-deck]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const dk = decks.find((x) => x.id === Number(btn.dataset.planDeck));
        if (dk) openPlanModal(dk);
      });
    });

    el.querySelectorAll("[data-start-deck]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const dk = decks.find((x) => x.id === Number(btn.dataset.startDeck));
        const mode = btn.dataset.mode;
        const strategy = btn.dataset.strategy || "mix";
        startStudyDeck(dk, mode, strategy);
      });
    });

    el.querySelectorAll("[data-shuffle-deck]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/decks/${btn.dataset.shuffleDeck}/shuffle`, { method: "POST" });
          showToast(`已将该模块 ${res.shuffled} 条内容彻底打乱为乱序`);
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    el.querySelectorAll("[data-smooth-deck]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("将把当前积压的长期到期词均匀分摊到今天、明天、后天三天复习，确定吗？")) return;
        try {
          const res = await api(`/api/decks/${btn.dataset.smoothDeck}/smooth-backlog`, { method: "POST" });
          showToast(`已平滑分摊 ${res.smoothed} 条积压复习`);
          loadDashboard();
        } catch (err) {
          showToast(err.message);
        }
      });
    });
  }

  // ---------------- REAL-CLOCK STUDY ----------------
  function stopSpeaking() {
    ttsSessionToken += 1;
    if (currentAudio) {
      try {
        currentAudio.onended = null;
        currentAudio.onerror = null;
        currentAudio.pause();
        currentAudio.src = "";
      } catch (_) {}
      currentAudio = null;
    }
    window.speechSynthesis?.cancel();
  }

  function speakWithSynthesis(text, accent = "en-US") {
    if (!("speechSynthesis" in window)) {
      showToast("当前浏览器不支持语音朗读");
      return Promise.resolve(false);
    }
    return new Promise((resolve) => {
      const utter = new SpeechSynthesisUtterance(text);
      const targetLang = String(accent).includes("GB") ? "en-GB" : "en-US";
      utter.lang = targetLang;
      utter.rate = 0.92;
      const voices = window.speechSynthesis.getVoices ? window.speechSynthesis.getVoices() : [];
      const matched =
        voices.find((v) => v.lang && v.lang.toLowerCase() === targetLang.toLowerCase()) ||
        voices.find((v) => v.lang && v.lang.toLowerCase().startsWith("en-"));
      if (matched) utter.voice = matched;
      utter.onend = () => resolve(true);
      utter.onerror = () => resolve(false);
      window.speechSynthesis.speak(utter);
    });
  }

  function splitTtsChunks(clean) {
    if (clean.length <= 160) return [clean];
    const rawSentences = clean.match(/[^.!?]+[.!?]*/g) || [clean];
    const chunks = [];
    for (const s of rawSentences) {
      const trimmed = s.trim();
      if (!trimmed) continue;
      if (trimmed.length <= 160) {
        chunks.push(trimmed);
        continue;
      }
      const words = trimmed.split(/\s+/);
      let cur = "";
      for (const w of words) {
        if (!cur) {
          if (w.length > 180) {
            for (let i = 0; i < w.length; i += 180) chunks.push(w.slice(i, i + 180));
          } else {
            cur = w;
          }
        } else if (cur.length + 1 + w.length <= 180) {
          cur += " " + w;
        } else {
          chunks.push(cur);
          if (w.length > 180) {
            for (let i = 0; i < w.length; i += 180) chunks.push(w.slice(i, i + 180));
            cur = "";
          } else {
            cur = w;
          }
        }
      }
      if (cur) chunks.push(cur);
    }
    return chunks.length ? chunks : [clean.slice(0, 180)];
  }

  function playTtsChunk(chunk, accent, myToken) {
    return new Promise((resolve) => {
      if (myToken !== ttsSessionToken) {
        resolve();
        return;
      }
      const acc = String(accent).includes("GB") ? "uk" : "us";
      const audio = new Audio(`/api/tts?text=${encodeURIComponent(chunk)}&accent=${acc}`);
      currentAudio = audio;
      let settled = false;
      const finish = (fallback) => {
        if (settled) return;
        settled = true;
        if (currentAudio === audio) currentAudio = null;
        if (myToken !== ttsSessionToken) {
          resolve();
          return;
        }
        if (fallback) {
          speakWithSynthesis(chunk, accent).then(resolve);
        } else {
          resolve();
        }
      };
      audio.onended = () => finish(false);
      audio.onerror = () => finish(true);
      const p = audio.play();
      if (p && typeof p.catch === "function") {
        p.catch(() => finish(true));
      }
    });
  }

  async function speakWord(text, accent = "en-US") {
    const clean = String(text || "").replace(/▲/g, "").replace(/\s+/g, " ").trim();
    if (!clean) return;
    stopSpeaking();
    const myToken = ttsSessionToken;
    const chunks = splitTtsChunks(clean);
    for (const chunk of chunks) {
      if (myToken !== ttsSessionToken) break;
      await playTtsChunk(chunk, accent, myToken);
    }
  }

  function buildVocabChoices(card) {
    const distractors = Array.isArray(card.distractors) ? card.distractors.slice(0, 3) : [];
    const options = [{ text: card.back, correct: true }];
    for (const d of distractors) {
      if (d && d !== card.back) options.push({ text: d, correct: false });
    }
    for (let i = options.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [options[i], options[j]] = [options[j], options[i]];
    }
    return options;
  }

  function renderNeuroStrip(card) {
    const n = card.neuro || {};
    const sTxt = n.stability != null && Number(n.stability) > 0 ? `${Number(n.stability).toFixed(1)}d` : "新卡";
    const dTxt = n.difficulty != null && Number(n.difficulty) > 0 ? Number(n.difficulty).toFixed(2) : "—";
    const rTxt = card.retention_pct != null ? `${card.retention_pct}%` : "—";
    const stageTxt = neuroStageLabel(n.calibration_stage || state.neuro?.profile?.calibration_stage);
    return `
      <div class="neuro-strip" title="NeuroMem 动态记忆状态">
        <span class="neuro-pill">稳定度 S <b>${escapeHtml(sTxt)}</b></span>
        <span class="neuro-pill">难度 D <b>${escapeHtml(dTxt)}</b></span>
        <span class="neuro-pill">留存 R <b>${escapeHtml(rTxt)}</b></span>
        <span class="neuro-pill neuro-pill-accent">${escapeHtml(stageTxt)}</span>
      </div>
    `;
  }

  function highlightAnatTerms(escapedText) {
    return escapedText.replace(/(上|下|内|外|前|后|左|右|动脉|静脉|神经|韧带|骨|肌)/g, `<span class="anat-dir-kw">$1</span>`);
  }

  function formatPhysioArrows(escapedText) {
    return escapedText.replace(/(?:→|-&gt;|=&gt;)/g, `<span class="physio-arrow">→</span>`);
  }

  function maskPoliticsTerms(escapedText) {
    return escapedText.replace(/(“[^”]+”|《[^》]+》|「[^」]+」)/g, `<span class="pol-mask">$1</span>`);
  }

  function renderRetentionBadge(card) {
    if (card.stage === 0 || card.retention_pct === null || card.retention_pct === undefined) {
      return `<span class="badge badge-blue">新词/未学</span>`;
    }
    const r = Number(card.retention_pct);
    const cls = r >= 75 ? "retention-high" : r >= 45 ? "retention-mid" : "retention-low";
    return `<span class="retention-pill ${cls}">记忆保留 ${r}%</span>`;
  }

  function renderStudyTopbar() {
    const st = state.study;
    const undoBtn = st.lastUndo
      ? `<button class="btn btn-soft btn-sm" id="undo-study-btn" title="撤回上一题 (${escapeHtml(formatKeyLabel(state.hotkeys.undo))})">↩️ 撤回</button>`
      : "";
    const hkBtn = `<button class="btn btn-secondary btn-sm desktop-only-btn" id="open-hotkey-btn" title="设置电脑端快捷键">⌨️ 快捷键</button>`;
    setTopbar(
      st.deckName,
      `${undoBtn}${hkBtn}<button class="btn btn-secondary btn-sm" id="exit-study-btn">返回</button>`
    );
    $("#exit-study-btn")?.addEventListener("click", () => switchTab("home"));
    $("#undo-study-btn")?.addEventListener("click", () => undoLastAction());
    $("#open-hotkey-btn")?.addEventListener("click", () => openHotkeyModal());
  }

  function openHotkeyModal(onSaved) {
    state.recordingHotkey = null;
    const modal = document.createElement("div");
    modal.className = "plan-modal-backdrop";

    const renderBody = () => {
      const hk = state.hotkeys;
      modal.innerHTML = `
        <div class="plan-modal" style="max-width:440px;">
          <h3 style="margin:0 0 6px;">⌨️ 电脑端学习快捷键</h3>
          <div class="muted" style="margin-bottom:12px;">点击右侧按键框后，直接按下键盘任意键即可绑定（按 Esc 取消录入）。</div>
          <div class="hotkey-list">
            ${HOTKEY_META.map((m) => {
              const isRec = state.recordingHotkey === m.key;
              const val = hk[m.key];
              return `
                <div class="hotkey-row">
                  <span class="hotkey-name">${escapeHtml(m.label)}</span>
                  <button type="button" class="hotkey-btn ${isRec ? "recording" : ""}" data-hk-action="${m.key}">
                    ${isRec ? "请按键..." : escapeHtml(formatKeyLabel(val))}
                  </button>
                </div>
              `;
            }).join("")}
          </div>
          <div style="display:flex;gap:8px;margin-top:14px;">
            <button type="button" class="btn btn-secondary" id="hk-reset-btn" style="flex:1;">恢复默认</button>
            <button type="button" class="btn btn-primary" id="hk-close-btn" style="flex:1;">完成</button>
          </div>
        </div>
      `;

      modal.querySelectorAll("[data-hk-action]").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.recordingHotkey = btn.dataset.hkAction;
          renderBody();
        });
      });
      modal.querySelector("#hk-reset-btn")?.addEventListener("click", () => {
        saveHotkeys(DEFAULT_HOTKEYS);
        state.recordingHotkey = null;
        showToast("已恢复默认快捷键");
        renderBody();
        if (state.tab === "study") renderStudyView();
        if (typeof onSaved === "function") onSaved();
      });
      modal.querySelector("#hk-close-btn")?.addEventListener("click", () => {
        cleanup();
      });
    };

    const onKeyCapture = (e) => {
      if (!state.recordingHotkey) return;
      e.preventDefault();
      e.stopPropagation();
      if (e.key === "Escape") {
        state.recordingHotkey = null;
        renderBody();
        return;
      }
      if (["Shift", "Control", "Alt", "Meta", "CapsLock", "Tab"].includes(e.key)) return;
      const newKey = normalizeKeyEvent(e);
      if (!newKey) return;
      const targetAction = state.recordingHotkey;
      const next = { ...state.hotkeys };
      const prevKey = next[targetAction];
      // Swap if another action already uses newKey
      for (const m of HOTKEY_META) {
        if (m.key !== targetAction && next[m.key] === newKey) {
          next[m.key] = prevKey;
        }
      }
      next[targetAction] = newKey;
      saveHotkeys(next);
      state.recordingHotkey = null;
      showToast(`已绑定：${formatKeyLabel(newKey)}`);
      renderBody();
      if (state.tab === "study") {
        renderStudyTopbar();
        renderStudyView();
      }
      if (typeof onSaved === "function") onSaved();
    };

    const cleanup = () => {
      state.recordingHotkey = null;
      document.removeEventListener("keydown", onKeyCapture, true);
      modal.remove();
    };

    document.addEventListener("keydown", onKeyCapture, true);
    modal.addEventListener("click", (e) => {
      if (e.target === modal) cleanup();
    });
    document.body.appendChild(modal);
    renderBody();
  }

  async function undoLastAction() {
    const st = state.study;
    if (!st.lastUndo) return;
    const u = st.lastUndo;
    st.lastUndo = null;
    try {
      const res = await api("/api/study/undo", {
        method: "POST",
        body: JSON.stringify(u),
      });
      st.status = "card";
      st.card = res.card;
      st.revealed = false;
      st.showExampleHint = false;
      st.spellHintLen = 0;
      st.spellResultHtml = "";
      st.vocabChoicePicked = null;
      st.selectedChoices = new Set();
      st.choiceSubmitted = false;
      st.revealedClozes = new Set();
      st.checkedAnatPoints = new Set();
      st.polMasked = false;
      if (st.card && st.card.subject === "vocab") {
        st.vocabChoices = buildVocabChoices(st.card);
      }
      renderStudyTopbar();
      renderStudyView();
      showToast("已撤回上一题");
    } catch (err) {
      showToast(err.message);
    }
  }

  async function startStudyDeck(deck, mode = "plan", strategy = "mix") {
    if (!deck) return;
    state.study = {
      deckId: deck.id,
      deckName: deck.name,
      mode,
      strategy,
      step: 0,
      allowExtraNew: false,
      earlyShort: false,
      status: "loading",
      reason: null,
      card: null,
      stats: null,
      revealed: false,
      vocabMode: "recall",
      showExampleHint: false,
      spellHintLen: 0,
      spellResultHtml: "",
      vocabChoices: [],
      vocabChoicePicked: null,
      selectedChoices: new Set(),
      choiceSubmitted: false,
      revealedClozes: new Set(),
      checkedAnatPoints: new Set(),
      polMasked: false,
      sessionReviewed: 0,
      lastCardId: null,
      lastUndo: null,
    };
    switchTab("study");
    renderStudyTopbar();
    await fetchNextStudyCard();
  }

  async function fetchNextStudyCard() {
    stopStudyClock();
    const st = state.study;
    renderStudyTopbar();
    $("#view-study").innerHTML = `<div class="card muted">正在按 NeuroMem 神经记忆模型计算下一张卡片...</div>`;
    const params = new URLSearchParams({
      deck_id: String(st.deckId),
      mode: st.mode,
      strategy: st.strategy,
      step: String(st.step),
      allow_extra_new: String(st.allowExtraNew),
      early_short: String(st.earlyShort),
    });
    if (st.lastCardId) params.set("exclude_id", String(st.lastCardId));
    if (Array.isArray(st.recentIds) && st.recentIds.length) {
      params.set("recent_ids", st.recentIds.slice(-5).join(","));
    }
    st.earlyShort = false;

    try {
      const data = await api(`/api/study/next?${params.toString()}`);
      st.status = data.status;
      st.reason = data.reason;
      st.card = data.card;
      st.cardShownAt = data.card ? performance.now() : 0;
      st.stats = data.stats;
      st.revealed = false;
      st.showExampleHint = false;
      st.spellHintLen = 0;
      st.spellResultHtml = "";
      st.vocabChoicePicked = null;
      st.selectedChoices = new Set();
      st.choiceSubmitted = false;
      st.revealedClozes = new Set();
      st.checkedAnatPoints = new Set();
      st.polMasked = false;
      if (st.card && st.card.subject === "vocab") {
        st.vocabChoices = buildVocabChoices(st.card);
        if (state.autoSpeak && st.vocabMode !== "spell") {
          speakWord(st.card.front, "en-US");
        }
      }
      renderStudyView();
    } catch (err) {
      $("#view-study").innerHTML = `<div class="card error-text">${escapeHtml(err.message)}</div>`;
    }
  }

  function startLiveCountdown(dueIso, onExpired) {
    stopStudyClock();
    if (!dueIso) return;
    const dueMs = Date.parse(dueIso);
    if (Number.isNaN(dueMs)) return;

    const tick = () => {
      const remSec = Math.max(0, Math.ceil((dueMs - Date.now()) / 1000));
      const chip = $("#live-short-countdown");
      const big = $("#wait-clock-big");
      if (chip) {
        if (remSec <= 0) {
          chip.classList.add("ready");
          chip.textContent = "⏰ 5/30分巩固已到点，下题立即插入！";
        } else {
          chip.classList.remove("ready");
          chip.textContent = `⏱ 下波巩固 ${formatCountdown(remSec)}`;
        }
      }
      if (big) {
        big.textContent = formatCountdown(remSec);
      }
      if (remSec <= 0) {
        stopStudyClock();
        if (onExpired) onExpired();
      }
    };
    tick();
    clockTimer = setInterval(tick, 1000);
  }

  function renderStudyView() {
    const el = $("#view-study");
    const st = state.study;
    const stats = st.stats || {};

    const shortChip =
      stats.due_short > 0
        ? `<span class="countdown-chip ready">⏰ ${stats.due_short}词到点巩固中</span>`
        : stats.next_short_due_at
          ? `<span class="countdown-chip" id="live-short-countdown">⏱ 计算中...</span>`
          : `<span class="muted">暂无短期等待</span>`;

    const dailyLim = Math.max(1, stats.daily_new_limit || 20);
    const dailyPct = Math.min(100, Math.round(((stats.today_new_done || 0) / dailyLim) * 100));

    const clockBarHtml = `
      <div class="live-clock-bar" style="flex-direction:column;align-items:stretch;">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <div>
            今日新词 <b>${stats.today_new_done || 0}/${stats.daily_new_limit || 20}</b> ·
            长期到期 <b>${stats.due_review || 0}</b>
          </div>
          ${shortChip}
        </div>
        <div class="mini-progress-track"><div class="mini-progress-fill" style="width:${dailyPct}%"></div></div>
      </div>
      ${st.mode === "plan" ? `
        <div class="pill-tabs" style="margin-bottom:10px;">
          <button class="pill-tab ${st.strategy === "mix" ? "active" : ""}" data-strat="mix">科学混排 3:1</button>
          <button class="pill-tab ${st.strategy === "review_only" ? "active" : ""}" data-strat="review_only">只清旧词</button>
          <button class="pill-tab ${st.strategy === "today_recap" ? "active" : ""}" data-strat="today_recap">🌙 今日速览 (${stats.today_recap_count || 0})</button>
          <button class="pill-tab ${st.strategy === "leech" ? "active" : ""}" data-strat="leech">🔥 顽固词 (${stats.leech_count || 0})</button>
        </div>
      ` : ""}
    `;

    const bindStrategyTabs = () => {
      el.querySelectorAll("[data-strat]").forEach((b) => {
        b.addEventListener("click", () => {
          st.strategy = b.dataset.strat;
          st.step = 0;
          st.lastCardId = null;
          fetchNextStudyCard();
        });
      });
    };

    if (st.status === "waiting") {
      el.innerHTML = `
        ${clockBarHtml}
        <div class="card" style="text-align:center;padding:30px 20px;">
          <div style="font-size:38px;">⏳</div>
          <h2 style="margin:6px 0 4px;">等待 NeuroMem 短期巩固节点到点</h2>
          <p class="muted" style="margin:0;">共有 <b>${stats.waiting_short || 0}</b> 个刚学过的词正在等待 5分钟 / 30分钟 巩固，时间一到会自动弹出！</p>
          <div id="wait-clock-big" class="wait-clock">--:--</div>
          <div style="display:flex;flex-direction:column;gap:10px;margin-top:16px;">
            <button class="btn btn-primary" id="btn-early-short">不等了，提前巩固这一批</button>
            <button class="btn btn-soft" id="btn-wait-reading">📰 把今日单词变成一篇阅读</button>
            ${stats.unlearned > 0 ? `<button class="btn btn-soft" id="btn-extra-new">今日加练新词（不限制每日上限）</button>` : ""}
            <button class="btn btn-secondary" id="btn-wait-home">先回首页休息</button>
          </div>
        </div>
      `;
      bindStrategyTabs();
      $("#btn-wait-reading")?.addEventListener("click", () => switchTab("reading"));
      $("#btn-early-short").addEventListener("click", () => {
        st.earlyShort = true;
        fetchNextStudyCard();
      });
      $("#btn-extra-new")?.addEventListener("click", () => {
        st.allowExtraNew = true;
        fetchNextStudyCard();
      });
      $("#btn-wait-home").addEventListener("click", () => switchTab("home"));
      startLiveCountdown(stats.next_short_due_at, () => fetchNextStudyCard());
      return;
    }

    if (st.status === "done" || !st.card) {
      const isEmptyDeck = (stats.total || 0) === 0;
      el.innerHTML = `
        ${clockBarHtml}
        <div class="card" style="text-align:center;padding:34px 20px;">
          <div style="font-size:44px;margin-bottom:8px;">${isEmptyDeck ? "📭" : "🎉"}</div>
          <h2 style="margin:0 0 8px;">${isEmptyDeck ? "当前模块暂无卡片" : "当前队列已全部完成！"}</h2>
          <p class="muted">${isEmptyDeck ? "这个模块还没有导入学习资料，去「题库」里录入或批量导入吧。" : "本模块今日新词与到期 NeuroMem 复习均已完成，明天系统会按动态遗忘曲线继续推送。"}</p>
          <div style="display:flex;flex-direction:column;gap:10px;margin-top:20px;">
            <button class="btn btn-primary" id="study-done-home">返回首页</button>
            ${!isEmptyDeck ? `<button class="btn btn-soft" id="study-done-reading">📰 把今日单词变成一篇阅读</button>` : ""}
            ${isEmptyDeck ? `<button class="btn btn-soft" id="study-go-bank">去题库导入资料</button>` : ""}
            ${!isEmptyDeck && stats.unlearned > 0 ? `<button class="btn btn-soft" id="study-extra-new">继续多学新词</button>` : ""}
            ${!isEmptyDeck ? `<button class="btn btn-secondary" id="study-free-all">自由浏览全模块</button>` : ""}
          </div>
        </div>
      `;
      bindStrategyTabs();
      $("#study-done-home").addEventListener("click", () => switchTab("home"));
      $("#study-done-reading")?.addEventListener("click", () => switchTab("reading"));
      $("#study-go-bank")?.addEventListener("click", () => switchTab("bank"));
      $("#study-extra-new")?.addEventListener("click", () => {
        st.allowExtraNew = true;
        st.mode = "plan";
        fetchNextStudyCard();
      });
      $("#study-free-all")?.addEventListener("click", () => {
        st.mode = "all";
        fetchNextStudyCard();
      });
      return;
    }

    const card = st.card;
    const intervals = card.ebbinghaus_preview || { 1: "5分钟", 2: "30分钟", 3: "12小时", 4: "1天" };
    const extra = card.extra || {};

    let reasonBadge = "";
    if (st.reason === "due_short") {
      reasonBadge = `<span class="badge badge-red">⏰ 5/30分钟巩固到点</span>`;
    } else if (st.reason === "due_review") {
      reasonBadge = `<span class="badge badge-amber">🔁 长期曲线到期复习</span>`;
    } else if (st.reason === "new") {
      reasonBadge = `<span class="badge badge-blue">✨ 今日计划新词</span>`;
    } else if (st.reason === "today_recap") {
      reasonBadge = `<span class="badge badge-purple">🌙 今日速览回顾</span>`;
    } else if (st.reason === "leech") {
      reasonBadge = `<span class="badge badge-red">🔥 顽固词抢救</span>`;
    }

    let bodyHtml = "";

    if (card.subject === "vocab") {
      const modeBar = `
        <div class="mode-bar" style="justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;">
          <div style="display:flex;gap:6px;">
            <button class="mode-btn ${st.vocabMode === "recall" ? "active" : ""}" data-vmode="recall">回忆模式</button>
            <button class="mode-btn ${st.vocabMode === "choice" ? "active" : ""}" data-vmode="choice">看英选义</button>
            <button class="mode-btn ${st.vocabMode === "spell" ? "active" : ""}" data-vmode="spell">拼写强化</button>
          </div>
          <span class="fluency-target">⚡ 目标 &lt; 2.4s 秒杀</span>
        </div>
        <div class="muted" style="font-size:11px;margin:4px 0 2px;text-align:right;">${escapeHtml(formatKeyLabel(state.hotkeys.reveal))} 查看意思 · ${escapeHtml(formatKeyLabel(state.hotkeys.rate1))}-${escapeHtml(formatKeyLabel(state.hotkeys.rate4))} 评分 · ${escapeHtml(formatKeyLabel(state.hotkeys.known))} 熟知 · ${escapeHtml(formatKeyLabel(state.hotkeys.speak))} 发音</div>
      `;

      if (st.vocabMode === "choice") {
        const opts = st.vocabChoices.length ? st.vocabChoices : buildVocabChoices(card);
        bodyHtml = `
          ${modeBar}
          <div class="word-front" style="padding:10px 0;">
            <p class="word-text">${escapeHtml(card.front)}</p>
            <div class="phonetic-row">
              ${extra.phonetic ? `<span class="phonetic">${escapeHtml(extra.phonetic)}</span>` : ""}
              <button class="btn btn-soft btn-sm" id="speak-us">🔊 美音</button>
            </div>
          </div>
          <div class="options-list" style="margin-top:10px;">
            ${opts.map((o, idx) => {
              let cls = "option-btn";
              if (st.vocabChoicePicked !== null) {
                if (o.correct) cls += " correct";
                else if (st.vocabChoicePicked === idx) cls += " wrong";
              }
              return `<button class="${cls}" data-vpick="${idx}" ${st.vocabChoicePicked !== null ? "disabled" : ""}>${escapeHtml(o.text)}</button>`;
            }).join("")}
          </div>
          ${st.vocabChoicePicked !== null ? `
            <div class="reveal-box">
              ${extra.example ? `<div class="detail-block"><b>例句：</b>${escapeHtml(extra.example)}<div class="muted">${escapeHtml(extra.example_cn || "")}</div></div>` : ""}
              ${extra.mnemonic ? `<div class="detail-block"><b>助记：</b>${escapeHtml(extra.mnemonic)}</div>` : ""}
            </div>
          ` : ""}
        `;
      } else if (st.vocabMode === "spell") {
        const cleanTarget = card.front.replace(/▲/g, "").trim();
        const hintPrefix = st.spellHintLen > 0 ? cleanTarget.slice(0, st.spellHintLen) : "";
        bodyHtml = `
          ${modeBar}
          <div class="word-front" style="padding:12px 0;">
            <div class="meaning-main" style="font-size:20px;">${escapeHtml(card.back)}</div>
            <div class="phonetic-row">
              <button class="btn btn-soft btn-sm" id="speak-us">🔊 听发音拼写</button>
              <button class="btn btn-secondary btn-sm" id="speak-uk">英音</button>
              <button class="btn btn-secondary btn-sm" id="spell-hint-btn">💡 提示首字母</button>
            </div>
            ${hintPrefix ? `<div class="muted" style="margin-top:8px;font-family:monospace;font-size:16px;">提示：<b>${escapeHtml(hintPrefix)}</b>${"_".repeat(Math.max(0, cleanTarget.length - st.spellHintLen))}</div>` : ""}
            <div class="spell-box">
              <input id="spell-input" type="text" placeholder="根据释义/发音输入单词 (回车核对)..." autocomplete="off" autocapitalize="none" spellcheck="false" />
              <button class="btn btn-primary btn-sm" id="check-spell-btn">核对</button>
            </div>
            <div id="spell-feedback" class="spell-feedback">${st.spellResultHtml || ""}</div>
          </div>
          ${st.revealed ? `
            <div class="reveal-box">
              <div class="meaning-main" style="color:var(--primary);">${escapeHtml(card.front)} <span class="phonetic">${escapeHtml(extra.phonetic || "")}</span></div>
              ${extra.mnemonic ? `<div class="detail-block"><b>助记：</b>${escapeHtml(extra.mnemonic)}</div>` : ""}
            </div>
          ` : `<button class="btn btn-secondary btn-block" id="reveal-btn" style="margin-top:12px;">直接看答案</button>`}
        `;
      } else {
        const needsDict = !extra.phonetic || !extra.example;
        bodyHtml = `
          ${modeBar}
          <div class="word-front" id="tap-flip-area" style="padding:12px 0;cursor:${st.revealed ? "default" : "pointer"};">
            <p class="word-text">${escapeHtml(card.front)}</p>
            <div class="phonetic-row">
              ${extra.phonetic ? `<span class="phonetic">${escapeHtml(extra.phonetic)}</span>` : ""}
              <button class="btn btn-soft btn-sm" id="speak-us">🔊 美音</button>
              <button class="btn btn-secondary btn-sm" id="speak-uk">英音</button>
              <button class="btn ${state.autoSpeak ? "btn-primary" : "btn-secondary"} btn-sm" id="toggle-autospeak" title="切卡自动发音">${state.autoSpeak ? "自动读✓" : "自动读"}</button>
              ${needsDict ? `<button class="btn btn-secondary btn-sm" id="dict-lookup-btn">📖 查音标/例句</button>` : ""}
              ${extra.example && !st.revealed ? `<button class="btn btn-secondary btn-sm" id="toggle-ex-hint">${st.showExampleHint ? "收起例句" : "💡 例句提示"}</button>` : ""}
            </div>
            ${st.showExampleHint && extra.example && !st.revealed ? `
              <div class="hint-example-box">${escapeHtml(extra.example)}</div>
            ` : ""}
          </div>
          ${st.revealed ? `
            <div class="reveal-box">
              <div class="meaning-main">${escapeHtml(card.back)}</div>
              ${extra.example ? `
                <div class="detail-block">
                  <div><b>例句：</b>${escapeHtml(extra.example)}</div>
                  ${extra.example_cn ? `<div class="muted" style="margin-top:4px;">${escapeHtml(extra.example_cn)}</div>` : ""}
                </div>` : ""}
              ${extra.mnemonic ? `<div class="detail-block"><b>助记：</b>${escapeHtml(extra.mnemonic)}</div>` : ""}
            </div>
          ` : `<button class="btn btn-primary btn-block" id="reveal-btn" style="margin-top:14px;">轻触单词或点此查看释义 <kbd class="kbd-hint">${escapeHtml(formatKeyLabel(state.hotkeys.reveal))}</kbd></button>`}
        `;
      }
    } else if (card.subject === "anatomy") {
      const points = Array.isArray(extra.points) ? extra.points : [];
      bodyHtml = `
        <div>
          ${extra.image_url ? `
            <div class="anatomy-plate">
              <img src="${escapeHtml(extra.image_url)}" class="anatomy-img" id="anatomy-zoom" alt="解剖图" />
              <div class="anatomy-caption">点击图谱可放大精查 · 关注方位与毗邻</div>
            </div>
          ` : ""}
          <div class="question-stem">${highlightAnatTerms(escapeHtml(card.front))}</div>
          ${extra.hints && !st.revealed ? `<div class="detail-block muted">💡 提示：${highlightAnatTerms(escapeHtml(extra.hints))}</div>` : ""}
        </div>
        ${st.revealed ? `
          <div class="reveal-box">
            <div class="meaning-main" style="font-size:16px;">${highlightAnatTerms(escapeHtml(card.back))}</div>
            ${points.length ? `
              <div class="detail-block">
                <b>核心要点自检：</b>
                <div class="anat-checklist">
                  ${points.map((p, idx) => {
                    const checked = st.checkedAnatPoints.has(idx);
                    return `
                      <label class="anat-check-item">
                        <input type="checkbox" data-anat-idx="${idx}" ${checked ? "checked" : ""} />
                        <span>${highlightAnatTerms(escapeHtml(p))}</span>
                      </label>
                    `;
                  }).join("")}
                </div>
              </div>` : ""}
          </div>
        ` : `<button class="btn btn-primary btn-block" id="reveal-btn" style="margin-top:16px;">显示答案与解析 <kbd class="kbd-hint">${escapeHtml(formatKeyLabel(state.hotkeys.reveal))}</kbd></button>`}
      `;
    } else if (card.subject === "politics") {
      const options = Array.isArray(extra.options) ? extra.options : [];
      const answers = new Set(Array.isArray(extra.answer) ? extra.answer : []);
      const isMulti = Boolean(extra.multi || answers.size > 1);
      const analysisHtml = extra.analysis
        ? (st.polMasked ? maskPoliticsTerms(escapeHtml(extra.analysis)) : escapeHtml(extra.analysis))
        : "";

      bodyHtml = `
        <div>
          <div class="question-stem">${escapeHtml(card.front)}</div>
          <div class="options-list">
            ${options.map((opt) => {
              const letter = opt.trim().charAt(0).toUpperCase();
              let cls = "option-btn";
              if (st.choiceSubmitted) {
                if (answers.has(letter)) cls += " correct";
                else if (st.selectedChoices.has(letter)) cls += " wrong";
              } else if (st.selectedChoices.has(letter)) {
                cls += " selected";
              }
              return `<button class="${cls}" data-choice="${escapeHtml(letter)}" ${st.choiceSubmitted ? "disabled" : ""}>${escapeHtml(opt)}</button>`;
            }).join("")}
          </div>
          ${!st.choiceSubmitted ? `
            <button class="btn btn-primary btn-block" id="submit-choice-btn" style="margin-top:14px;">
              提交答案 (${isMulti ? "多选" : "单选"})
            </button>
          ` : `
            <div class="reveal-box">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
                <div class="meaning-main" style="font-size:16px;">正确答案：${escapeHtml(Array.from(answers).join(""))}</div>
                ${extra.analysis ? `<button class="btn btn-soft btn-sm" id="toggle-pol-mask-btn">${st.polMasked ? "👁️ 恢复关键词" : "🫣 遮盖关键词自测"}</button>` : ""}
              </div>
              ${extra.analysis ? `<div class="detail-block" style="margin-top:8px;"><b>解析：</b>${analysisHtml}</div>` : ""}
            </div>
          `}
        </div>
      `;
    } else {
      const rawCloze = extra.cloze_text || card.back || "";
      let blankIdx = 0;
      const clozeHtml = formatPhysioArrows(
        escapeHtml(rawCloze).replace(/\{\{(.+?)\}\}/g, (_, ans) => {
          const idx = blankIdx++;
          const isOpen = st.revealed || st.revealedClozes.has(idx);
          return `<span class="cloze-blank ${isOpen ? "revealed" : ""}" data-cloze-idx="${idx}">${isOpen ? ans : "点击查看"}</span>`;
        })
      );

      bodyHtml = `
        <div>
          <div class="question-stem">${formatPhysioArrows(escapeHtml(card.front))}</div>
          <div class="cloze-body">${clozeHtml}</div>
          ${extra.key_values && st.revealed ? `<div class="detail-block"><b>重要数值/拓展：</b>${formatPhysioArrows(escapeHtml(extra.key_values))}</div>` : ""}
        </div>
        ${!st.revealed
          ? `<button class="btn btn-primary btn-block" id="reveal-btn" style="margin-top:16px;">全部显示</button>`
          : `<button class="btn btn-secondary btn-sm" id="reset-cloze-btn" style="margin-top:12px;">🔄 重置遮罩再背一遍</button>`}
      `;
    }

    const canRate =
      card.subject === "politics"
        ? st.choiceSubmitted
        : card.subject === "vocab" && st.vocabMode === "choice"
          ? st.vocabChoicePicked !== null
          : st.revealed;

    const neuroInfo = card.neuro || {};
    const subjMeta = SUBJECT_META.find((m) => m.key === card.subject);
    const mastheadLabel = neuroInfo.subject_label || subjMeta?.name || card.subject;
    const mastheadTag = neuroInfo.specialty_tag || SUBJECT_SPECIALTY[card.subject] || "";

    el.innerHTML = `
      ${clockBarHtml}
      <div class="study-card" data-subject="${escapeHtml(card.subject)}">
        <div>
          <div class="subject-masthead">
            <span>${escapeHtml(mastheadLabel)}</span>
            <span class="muted" style="font-size:11.5px;">${escapeHtml(mastheadTag)}</span>
          </div>
          <div class="study-meta" style="margin-bottom:6px;">
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
              ${reasonBadge}
              ${card.lapses >= 2 ? `<span class="badge badge-red">🔥 忘${card.lapses}次</span>` : ""}
              ${extra.must_spell ? `<span class="badge badge-purple">▲ 必拼</span>` : ""}
              ${renderRetentionBadge(card)}
            </div>
            <div style="display:flex;align-items:center;gap:6px;">
              ${card.subject === "vocab" ? `<button class="btn btn-secondary btn-sm" id="mark-known-btn" title="标记为熟知，以后所有词书都不再出现">✓ 熟知 <kbd class="kbd-hint">${escapeHtml(formatKeyLabel(state.hotkeys.known))}</kbd></button>` : ""}
              <button class="star-btn" id="toggle-star-btn" title="收藏/错题">${card.starred ? "⭐" : "☆"}</button>
            </div>
          </div>
          ${renderNeuroStrip(card)}
          ${bodyHtml}
        </div>
        ${canRate ? `
          <div class="rating-grid">
            <button class="rate-btn rate-1" data-rate="1">忘记 <kbd class="kbd-hint">${escapeHtml(formatKeyLabel(state.hotkeys.rate1))}</kbd><span class="sub">${intervals[1]}</span></button>
            <button class="rate-btn rate-2" data-rate="2">模糊 <kbd class="kbd-hint">${escapeHtml(formatKeyLabel(state.hotkeys.rate2))}</kbd><span class="sub">${intervals[2]}</span></button>
            <button class="rate-btn rate-3" data-rate="3">认识 <kbd class="kbd-hint">${escapeHtml(formatKeyLabel(state.hotkeys.rate3))}</kbd><span class="sub">${intervals[3]}</span></button>
            <button class="rate-btn rate-4" data-rate="4">太简单 <kbd class="kbd-hint">${escapeHtml(formatKeyLabel(state.hotkeys.rate4))}</kbd><span class="sub">${intervals[4]}</span></button>
          </div>
        ` : ""}
      </div>
    `;

    if (stats.due_short === 0 && stats.next_short_due_at) {
      startLiveCountdown(stats.next_short_due_at, null);
    }
    bindStrategyTabs();

    $("#mark-known-btn")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/study/known", {
          method: "POST",
          body: JSON.stringify({ card_id: card.id, is_known: true }),
        });
        st.lastUndo = { card_id: card.id, prev: res.prev_snapshot, log_id: null };
        showToast("已标记熟知，后续词书也将自动跳过");
        st.lastCardId = card.id;
        await fetchNextStudyCard();
      } catch (err) {
        showToast(err.message);
      }
    });

    $("#tap-flip-area")?.addEventListener("click", (e) => {
      if (st.revealed) return;
      if (e.target.closest("button")) return;
      st.revealed = true;
      renderStudyView();
    });

    $("#toggle-autospeak")?.addEventListener("click", () => {
      state.autoSpeak = !state.autoSpeak;
      localStorage.setItem("medstudy_autospeak", String(state.autoSpeak));
      showToast(state.autoSpeak ? "已开启自动发音" : "已关闭自动发音");
      if (state.autoSpeak) speakWord(card.front, "en-US");
      renderStudyView();
    });

    $("#dict-lookup-btn")?.addEventListener("click", async () => {
      const btn = $("#dict-lookup-btn");
      if (btn) btn.textContent = "查询中...";
      try {
        const res = await api(`/api/dict/${card.id}`);
        if (res.phonetic || res.example) {
          card.extra = card.extra || {};
          if (res.phonetic) card.extra.phonetic = res.phonetic;
          if (res.example) card.extra.example = res.example;
          showToast("已获取并缓存音标/例句");
          renderStudyView();
        } else {
          showToast("词典暂未收录该词条");
          if (btn) btn.textContent = "📖 未收录";
        }
      } catch (err) {
        showToast(err.message);
      }
    });

    $("#spell-hint-btn")?.addEventListener("click", () => {
      const cleanTarget = card.front.replace(/▲/g, "").trim();
      st.spellHintLen = Math.min(cleanTarget.length, st.spellHintLen + 1);
      renderStudyView();
      $("#spell-input")?.focus();
    });

    $("#toggle-star-btn")?.addEventListener("click", async () => {
      try {
        const res = await api(`/api/cards/${card.id}`, {
          method: "PUT",
          body: JSON.stringify({ starred: !card.starred }),
        });
        card.starred = res.card.starred;
        renderStudyView();
      } catch (err) {
        showToast(err.message);
      }
    });

    el.querySelectorAll("[data-vmode]").forEach((b) => {
      b.addEventListener("click", () => {
        st.vocabMode = b.dataset.vmode;
        st.revealed = false;
        st.vocabChoicePicked = null;
        renderStudyView();
        if (st.vocabMode === "spell") $("#spell-input")?.focus();
      });
    });

    el.querySelectorAll("[data-vpick]").forEach((b) => {
      b.addEventListener("click", () => {
        const idx = Number(b.dataset.vpick);
        st.vocabChoicePicked = idx;
        st.revealed = true;
        const picked = st.vocabChoices[idx];
        if (picked && !picked.correct) {
          showToast("选错了，建议点「忘记」5分钟后真实重测");
        }
        renderStudyView();
      });
    });

    $("#toggle-ex-hint")?.addEventListener("click", () => {
      st.showExampleHint = !st.showExampleHint;
      renderStudyView();
    });

    $("#reveal-btn")?.addEventListener("click", () => {
      st.revealed = true;
      renderStudyView();
    });

    $("#speak-us")?.addEventListener("click", () => speakWord(card.front, "en-US"));
    $("#speak-uk")?.addEventListener("click", () => speakWord(card.front, "en-GB"));

    const runSpellCheck = () => {
      const val = ($("#spell-input")?.value || "").trim();
      const cleanTarget = card.front.replace(/▲/g, "").trim();
      if (!val) return;
      const valLow = val.toLowerCase();
      const targetLow = cleanTarget.toLowerCase();
      st.revealed = true;
      if (valLow === targetLow) {
        st.spellResultHtml = `<span style="color:var(--green);">✓ 拼写完全正确！</span>`;
      } else {
        const maxLen = Math.max(val.length, cleanTarget.length);
        let diffHtml = `<div class="spell-diff">`;
        for (let i = 0; i < maxLen; i++) {
          const ch = cleanTarget[i] || "";
          const uch = val[i] || "";
          if (ch && uch.toLowerCase() === ch.toLowerCase()) {
            diffHtml += `<span class="spell-ch-ok">${escapeHtml(ch)}</span>`;
          } else {
            diffHtml += `<span class="spell-ch-err">${escapeHtml(ch || uch)}</span>`;
          }
        }
        diffHtml += `</div>`;
        st.spellResultHtml = `<span style="color:var(--red);">✗ 你的拼写：${escapeHtml(val)}</span>${diffHtml}`;
      }
      renderStudyView();
    };

    $("#check-spell-btn")?.addEventListener("click", runSpellCheck);
    $("#spell-input")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        runSpellCheck();
      }
    });

    $("#anatomy-zoom")?.addEventListener("click", () => {
      $("#img-modal-src").src = extra.image_url;
      $("#img-modal").classList.remove("hidden");
    });

    el.querySelectorAll("[data-choice]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const letter = btn.dataset.choice;
        const answers = Array.isArray(extra.answer) ? extra.answer : [];
        const isMulti = Boolean(extra.multi || answers.length > 1);
        if (!isMulti) {
          st.selectedChoices = new Set([letter]);
        } else {
          if (st.selectedChoices.has(letter)) st.selectedChoices.delete(letter);
          else st.selectedChoices.add(letter);
        }
        renderStudyView();
      });
    });

    $("#submit-choice-btn")?.addEventListener("click", async () => {
      if (st.selectedChoices.size === 0) {
        showToast("请先选择选项");
        return;
      }
      st.choiceSubmitted = true;
      const ans = new Set(Array.isArray(extra.answer) ? extra.answer : []);
      const isRight =
        st.selectedChoices.size === ans.size &&
        Array.from(st.selectedChoices).every((x) => ans.has(x));
      if (!isRight && !card.starred) {
        card.starred = true;
        try {
          await api(`/api/cards/${card.id}`, { method: "PUT", body: JSON.stringify({ starred: true }) });
          showToast("答错了，已自动加入错题");
        } catch (_) {}
      }
      renderStudyView();
    });

    el.querySelectorAll("[data-cloze-idx]").forEach((span) => {
      span.addEventListener("click", () => {
        st.revealedClozes.add(Number(span.dataset.clozeIdx));
        renderStudyView();
      });
    });

    $("#reset-cloze-btn")?.addEventListener("click", () => {
      st.revealed = false;
      st.revealedClozes = new Set();
      renderStudyView();
    });

    el.querySelectorAll("[data-anat-idx]").forEach((cb) => {
      cb.addEventListener("change", () => {
        const idx = Number(cb.dataset.anatIdx);
        if (cb.checked) st.checkedAnatPoints.add(idx);
        else st.checkedAnatPoints.delete(idx);
      });
    });

    $("#toggle-pol-mask-btn")?.addEventListener("click", () => {
      st.polMasked = !st.polMasked;
      renderStudyView();
    });

    el.querySelectorAll(".pol-mask").forEach((span) => {
      span.addEventListener("click", () => {
        span.classList.toggle("revealed");
      });
    });

    el.querySelectorAll("[data-rate]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const rating = Number(btn.dataset.rate);
        const rtMs = st.cardShownAt ? Math.max(300, Math.min(30000, Math.round(performance.now() - st.cardShownAt))) : null;
        try {
          const res = await api("/api/study/review", {
            method: "POST",
            body: JSON.stringify({
              card_id: card.id,
              rating,
              starred: card.starred,
              response_time_ms: rtMs,
              session_step: st.sessionReviewed || 0,
            }),
          });
          st.lastUndo = { card_id: card.id, prev: res.prev_snapshot, log_id: res.log_id };
          st.sessionReviewed += 1;
          st.step += 1;
          st.lastCardId = card.id;
          if (!Array.isArray(st.recentIds)) st.recentIds = [];
          st.recentIds.push(card.id);
          if (st.recentIds.length > 5) st.recentIds = st.recentIds.slice(-5);
          const neuroExtra = res.stability ? ` · 稳定度 ${res.stability}天${res.fluency_tag ? ` · ${res.fluency_tag}` : ""}` : `（${res.stage_label}）`;
          if (res.auto_calibrated) {
            showToast("🧠 NeuroMem 已根据你的最新记录完成大脑参数微调");
          } else {
            showToast(`已排入 ${res.interval_label}后${neuroExtra}`);
          }
          await fetchNextStudyCard();
        } catch (err) {
          showToast(err.message);
        }
      });
    });
  }

  // ---------------- BANK & IMPORT ----------------
  async function renderBank() {
    setTopbar(
      "题库与词书",
      `<button class="btn btn-primary btn-sm" id="bank-add-btn">+ 录入</button>`
    );
    $("#bank-add-btn").addEventListener("click", () => {
      state.bank.subView = state.bank.subView === "add" ? "list" : "add";
      renderBank();
    });

    try {
      const dRes = await api("/api/decks");
      state.bank.decks = dRes.decks || [];
    } catch (_) {}

    const el = $("#view-bank");
    const subTabs = `
      <div class="pill-tabs">
        <button class="pill-tab ${state.bank.subView === "list" ? "active" : ""}" data-bview="list">浏览题库</button>
        <button class="pill-tab ${state.bank.subView === "add" ? "active" : ""}" data-bview="add">单条录入</button>
        <button class="pill-tab ${state.bank.subView === "import" ? "active" : ""}" data-bview="import">批量导入</button>
      </div>
    `;

    const deckOptionsHtml = (subj) =>
      state.bank.decks
        .filter((d) => !subj || subj === "all" || d.subject === subj)
        .map((d) => `<option value="${d.id}">${escapeHtml(d.name)} (${d.card_count})</option>`)
        .join("");

    if (state.bank.subView === "add") {
      el.innerHTML = `${subTabs}
        <div class="card">
          <div class="form-group">
            <label>科目</label>
            <select id="add-subject">
              <option value="vocab">英语单词</option>
              <option value="anatomy">解剖学</option>
              <option value="politics">政治</option>
              <option value="physiology">生理学</option>
            </select>
          </div>
          <div class="form-group">
            <label>所属独立词书 / 模块</label>
            <select id="add-deck">${deckOptionsHtml("vocab")}</select>
          </div>
          <div class="form-group">
            <label>分类 / 章节</label>
            <input id="add-category" placeholder="如：运动系统 / 马原 / 考研核心" />
          </div>
          <div class="form-group">
            <label>正面（单词 / 问题 / 题干）</label>
            <textarea id="add-front" rows="2" placeholder="输入单词或题目..."></textarea>
          </div>
          <div class="form-group">
            <label>背面（释义 / 答案 / 结论）</label>
            <textarea id="add-back" rows="3" placeholder="输入释义或答案..."></textarea>
          </div>
          <div id="add-extra-fields"></div>
          <button class="btn btn-primary btn-block" id="save-new-card">保存卡片</button>
        </div>
      `;
      bindBankSubTabs(el);
      const subjSel = $("#add-subject");
      const deckSel = $("#add-deck");
      const renderExtra = () => {
        const s = subjSel.value;
        deckSel.innerHTML = deckOptionsHtml(s);
        const box = $("#add-extra-fields");
        if (s === "vocab") {
          box.innerHTML = `
            <div class="form-group"><label>音标</label><input id="extra-phonetic" placeholder="/.../" /></div>
            <div class="form-group"><label>例句</label><input id="extra-example" placeholder="English example sentence" /></div>
            <div class="form-group"><label>助记</label><input id="extra-mnemonic" placeholder="词根词缀或记忆口诀" /></div>
          `;
        } else if (s === "anatomy") {
          box.innerHTML = `
            <div class="form-group">
              <label>上传解剖图片（可选，手机可直接拍照或选图）</label>
              <input id="anatomy-file" type="file" accept="image/*" />
              <div id="upload-status" class="muted" style="margin-top:4px;">${state.bank.uploadedImageUrl ? "已上传图片 ✓" : ""}</div>
            </div>
            <div class="form-group"><label>提示</label><input id="extra-hints" placeholder="考前提示或口诀" /></div>
          `;
          $("#anatomy-file")?.addEventListener("change", async (e) => {
            const file = e.target.files?.[0];
            if (!file) return;
            const fd = new FormData();
            fd.append("file", file);
            $("#upload-status").textContent = "正在上传图片...";
            try {
              const res = await api("/api/uploads", { method: "POST", body: fd });
              state.bank.uploadedImageUrl = res.url;
              $("#upload-status").textContent = "图片上传成功 ✓";
            } catch (err) {
              $("#upload-status").textContent = err.message;
            }
          });
        } else if (s === "politics") {
          box.innerHTML = `
            <div class="form-group"><label>选项（每行一个，如 A. 内容）</label><textarea id="extra-options" rows="4" placeholder="A. 选项一&#10;B. 选项二&#10;C. 选项三&#10;D. 选项四"></textarea></div>
            <div class="form-group"><label>正确答案字母（如 C 或 ABD）</label><input id="extra-answer" placeholder="C" /></div>
            <div class="form-group"><label>解析</label><textarea id="extra-analysis" rows="2"></textarea></div>
          `;
        } else {
          box.innerHTML = `
            <div class="form-group"><label>挖空文本（用 {{答案}} 标记挖空处）</label><textarea id="extra-cloze" rows="3" placeholder="动作电位去极化主要由 {{Na+快速内流}} 所致。"></textarea></div>
            <div class="form-group"><label>关键数值/拓展</label><input id="extra-keyvalues" placeholder="静息电位约 -70mV" /></div>
          `;
        }
      };
      subjSel.addEventListener("change", renderExtra);
      renderExtra();

      $("#save-new-card").addEventListener("click", async () => {
        const s = subjSel.value;
        const deck_id = Number(deckSel.value) || null;
        const front = $("#add-front").value.trim();
        const back = $("#add-back").value.trim();
        if (!front) {
          showToast("请填写正面内容");
          return;
        }
        const extra = {};
        if (s === "vocab") {
          if ($("#extra-phonetic").value.trim()) extra.phonetic = $("#extra-phonetic").value.trim();
          if ($("#extra-example").value.trim()) extra.example = $("#extra-example").value.trim();
          if ($("#extra-mnemonic").value.trim()) extra.mnemonic = $("#extra-mnemonic").value.trim();
        } else if (s === "anatomy") {
          if (state.bank.uploadedImageUrl) extra.image_url = state.bank.uploadedImageUrl;
          if ($("#extra-hints").value.trim()) extra.hints = $("#extra-hints").value.trim();
        } else if (s === "politics") {
          const opts = $("#extra-options").value.split("\n").map((x) => x.trim()).filter(Boolean);
          const ans = $("#extra-answer").value.toUpperCase().replace(/[^A-Z]/g, "").split("");
          extra.options = opts;
          extra.answer = ans;
          extra.multi = ans.length > 1;
          extra.analysis = $("#extra-analysis").value.trim();
        } else {
          extra.cloze_text = $("#extra-cloze").value.trim();
          extra.key_values = $("#extra-keyvalues").value.trim();
        }

        try {
          await api("/api/cards", {
            method: "POST",
            body: JSON.stringify({
              subject: s,
              deck_id,
              category: $("#add-category").value.trim(),
              front,
              back,
              extra,
            }),
          });
          state.bank.uploadedImageUrl = "";
          showToast("已添加到独立模块");
          state.bank.subView = "list";
          renderBank();
        } catch (err) {
          showToast(err.message);
        }
      });
      return;
    }

    if (state.bank.subView === "import") {
      el.innerHTML = `${subTabs}
        <div class="card">
          <div class="form-group">
            <label>目标科目</label>
            <select id="imp-subject">
              <option value="vocab">英语单词</option>
              <option value="anatomy">解剖学</option>
              <option value="politics">政治</option>
              <option value="physiology">生理学</option>
            </select>
          </div>
          <div class="form-group">
            <label>新建独立词书/模块名称（留空则导入所选现有模块）</label>
            <input id="imp-new-deck" placeholder="例如：考研大纲 4000 词 / 专升本高频词汇" />
          </div>
          <div class="form-group">
            <label>或选择现有模块</label>
            <select id="imp-deck">${deckOptionsHtml("vocab")}</select>
          </div>
          <div class="form-group">
            <label>导入格式</label>
            <select id="imp-format">
              <option value="csv">CSV 文本（首行表头: front,back,category,phonetic,example,mnemonic）</option>
              <option value="json">JSON 数组（支持全部字段与选项）</option>
            </select>
          </div>
          <div class="form-group">
            <label>粘贴数据</label>
            <textarea id="imp-text" rows="8" placeholder="front,back,category,phonetic,mnemonic&#10;hypertension,n. 高血压,医学词汇,/ˌhaɪpəˈtenʃn/,hyper(高)+tension(压力)"></textarea>
          </div>
          <button class="btn btn-primary btn-block" id="imp-submit-btn">开始批量导入</button>
        </div>
      `;
      bindBankSubTabs(el);
      $("#imp-subject").addEventListener("change", () => {
        $("#imp-deck").innerHTML = deckOptionsHtml($("#imp-subject").value);
      });
      $("#imp-submit-btn").addEventListener("click", async () => {
        const subject = $("#imp-subject").value;
        const new_deck_name = $("#imp-new-deck").value.trim() || null;
        const deck_id = new_deck_name ? null : (Number($("#imp-deck").value) || null);
        const format = $("#imp-format").value;
        const text = $("#imp-text").value.trim();
        if (!text) {
          showToast("请粘贴要导入的内容");
          return;
        }
        try {
          const payload =
            format === "csv"
              ? { subject, deck_id, new_deck_name, format: "csv", csv_text: text }
              : { subject, deck_id, new_deck_name, format: "json", cards: JSON.parse(text) };
          const res = await api("/api/cards/import", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          showToast(`成功导入 ${res.imported} 条卡片`);
          state.bank.subView = "list";
          renderBank();
        } catch (err) {
          showToast(err.message);
        }
      });
      return;
    }

    el.innerHTML = `${subTabs}
      <div class="card" style="padding:12px 14px;margin-bottom:12px;">
        <div style="display:flex;gap:8px;align-items:center;">
          <select id="bank-deck-filter" style="flex:1;">
            <option value="all">全部词书 / 模块</option>
            ${deckOptionsHtml("all")}
          </select>
          <button class="btn btn-soft btn-sm" id="new-deck-btn" style="white-space:nowrap;">+ 新建模块</button>
        </div>
      </div>
      <div style="display:flex;gap:8px;margin-bottom:12px;">
        <input id="bank-search" type="search" placeholder="搜索单词、题干或分类..." value="${escapeHtml(state.bank.query)}" />
        <button class="btn ${state.bank.starredOnly ? "btn-primary" : "btn-secondary"} btn-sm" id="bank-star-filter" style="white-space:nowrap;">⭐ 收藏</button>
      </div>
      <div id="bank-list-box"><div class="card muted">加载中...</div></div>
    `;
    bindBankSubTabs(el);

    $("#bank-deck-filter").value = String(state.bank.deckId);
    $("#bank-deck-filter").addEventListener("change", (e) => {
      state.bank.deckId = e.target.value;
      fetchBankList();
    });
    $("#new-deck-btn").addEventListener("click", async () => {
      const name = prompt("输入新词书 / 模块名称（如：考研核心4000词）：");
      if (!name || !name.trim()) return;
      const subj = prompt("所属科目代码（vocab=单词 / anatomy=解剖 / politics=政治 / physiology=生理）：", "vocab");
      if (!subj) return;
      try {
        await api("/api/decks", {
          method: "POST",
          body: JSON.stringify({ subject: subj.trim(), name: name.trim() }),
        });
        showToast("已创建独立模块");
        renderBank();
      } catch (err) {
        showToast(err.message);
      }
    });
    $("#bank-star-filter").addEventListener("click", () => {
      state.bank.starredOnly = !state.bank.starredOnly;
      renderBank();
    });
    $("#bank-search").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        state.bank.query = e.target.value;
        fetchBankList();
      }
    });
    fetchBankList();
  }

  function bindBankSubTabs(el) {
    el.querySelectorAll("[data-bview]").forEach((b) => {
      b.addEventListener("click", () => {
        state.bank.subView = b.dataset.bview;
        renderBank();
      });
    });
  }

  async function fetchBankList() {
    const box = $("#bank-list-box");
    const params = new URLSearchParams();
    if (state.bank.deckId !== "all") params.set("deck_id", String(state.bank.deckId));
    if (state.bank.starredOnly) params.set("starred", "true");
    if (state.bank.query.trim()) params.set("q", state.bank.query.trim());
    params.set("limit", "100");
    try {
      const data = await api(`/api/cards?${params.toString()}`);
      if (!data.cards.length) {
        box.innerHTML = `<div class="card muted">暂无匹配的卡片</div>`;
        return;
      }
      box.innerHTML = data.cards
        .map((c) => {
          const meta = SUBJECT_META.find((m) => m.key === c.subject);
          return `
            <div class="bank-item">
              <div class="bank-item-top">
                <div>
                  <span class="badge ${meta ? meta.badge : "badge-blue"}" style="margin-bottom:4px;">${meta ? meta.name : c.subject} · ${escapeHtml(c.stage_label || "未学习")}</span>
                  <div class="bank-item-front">${escapeHtml(c.front)}</div>
                </div>
                <div style="display:flex;gap:4px;">
                  <button class="btn btn-secondary btn-sm" data-bstar="${c.id}" data-val="${!c.starred}">${c.starred ? "⭐" : "☆"}</button>
                  <button class="btn btn-danger btn-sm" data-bdel="${c.id}">删</button>
                </div>
              </div>
              <div class="bank-item-back">${escapeHtml(c.back || (c.extra && c.extra.cloze_text) || "")}</div>
            </div>
          `;
        })
        .join("");

      box.querySelectorAll("[data-bstar]").forEach((b) => {
        b.addEventListener("click", async () => {
          await api(`/api/cards/${b.dataset.bstar}`, {
            method: "PUT",
            body: JSON.stringify({ starred: b.dataset.val === "true" }),
          });
          fetchBankList();
        });
      });

      box.querySelectorAll("[data-bdel]").forEach((b) => {
        b.addEventListener("click", async () => {
          if (!confirm("确定删除这张卡片吗？")) return;
          await api(`/api/cards/${b.dataset.bdel}`, { method: "DELETE" });
          showToast("已删除");
          fetchBankList();
        });
      });
    } catch (err) {
      box.innerHTML = `<div class="card error-text">${escapeHtml(err.message)}</div>`;
    }
  }

  // ---------------- VOCAB POOL ----------------
  const poolState = { status: "all", query: "" };

  async function renderPool() {
    const userChip = state.user
      ? `<span class="badge ${state.user.role === "admin" ? "badge-blue" : "badge-green"}">${escapeHtml(state.user.username)}</span>`
      : "";
    setTopbar("个人英语词池", userChip);
    const el = $("#view-pool");
    el.innerHTML = `<div class="card muted">正在加载你的个人英语词池...</div>`;

    try {
      const params = new URLSearchParams({ status: poolState.status, limit: "100" });
      if (poolState.query.trim()) params.set("q", poolState.query.trim());
      const data = await api(`/api/vocab-pool?${params.toString()}`);
      const s = data.summary || { total: 0, known: 0, learning: 0, mastered: 0, starred: 0 };
      const items = data.items || [];

      el.innerHTML = `
        <div class="hero-stats" style="padding:16px 18px;">
          <div class="hero-row">
            <div>
              <div class="hero-sub">个人词池累计词数</div>
              <div class="hero-num">${s.total}</div>
            </div>
            <div style="text-align:right;">
              <div class="hero-sub">已熟知（永不再背）</div>
              <div class="hero-num">${s.known}</div>
            </div>
          </div>
          <div class="hero-pills">
            <div class="hero-pill">曲线记忆中<strong>${s.learning} 词</strong></div>
            <div class="hero-pill">已掌握(≥4天)<strong>${s.mastered} 词</strong></div>
          </div>
        </div>

        <div class="pill-tabs">
          <button class="pill-tab ${poolState.status === "all" ? "active" : ""}" data-pstat="all">全部 (${s.total})</button>
          <button class="pill-tab ${poolState.status === "known" ? "active" : ""}" data-pstat="known">已熟知 (${s.known})</button>
          <button class="pill-tab ${poolState.status === "learning" ? "active" : ""}" data-pstat="learning">学习中 (${s.learning})</button>
          <button class="pill-tab ${poolState.status === "starred" ? "active" : ""}" data-pstat="starred">收藏 (${s.starred})</button>
        </div>

        <div style="display:flex;gap:8px;margin-bottom:12px;">
          <input id="pool-search" type="search" placeholder="搜索词池中的单词..." value="${escapeHtml(poolState.query)}" />
        </div>

        <div id="pool-list">
          ${items.length ? items.map((w) => `
            <div class="bank-item">
              <div class="bank-item-top">
                <div>
                  <div class="bank-item-front">${escapeHtml(w.display_word)}</div>
                  <div class="muted" style="margin-top:3px;">
                    ${escapeHtml(w.stage_label)}
                    ${w.retention_pct !== null ? ` · 记忆保留 ${w.retention_pct}%` : ""}
                    ${w.starred ? " · ⭐" : ""}
                  </div>
                </div>
                <button class="btn ${w.is_known ? "btn-secondary" : "btn-soft"} btn-sm" data-pknown="${escapeHtml(w.word_key)}" data-next="${!w.is_known}">
                  ${w.is_known ? "取消熟知" : "设为熟知"}
                </button>
              </div>
            </div>
          `).join("") : `<div class="card muted">词池里暂时还没有符合条件的单词，开始背词或点「熟知」后会自动沉淀到这里。</div>`}
        </div>
      `;

      el.querySelectorAll("[data-pstat]").forEach((b) => {
        b.addEventListener("click", () => {
          poolState.status = b.dataset.pstat;
          renderPool();
        });
      });

      $("#pool-search")?.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          poolState.query = e.target.value;
          renderPool();
        }
      });

      el.querySelectorAll("[data-pknown]").forEach((b) => {
        b.addEventListener("click", async () => {
          await api("/api/vocab-pool/known", {
            method: "POST",
            body: JSON.stringify({ word_key: b.dataset.pknown, is_known: b.dataset.next === "true" }),
          });
          showToast(b.dataset.next === "true" ? "已设为熟知" : "已恢复到待学曲线");
          renderPool();
        });
      });
    } catch (err) {
      el.innerHTML = `<div class="card error-text">${escapeHtml(err.message)}</div>`;
    }
  }

  // ---------------- DAILY READING ----------------
  const readingState = {
    readings: [],
    activeIdx: 0,
    showCn: false,
    todayWordCount: 0,
    todayDate: "",
    aiConfigured: false,
  };

  async function openReadingView() {
    setTopbar("今日单词阅读", `<button class="btn btn-secondary btn-sm" id="exit-reading-btn">返回</button>`);
    $("#exit-reading-btn")?.addEventListener("click", () => switchTab("home"));
    const el = $("#view-reading");
    el.innerHTML = `<div class="card muted">正在准备今日单词阅读...</div>`;
    try {
      const data = await api("/api/readings");
      readingState.readings = data.readings || [];
      readingState.todayWordCount = data.today_word_count || 0;
      readingState.todayDate = data.today_date || "";
      readingState.aiConfigured = Boolean(data.ai_configured);
      readingState.activeIdx = 0;

      const hasToday = readingState.readings.some((r) => r.reading_date === readingState.todayDate);
      if (!hasToday && readingState.todayWordCount > 0) {
        el.innerHTML = `<div class="card muted">正在将今日背过的 ${readingState.todayWordCount} 个单词生成阅读短文...</div>`;
        const gen = await api("/api/readings/generate", {
          method: "POST",
          body: JSON.stringify({ force: false }),
        });
        if (gen.reading) {
          readingState.readings.unshift(gen.reading);
          readingState.activeIdx = 0;
        }
      }
      renderReadingView();
    } catch (err) {
      el.innerHTML = `<div class="card error-text">${escapeHtml(err.message)}</div>`;
    }
  }

  function renderReadingView() {
    const el = $("#view-reading");
    const list = readingState.readings;
    const cur = list[readingState.activeIdx];

    if (!cur) {
      el.innerHTML = `
        <div class="card" style="text-align:center;padding:34px 20px;">
          <div style="font-size:44px;margin-bottom:8px;">📰</div>
          <h2 style="margin:0 0 8px;">今天还没有背过英语单词</h2>
          <p class="muted">先去背几个英语单词，学完后系统会自动把当天单词串成一篇阅读文章！</p>
          <button class="btn btn-primary" style="margin-top:14px;" id="reading-go-home">去背单词</button>
        </div>
      `;
      $("#reading-go-home")?.addEventListener("click", () => switchTab("home"));
      return;
    }

    const wordMap = new Map();
    for (const w of cur.words || []) {
      wordMap.set((w.word || "").toLowerCase(), w);
    }

    const articleHtml = escapeHtml(cur.english_text).replace(/\*\*(.+?)\*\*/g, (_, w) => {
      const clean = w.trim();
      return `<span class="reading-word" data-rword="${escapeHtml(clean)}">${escapeHtml(clean)}</span>`;
    });

    const plainText = cur.english_text.replace(/\*\*/g, "");

    const historyTabs = list.length > 1
      ? `<div class="pill-tabs" style="margin-bottom:10px;">
          ${list.map((r, i) => `<button class="pill-tab ${i === readingState.activeIdx ? "active" : ""}" data-ridx="${i}">${escapeHtml(r.reading_date)}</button>`).join("")}
        </div>`
      : "";

    el.innerHTML = `
      ${historyTabs}
      <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
          <div>
            <h2 style="margin:0 0 4px;font-size:19px;">${escapeHtml(cur.title)}</h2>
            <div class="muted">${escapeHtml(cur.reading_date)} · 包含 ${(cur.words || []).length} 个今日单词 · ${cur.source === "ai" ? "🤖 AI 创作" : "📖 语境串联"}</div>
          </div>
        </div>

        <div style="display:flex;gap:8px;flex-wrap:wrap;margin:12px 0;">
          <button class="btn btn-soft btn-sm" id="reading-speak-all">🔊 朗读全文</button>
          <button class="btn btn-secondary btn-sm" id="reading-stop-speak">⏹ 停止</button>
          <button class="btn btn-secondary btn-sm" id="reading-toggle-cn">${readingState.showCn ? "隐藏翻译" : "🀄 显示翻译"}</button>
          ${readingState.todayWordCount > 0 ? `<button class="btn btn-secondary btn-sm" id="reading-regen">🔄 重新生成今日</button>` : ""}
        </div>

        <div class="muted" style="font-size:12px;">💡 轻触文中高亮单词可立即发音并查看释义</div>
        <div class="reading-article">${articleHtml}</div>

        ${readingState.showCn ? `<div class="reading-cn">${escapeHtml(cur.chinese_text)}</div>` : ""}
      </div>

      <div class="card">
        <h3 style="margin:0 0 10px;font-size:15px;">📝 本文涵盖的今日单词 (${(cur.words || []).length})</h3>
        ${(cur.words || []).map((w) => `
          <div style="display:flex;justify-content:space-between;gap:10px;padding:6px 0;border-bottom:1px solid var(--border);font-size:13px;">
            <b style="color:var(--primary);cursor:pointer;" data-rword="${escapeHtml(w.word)}">${escapeHtml(w.word)}</b>
            <span class="muted" style="text-align:right;">${escapeHtml(w.meaning)}</span>
          </div>
        `).join("")}
      </div>
    `;

    el.querySelectorAll("[data-ridx]").forEach((b) => {
      b.addEventListener("click", () => {
        readingState.activeIdx = Number(b.dataset.ridx);
        renderReadingView();
      });
    });

    el.querySelectorAll("[data-rword]").forEach((span) => {
      span.addEventListener("click", () => {
        const w = span.dataset.rword;
        speakWord(w, "en-US");
        const info = wordMap.get(w.toLowerCase());
        if (info && info.meaning) {
          showToast(`${w}：${info.meaning}`);
        }
      });
    });

    $("#reading-speak-all")?.addEventListener("click", () => speakWord(plainText, "en-US"));
    $("#reading-stop-speak")?.addEventListener("click", () => stopSpeaking());
    $("#reading-toggle-cn")?.addEventListener("click", () => {
      readingState.showCn = !readingState.showCn;
      renderReadingView();
    });
    $("#reading-regen")?.addEventListener("click", async () => {
      const btn = $("#reading-regen");
      if (btn) btn.textContent = "生成中...";
      try {
        const res = await api("/api/readings/generate", {
          method: "POST",
          body: JSON.stringify({ force: true }),
        });
        if (res.reading) {
          const idx = readingState.readings.findIndex((r) => r.reading_date === res.reading.reading_date);
          if (idx >= 0) readingState.readings[idx] = res.reading;
          else readingState.readings.unshift(res.reading);
          readingState.activeIdx = 0;
          showToast("已重新生成今日阅读");
          renderReadingView();
        }
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  // ---------------- SETTINGS ----------------
  async function loadAdminUsers() {
    const box = $("#admin-users-box");
    if (!box) return;
    try {
      const data = await api("/api/admin/users");
      const users = data.users || [];
      box.innerHTML = users
        .map((u) => {
          const isSelf = state.user && u.id === state.user.id;
          return `
            <div class="bank-item" style="margin-bottom:8px;border:1px solid var(--border);box-shadow:none;">
              <div class="bank-item-top">
                <div>
                  <div style="font-weight:700;font-size:15px;">
                    ${escapeHtml(u.username)}
                    <span class="badge ${u.role === "admin" ? "badge-blue" : "badge-green"}">${u.role === "admin" ? "主账号" : "普通账号"}</span>
                    ${!u.is_active ? `<span class="badge badge-red">已停用</span>` : ""}
                  </div>
                  <div class="muted" style="margin-top:2px;">已学 ${u.learned_cards} 题 · 累计复习 ${u.total_reviews} 次</div>
                </div>
                <div style="display:flex;gap:4px;flex-wrap:wrap;justify-content:flex-end;">
                  <button class="btn btn-secondary btn-sm" data-ureset="${u.id}" data-uname="${escapeHtml(u.username)}">改密</button>
                  ${!isSelf ? `
                    <button class="btn btn-secondary btn-sm" data-utoggle="${u.id}" data-active="${u.is_active}">${u.is_active ? "停用" : "启用"}</button>
                    <button class="btn btn-danger btn-sm" data-udel="${u.id}" data-uname="${escapeHtml(u.username)}">删</button>
                  ` : ""}
                </div>
              </div>
            </div>
          `;
        })
        .join("");

      box.querySelectorAll("[data-ureset]").forEach((b) => {
        b.addEventListener("click", async () => {
          const pw = prompt(`为账号 ${b.dataset.uname} 设置新密码（至少4位）：`);
          if (!pw) return;
          if (pw.length < 4) {
            showToast("密码至少 4 位");
            return;
          }
          try {
            await api(`/api/admin/users/${b.dataset.ureset}`, {
              method: "PUT",
              body: JSON.stringify({ new_password: pw }),
            });
            showToast(`已重置 ${b.dataset.uname} 的密码`);
          } catch (err) {
            showToast(err.message);
          }
        });
      });

      box.querySelectorAll("[data-utoggle]").forEach((b) => {
        b.addEventListener("click", async () => {
          const currentlyActive = b.dataset.active === "true";
          try {
            await api(`/api/admin/users/${b.dataset.utoggle}`, {
              method: "PUT",
              body: JSON.stringify({ is_active: !currentlyActive }),
            });
            showToast(currentlyActive ? "已停用该账号" : "已启用该账号");
            loadAdminUsers();
          } catch (err) {
            showToast(err.message);
          }
        });
      });

      box.querySelectorAll("[data-udel]").forEach((b) => {
        b.addEventListener("click", async () => {
          if (!confirm(`确定删除账号 ${b.dataset.uname} 及其个人学习进度吗？`)) return;
          try {
            await api(`/api/admin/users/${b.dataset.udel}`, { method: "DELETE" });
            showToast("账号已删除");
            loadAdminUsers();
          } catch (err) {
            showToast(err.message);
          }
        });
      });
    } catch (err) {
      box.innerHTML = `<div class="error-text">${escapeHtml(err.message)}</div>`;
    }
  }

  function renderSettings() {
    const userChip = state.user
      ? `<span class="badge ${state.user.role === "admin" ? "badge-blue" : "badge-green"}">${escapeHtml(state.user.username)}</span>`
      : "";
    setTopbar("设置与账号", userChip);
    const el = $("#view-settings");
    const isAdmin = state.user && state.user.role === "admin";

    el.innerHTML = `
      <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;">
          <div>
            <div style="font-size:17px;font-weight:700;">当前账号：${escapeHtml(state.user ? state.user.username : "")}</div>
            <div class="muted">你的背诵进度、NeuroMem 神经记忆模型、学习计划和错题本完全独立保存</div>
          </div>
          <span class="badge ${isAdmin ? "badge-blue" : "badge-green"}">${isAdmin ? "主账号(管理员)" : "独立账号"}</span>
        </div>
      </div>

      <div id="settings-neuro-slot">${renderNeuroDashboard(state.neuro)}</div>

      <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:8px;">
          <div>
            <h3 style="margin:0;">⌨️ 电脑端学习快捷键</h3>
            <div class="muted" style="margin-top:2px;">支持一键查看意思、标熟知、评分（忘记/模糊/认识/太简单）、发音与撤回</div>
          </div>
          <button class="btn btn-soft btn-sm" id="settings-hotkey-btn" style="white-space:nowrap;">自定义按键</button>
        </div>
        <div id="settings-hotkey-summary" class="hotkey-summary"></div>
      </div>

      ${isAdmin ? `
        <div class="card">
          <h3 style="margin:0 0 10px;">👥 账号管理（主账号专属）</h3>
          <div id="admin-users-box"><div class="muted">加载账号列表...</div></div>
          <div style="border-top:1px dashed var(--border);margin-top:12px;padding-top:12px;">
            <div style="font-weight:600;font-size:13px;margin-bottom:8px;">新增账号</div>
            <div style="display:flex;gap:8px;margin-bottom:8px;">
              <input id="new-user-name" placeholder="账号名" style="flex:1;" />
              <input id="new-user-pw" type="password" placeholder="初始密码" style="flex:1;" />
            </div>
            <button class="btn btn-soft btn-block" id="create-user-btn">+ 创建独立账号</button>
          </div>
        </div>

        <div class="card">
          <h3 style="margin:0 0 8px;">🤖 AI 阅读接口配置（可选）</h3>
          <div class="muted" style="margin-bottom:10px;">不填也能免费使用内置语境串联；填入 DeepSeek / OpenAI 兼容 Key 后可自动创作连贯英文短文。</div>
          <div class="form-group"><input id="ai-base-url" placeholder="Base URL（默认 https://api.deepseek.com/v1）" /></div>
          <div class="form-group"><input id="ai-model" placeholder="模型名（默认 deepseek-chat）" /></div>
          <div class="form-group"><input id="ai-api-key" type="password" placeholder="API Key（留空则保持原 Key 不变）" /></div>
          <button class="btn btn-soft btn-block" id="save-ai-btn">保存 AI 配置</button>
        </div>
      ` : ""}

      <div class="card">
        <h3 style="margin:0 0 8px;">📱 iPhone 添加到主屏幕</h3>
        <p class="muted" style="margin:0;">在 Safari 中打开本页面 → 点击底部「分享」图标 ⬆️ → 选择「添加到主屏幕」，即可作为独立全屏 App 使用，NeuroMem 记忆进度自动云端同步。</p>
      </div>

      <div class="card">
        <h3 style="margin:0 0 12px;">🔐 修改当前账号密码</h3>
        <div class="form-group"><input id="old-pw" type="password" placeholder="当前密码" /></div>
        <div class="form-group"><input id="new-pw" type="password" placeholder="新密码（至少4位）" /></div>
        <button class="btn btn-primary btn-block" id="change-pw-btn">更新密码</button>
      </div>

      <div class="card">
        <h3 style="margin:0 0 12px;">💾 数据备份与恢复</h3>
        <div style="display:flex;gap:10px;">
          <a href="/api/backup/export" class="btn btn-soft" style="flex:1;">导出 JSON 备份</a>
          <label class="btn btn-secondary" style="flex:1;cursor:pointer;">
            导入恢复
            <input id="restore-file" type="file" accept=".json,application/json" class="hidden" />
          </label>
        </div>
      </div>

      <div class="card">
        <button class="btn btn-danger btn-block" id="logout-btn">退出登录 / 切换账号</button>
      </div>
    `;

    const renderSettingsHotkeys = () => {
      const sumEl = $("#settings-hotkey-summary");
      if (!sumEl) return;
      sumEl.innerHTML = HOTKEY_META.map(
        (m) => `<span class="hotkey-chip">${escapeHtml(m.label)} <kbd class="kbd-hint">${escapeHtml(formatKeyLabel(state.hotkeys[m.key]))}</kbd></span>`
      ).join("");
    };
    renderSettingsHotkeys();
    $("#settings-hotkey-btn")?.addEventListener("click", () => openHotkeyModal(renderSettingsHotkeys));

    const neuroSlot = $("#settings-neuro-slot");
    const refreshSettingsNeuro = (neuroData) => {
      if (!neuroSlot) return;
      neuroSlot.innerHTML = renderNeuroDashboard(neuroData);
      bindNeuroCalibrate(neuroSlot, refreshSettingsNeuro);
    };
    bindNeuroCalibrate(neuroSlot, refreshSettingsNeuro);
    api("/api/neuro/stats").then((neuroData) => {
      state.neuro = neuroData;
      refreshSettingsNeuro(neuroData);
    }).catch(() => {});

    if (isAdmin) {
      loadAdminUsers();
      api("/api/admin/ai-config").then((cfg) => {
        if ($("#ai-base-url")) $("#ai-base-url").value = cfg.base_url || "";
        if ($("#ai-model")) $("#ai-model").value = cfg.model || "";
        if ($("#ai-api-key") && cfg.api_key_masked) $("#ai-api-key").placeholder = `当前：${cfg.api_key_masked}（留空不变）`;
      }).catch(() => {});

      $("#save-ai-btn")?.addEventListener("click", async () => {
        try {
          await api("/api/admin/ai-config", {
            method: "PUT",
            body: JSON.stringify({
              base_url: $("#ai-base-url").value,
              model: $("#ai-model").value,
              api_key: $("#ai-api-key").value,
            }),
          });
          $("#ai-api-key").value = "";
          showToast("AI 阅读配置已保存");
        } catch (err) {
          showToast(err.message);
        }
      });

      $("#create-user-btn")?.addEventListener("click", async () => {
        const username = $("#new-user-name").value.trim();
        const password = $("#new-user-pw").value;
        if (!username || password.length < 4) {
          showToast("请填写账号名和至少4位密码");
          return;
        }
        try {
          await api("/api/admin/users", {
            method: "POST",
            body: JSON.stringify({ username, password, role: "user" }),
          });
          $("#new-user-name").value = "";
          $("#new-user-pw").value = "";
          showToast(`已创建账号 ${username}`);
          loadAdminUsers();
        } catch (err) {
          showToast(err.message);
        }
      });
    }

    $("#change-pw-btn").addEventListener("click", async () => {
      const old_password = $("#old-pw").value;
      const new_password = $("#new-pw").value;
      if (new_password.length < 4) {
        showToast("新密码至少 4 位");
        return;
      }
      try {
        await api("/api/auth/change-password", {
          method: "POST",
          body: JSON.stringify({ old_password, new_password }),
        });
        $("#old-pw").value = "";
        $("#new-pw").value = "";
        showToast("密码已更新");
      } catch (err) {
        showToast(err.message);
      }
    });

    $("#restore-file").addEventListener("change", async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      try {
        const text = await file.text();
        const json = JSON.parse(text);
        const res = await api("/api/backup/import", {
          method: "POST",
          body: JSON.stringify(json),
        });
        showToast(`已恢复 ${res.imported} 条卡片`);
      } catch (err) {
        showToast("恢复失败：" + err.message);
      }
    });

    $("#logout-btn").addEventListener("click", async () => {
      await api("/api/auth/logout", { method: "POST" });
      state.user = null;
      showAuthScreen();
    });
  }

  // ---------------- INIT ----------------
  async function init() {
    applyTheme(state.theme);
    $("#img-modal").addEventListener("click", () => $("#img-modal").classList.add("hidden"));

    document.addEventListener("keydown", (e) => {
      if (state.recordingHotkey) return;
      if (e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
      if (state.tab !== "study" || state.study.status !== "card" || !state.study.card) return;
      const tag = (e.target && e.target.tagName) || "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;

      const pressed = normalizeKeyEvent(e);
      if (!pressed) return;
      const hk = state.hotkeys || DEFAULT_HOTKEYS;

      if (pressed === hk.reveal) {
        e.preventDefault();
        const rev = $("#reveal-btn") || $("#submit-choice-btn");
        rev?.click();
      } else if (pressed === hk.rate1) {
        e.preventDefault();
        document.querySelector('[data-rate="1"]')?.click();
      } else if (pressed === hk.rate2) {
        e.preventDefault();
        document.querySelector('[data-rate="2"]')?.click();
      } else if (pressed === hk.rate3) {
        e.preventDefault();
        document.querySelector('[data-rate="3"]')?.click();
      } else if (pressed === hk.rate4) {
        e.preventDefault();
        document.querySelector('[data-rate="4"]')?.click();
      } else if (pressed === hk.speak) {
        e.preventDefault();
        speakWord(state.study.card.front, "en-US");
      } else if (pressed === hk.known) {
        e.preventDefault();
        $("#mark-known-btn")?.click();
      } else if (pressed === hk.undo) {
        e.preventDefault();
        undoLastAction();
      }
    });

    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("#login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const username = $("#login-username").value.trim();
      const pw = $("#login-password").value;
      const errEl = $("#login-error");
      errEl.classList.add("hidden");
      try {
        const res = await api("/api/auth/login", {
          method: "POST",
          body: JSON.stringify({ username, password: pw }),
        });
        state.user = res.user;
        showAppShell();
        switchTab("home");
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      }
    });

    try {
      const st = await fetch("/api/auth/status", { credentials: "same-origin" }).then((r) => r.json());
      if (st.authenticated && st.user) {
        state.user = st.user;
        showAppShell();
        switchTab("home");
      } else {
        showAuthScreen();
      }
    } catch (_) {
      showAuthScreen();
    }
  }

  init();
})();
