"use strict";
let data = null, bridge = null, busy = false, dirty = false, loadedForm = false, refreshing = false;
let connectionFailed = false;
let activeTab = "overview";
let activeGlobalUmo = "";
let activityFilter = "all";
let settingsSearchQuery = "";
let noticeTimer = 0;
const rendered = {};

const TAB_LABELS = {
  overview: "总览",
  plans: "计划簿",
  works: "画廊",
  activity: "手记",
  settings: "设定",
};
const TARGET_SELECT_IDS = ["overview-target", "plans-target", "works-target", "activity-target"];

function notice(text, tone = "") {
  const el = $("notice");
  if (!el) return;
  const label = $("notice-text");
  if (label) label.textContent = text;
  else el.textContent = text;
  el.dataset.tone = tone;
  el.classList.remove("ok", "warn", "bad");
  if (tone === "ok" || tone === "warn" || tone === "bad") el.classList.add(tone);
  el.hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { el.hidden = true; }, tone === "bad" ? 20000 : 9000);
}

function setStatusPill(text, tone) {
  const pill = $("plugin-status");
  if (!pill) return;
  const label = $("plugin-status-text");
  if (label) label.textContent = text;
  else pill.textContent = text;
  pill.classList.remove("is-ok", "is-bad");
  if (tone === "ok") pill.classList.add("is-ok");
  if (tone === "bad") pill.classList.add("is-bad");
  if (tone) pill.dataset.tone = tone;
  else delete pill.dataset.tone;
}

async function api(method, endpoint, body) {
  if (!bridge) throw new Error("请从 AstrBot 左侧栏打开本页面");
  let timer;
  const pending = method === "GET" ? bridge.apiGet("page/" + endpoint) : bridge.apiPost("page/" + endpoint, body);
  try {
    return await Promise.race([pending, new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error("请求超时；操作可能仍在后台执行，请刷新确认后再试")), endpoint === "preview" ? 135000 : 90000);
    })]);
  } finally {
    clearTimeout(timer);
  }
}

function sessions() {
  const all = new Map((data.sessions || []).map(item => [item.umo, item]));
  (data.targets || []).forEach(umo => { if (!all.has(umo)) all.set(umo, { umo, active: true, running: false, state: {} }); });
  return [...all.values()].filter(item => item.active);
}

function displayName(session) {
  return session.state?.identity?.user_name || String(session.umo || "").split(":").slice(2).join(":") || session.umo || "对象";
}

function selectedSession(id) {
  const select = $(id);
  const list = sessions();
  if (!select) return list[0];
  return list.find(session => session.umo === select.value) || list[0];
}

function changed(key, value) {
  const next = JSON.stringify(value);
  if (rendered[key] === next) return false;
  rendered[key] = next;
  return true;
}

function updateSwitcherAvatar(umo) {
  const avatar = $("switcher-avatar");
  if (!avatar || !data) return;
  const list = sessions();
  const s = list.find(item => item.umo === umo) || list[0];
  if (!s) return;
  avatar.textContent = (displayName(s) || "伴").slice(0, 1);
}

function syncTargetValue(umo) {
  activeGlobalUmo = umo || "";
  const globalSelect = $("global-target");
  if (globalSelect && globalSelect.value !== umo) globalSelect.value = umo;
  TARGET_SELECT_IDS.forEach(id => {
    const el = $(id);
    if (el) {
      el.value = umo;
      el.dataset.previous = umo;
    }
  });
  updateSwitcherAvatar(umo);
}

async function selectGlobalTarget(nextUmo) {
  if (!nextUmo || nextUmo === activeGlobalUmo) return;
  if (typeof plansHasUnsaved === "function" && plansHasUnsaved()) {
    const ok = await pageConfirm("当前计划页有未保存的编辑，切换对象会丢弃，是否继续？");
    if (!ok) {
      syncTargetValue(activeGlobalUmo);
      return;
    }
  }
  syncTargetValue(nextUmo);
  rendered.usage = "";
  rendered.activity = "";
  renderUsage();
  renderView(activeTab);
}

function fillTargets(list) {
  const signature = list.map(item => [item.umo, displayName(item)]);
  const validUmos = new Set(list.map(s => s.umo));
  let chosen = activeGlobalUmo && validUmos.has(activeGlobalUmo) ? activeGlobalUmo : "";
  if (!chosen) {
    for (const id of TARGET_SELECT_IDS) {
      const val = $(id)?.value;
      if (val && validUmos.has(val)) { chosen = val; break; }
    }
  }
  if (!chosen && list[0]) chosen = list[0].umo;
  activeGlobalUmo = chosen;

  const globalWrap = $("global-switcher-wrap");
  if (globalWrap) {
    globalWrap.hidden = !list.length;
    globalWrap.classList.toggle("is-single", list.length <= 1);
  }
  updateSwitcherAvatar(chosen);

  if (!changed("targets", [signature, chosen])) return;
  const options = list.map(item => `<option value="${escapeHTML(item.umo)}">${escapeHTML(displayName(item))}</option>`).join("");
  const globalSelect = $("global-target");
  if (globalSelect) {
    globalSelect.innerHTML = options || '<option value="">尚未添加对象</option>';
    if (chosen) globalSelect.value = chosen;
    globalSelect.disabled = !list.length;
  }
  TARGET_SELECT_IDS.forEach(id => {
    const select = $(id);
    if (!select) return;
    select.innerHTML = options || '<option value="">尚未添加对象</option>';
    if (chosen) select.value = chosen;
    select.dataset.previous = select.value;
    select.disabled = !list.length;
  });
}

function tab(name) {
  activeTab = name;
  document.querySelectorAll(".view").forEach(element => { element.hidden = element.id !== name; });
  document.querySelectorAll(".tab").forEach(element => {
    const on = element.dataset.tab === name;
    element.classList.toggle("active", on);
    element.setAttribute("aria-selected", String(on));
    element.tabIndex = on ? 0 : -1;
  });
  renderView(name);
}

const metricIcons = {
  // 单色线性图标：只用 currentColor 描边，不填色、不带 emoji
  people: '<circle cx="9" cy="6.6" r="2.6"/><path d="M3.8 15c.5-2.6 2.6-4 5.2-4s4.7 1.4 5.2 4"/>',
  pulse: '<path d="M2.2 9h3l1.8-4 2.6 8 1.7-4h3.5"/>',
  clock: '<circle cx="9" cy="9" r="6.2"/><path d="M9 5.6V9l2.4 1.6"/>',
  folder: '<path d="M2.4 6.2a1.4 1.4 0 0 1 1.4-1.4h3l1.4 1.8h5a1.4 1.4 0 0 1 1.4 1.4v5.6a1.4 1.4 0 0 1-1.4 1.4H3.8a1.4 1.4 0 0 1-1.4-1.4z"/>',
  outbox: '<path d="M3 11.2V14a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1v-2.8"/><path d="M9 11V3.4M6.2 6.2 9 3.4l2.8 2.8"/>',
};

function metricIcon(name) {
  return `<svg class="icon" viewBox="0 0 18 18" aria-hidden="true" focusable="false">${metricIcons[name]}</svg>`;
}

let activePaperCard = "";
const deskThumbCache = new Map();

function buildPaperDeck(s) {
  const cards = [];
  const turn = s.state.last_turn || {};
  const morning = s.state.morning_report || {};
  if (s.state.next_speak_at) {
    cards.push({
      id: "speak",
      label: "约定开口",
      kicker: "SCHEDULED OPENING · 她记下的约定",
      body: `她自己约定的开口时间 ${timeShort(s.state.next_speak_at)} · ${soonText(s.state.next_speak_at)}`,
      sub: s.state.next_speak_reason || "到点会轻声提醒自己，默认开口和你说话。",
      foot: "约定随对话自然调整",
      actionLabel: "去手账看看",
      actionTab: "plans",
    });
  }
  if (s.state.speak_wish) {
    cards.push({
      id: "wish",
      label: "心里存话",
      kicker: "HELD NOTE · 暂存在桌角的念头",
      body: s.state.speak_wish,
      sub: `${agoText(s.state.speak_wish_at)}记下${s.state.speak_wish_kept ? ` · 已轻轻搁置 ${s.state.speak_wish_kept} 轮` : ""}`,
      foot: "合适的时候会顺手告诉你",
      actionLabel: "翻开手账",
      actionTab: "plans",
    });
  }
  if (morning.text) {
    cards.push({
      id: "morning",
      label: "晨间来信",
      kicker: "MORNING LETTER · 今日早安",
      body: morning.text,
      sub: `${morning.day || ""}${morning.at ? " · " + timeShort(morning.at) : ""}`,
      foot: "每天醒来写给你的第一段话",
      actionLabel: "调整晨间设置",
      actionTab: "settings",
    });
  }
  cards.push({
    id: "turn",
    label: "最近一轮",
    kicker: `LATEST TURN · ${labels[turn.action] || turn.action || "静候"}`,
    body: turn.summary || turn.task || "屋里很安静，她刚整理好桌面，正等着下一次自然想起你。",
    sub: turn.reason ? `思考依据：${clipText(turn.reason, 90)}` : "没有多余打扰，按安静的节奏各自安好。",
    foot: turn.status ? `状态 · ${labels[turn.status] || turn.status}` : "安静观察中",
    actionLabel: "读完整日记 →",
    actionTab: "activity",
  });
  return cards;
}

function renderHeroStage(list) {
  const slot = $("hero-stage");
  if (!slot) return;
  if (!list.length) {
    slot.innerHTML = `
      <section class="presence-stage">
        <div class="presence-left">
          <div class="presence-badge-row"><span class="presence-pulse">THE QUIET STUDIO · 空着的画桌</span></div>
          <h2 class="presence-headline">窗边的画架，<br/>已经留好<em>你的位置</em></h2>
          <p class="presence-whisper">${data.config?.targets?.length ? "已有对象配置，但暂时没有可用的私聊。请检查 QQ 平台是否在线、配置是否正确。" : "傍晚五点半的光斜斜落在画纸上。各自忙着自己的事，却也在同一间屋檐下留着一盏灯。"}</p>
          <div class="presence-actions">
            <button id="go-setup-btn" class="btn-rose" type="button">添加第一位陪伴对象</button>
            <button id="go-works-btn" type="button">先逛逛画墙</button>
          </div>
        </div>
        <div class="paper-deck-wrap">
          <article class="paper-sheet">
            <div class="paper-tabs"><span class="paper-tab is-active">入座指南</span></div>
            <div class="paper-content">
              <span class="paper-kicker">THREE QUIET STEPS</span>
              <p class="paper-prose">01 · 前往「调校」填入私聊 QQ 号，其余节奏均已调好默认值。\n02 · 点右上角「刻度与静音」运行一次自检，确认通道在线。\n03 · 回到这里，她就会按安静的心率陪在你身边。</p>
            </div>
            <div class="paper-foot"><span>准备就绪</span><button id="stage-open-plans" type="button">打开手账</button></div>
          </article>
        </div>
      </section>`;
    const setupBtn = $("go-setup-btn");
    if (setupBtn) setupBtn.onclick = () => tab("settings");
    const worksBtn = $("go-works-btn");
    if (worksBtn) worksBtn.onclick = () => tab("works");
    const plansBtn = $("stage-open-plans");
    if (plansBtn) plansBtn.onclick = () => tab("plans");
    return;
  }

  const s = selectedSession("overview-target") || list[0];
  const progress = s.state.progress || {};
  const label = displayName(s);
  const pausedUntil = s.state.pause_until > Date.now() / 1000 ? s.state.pause_until : 0;
  const activeProject = (s.state.projects || []).find(p => p.status === "active");

  let headlineHtml = "";
  let whisperText = "";
  if (s.running) {
    headlineHtml = `她此刻正停下画笔，<br/>想着<em>要怎么陪你</em>`;
    whisperText = progress.detail || "正在安静组织这一轮的思考与行动，稍等片刻就好。";
  } else if (pausedUntil) {
    headlineHtml = `窗帘拉上了，<br/>安静等到 <em>${escapeHTML(timeShort(pausedUntil))}</em>`;
    whisperText = "你吩咐过先不打扰，她会乖乖守在画室里，等静音时间结束再抬头看你。";
  } else if (!data.enabled) {
    headlineHtml = `画室里很安静，<br/>自主心跳<em>暂时歇着</em>`;
    whisperText = "需要她重新按自己的节奏想起你时，去「调校」里轻轻打开总开关就好。";
  } else if (activeProject) {
    headlineHtml = `正在窗边画着<br/><em>《${escapeHTML(clipText(activeProject.title, 16))}》</em>`;
    whisperText = activeProject.next_step
      ? `眼下正准备「${activeProject.next_step}」，大约 ${soonText(s.state.next_due) || "稍后"} 会再抬头看看你。`
      : `各自安静做着自己的事，大约 ${soonText(s.state.next_due) || "稍后"} 会再看看你。`;
  } else {
    headlineHtml = `黄昏的窗边很安静，<br/>她随时<em>都在这里</em>`;
    whisperText = s.state.future_task
      ? `桌角压着你留的字条：「${clipText(s.state.future_task, 48)}」。`
      : `没有刻意的任务，她会按自己的心率偶尔抬头看看你、写点字或画点小稿。`;
  }

  const cards = buildPaperDeck(s);
  if (!cards.some(c => c.id === activePaperCard)) activePaperCard = cards[0].id;
  const currentCard = cards.find(c => c.id === activePaperCard) || cards[0];
  const tokenUsage = s.token_usage_today && typeof s.token_usage_today === "object" ? s.token_usage_today : null;
  const tokenCalls = Number(tokenUsage?.calls || 0);
  const tokenUnknown = Number(tokenUsage?.unknown_calls || 0);
  const tokenEmpty = tokenCalls === 0 && tokenUnknown === 0;
  const formatTokens = value => Number(value || 0).toLocaleString("en-US");
  const tokenBrief = tokenEmpty ? "今日暂无记录" : formatTokens(tokenUsage?.total || 0);
  const tokenTitle = tokenEmpty
    ? "今日 Token 用量：今日暂无记录（点击查看详情）"
    : `输入 ${formatTokens(tokenUsage?.total_input || 0)}（含缓存 ${formatTokens(tokenUsage?.input_cached || 0)}） · 输出 ${formatTokens(tokenUsage?.output || 0)}${tokenUnknown > 0 ? ` · 有 ${tokenUnknown} 次未返回用量` : ""}`;

  slot.innerHTML = `
    <section class="presence-stage">
      <div class="presence-left">
        <div class="presence-badge-row">
          <span class="presence-pulse">${escapeHTML(label)} · ${s.running ? "行动中" : pausedUntil ? "静音中" : data.enabled ? "心率平稳" : "已暂停"}</span>
          ${s.state.next_speak_at ? `<span class="pill accent">约好 ${escapeHTML(soonText(s.state.next_speak_at))} 开口</span>` : ""}
        </div>

        <h2 class="presence-headline">${headlineHtml}</h2>
        <p class="presence-whisper">${escapeHTML(whisperText)}</p>

        <div class="presence-meta-line">
          <span>下次看你 <b>${escapeHTML(s.state.next_due ? soonText(s.state.next_due) : "待定")}</b>${s.state.next_due ? " (" + timeShort(s.state.next_due) + ")" : ""}</span>
          <span>· 心率 <b>${escapeHTML(s.state.rhythm_minutes ?? data.config.interval_minutes)}m</b></span>
          <button id="stage-token-brief" class="presence-meta-link" type="button" title="${escapeHTML(tokenTitle)}">· 今日 Token <b>${escapeHTML(tokenBrief)}</b>${tokenUnknown > 0 ? `<em class="presence-meta-note">（+${tokenUnknown} 次未知）</em>` : ""}</button>
        </div>

        <form id="quick-whisper-form" class="quick-note-bar">
          <input id="quick-whisper-input" type="text" value="${escapeHTML(s.state.future_task || "")}" placeholder="顺手在桌角留一张字条，下次她看你时会先想起…" aria-label="留一张纸条给她" />
          <button id="quick-whisper-send" class="btn-rose" type="submit">留给她</button>
        </form>

        <div class="presence-actions">
          <button id="stage-run-now" class="btn-rose" type="button" ${(!data.enabled || s.running || pausedUntil) ? "disabled" : ""}>此刻轻唤她</button>
          <button id="stage-open-plans" type="button">翻开手账</button>
          <button id="stage-open-works" type="button">走进画墙</button>
          <button id="stage-open-activity" type="button">读日记</button>
        </div>
      </div>

      <div class="paper-deck-wrap">
        <article class="paper-sheet">
          <div class="paper-tabs" role="tablist" aria-label="桌面纸笺">
            ${cards.map(c => `<button type="button" class="paper-tab ${c.id === currentCard.id ? "is-active" : ""}" data-paper-tab="${c.id}">${escapeHTML(c.label)}</button>`).join("")}
          </div>
          <div class="paper-content">
            <span class="paper-kicker">${escapeHTML(currentCard.kicker)}</span>
            <div class="paper-prose">${escapeHTML(currentCard.body)}</div>
            ${currentCard.sub ? `<p class="paper-sub">${escapeHTML(currentCard.sub)}</p>` : ""}
          </div>
          <div class="paper-foot">
            <span>${escapeHTML(currentCard.foot)}</span>
            <button type="button" data-paper-jump="${currentCard.actionTab}">${escapeHTML(currentCard.actionLabel)}</button>
          </div>
        </article>
      </div>
    </section>`;

  $("stage-run-now").onclick = () => perform({ umo: s.umo, action: "now" });
  $("stage-open-plans").onclick = () => tab("plans");
  $("stage-open-works").onclick = () => tab("works");
  $("stage-open-activity").onclick = () => tab("activity");
  const tokenBriefBtn = slot.querySelector("#stage-token-brief");
  if (tokenBriefBtn) tokenBriefBtn.onclick = () => {
    const btn = $("meter-drawer-btn");
    if (btn) btn.click();
  };

  const qForm = slot.querySelector("#quick-whisper-form");
  if (qForm) {
    qForm.onsubmit = async event => {
      event.preventDefault();
      const input = slot.querySelector("#quick-whisper-input");
      const text = (input?.value || "").trim();
      await perform({ umo: s.umo, action: "plan", text });
    };
  }
  slot.querySelectorAll("[data-paper-tab]").forEach(btn => {
    btn.onclick = () => {
      activePaperCard = btn.dataset.paperTab;
      renderHeroStage(list);
    };
  });
  slot.querySelectorAll("[data-paper-jump]").forEach(btn => {
    btn.onclick = () => tab(btn.dataset.paperJump);
  });
}

function renderDeskArtifacts(list) {
  const host = $("desk-artifacts");
  if (!host) return;
  const s = selectedSession("overview-target") || list[0];
  if (!s) { host.innerHTML = ""; return; }
  const archiveMarks = s.state.library_archived || {};
  const rawLibrary = typeof uniqueLibrary === "function"
    ? uniqueLibrary(s.state.work_library || [], archiveMarks)
    : (s.state.work_library || []);
  const works = rawLibrary
    .filter(w => {
      if (w.removed || w.reference_only) return false;
      if (typeof isWorkArchived === "function" && isWorkArchived(w, archiveMarks)) return false;
      const k = w.media_kind || w.display_kind || w.kind;
      if (k === "image") return ["local", "remote"].includes(w.availability || "local");
      return k === "text";
    })
    .slice()
    .sort((a, b) => (b.modified_at || 0) - (a.modified_at || 0))
    .slice(0, 4);
  const pendingOutbox = (s.state.outbox || []).filter(entry => entry.status === "pending").length;
  if (!changed("desk-artifacts", [s.umo, pendingOutbox, works.map(w => [w.id, w.title, w.modified_at, w.kind, w.availability])])) return;

  if (!works.length && !pendingOutbox) {
    host.innerHTML = "";
    return;
  }

  host.innerHTML = `
    <div class="artifacts-head">
      <div>
        <span class="scene-kicker">ON THE EASEL · 桌边刚落笔的新作</span>
        <h3>她最近留下的画与文字</h3>
      </div>
      <div class="actions">
        ${pendingOutbox ? `<button id="desk-open-outbox" class="btn-small btn-rose" type="button">待分享成果箱 · ${pendingOutbox}</button>` : ""}
        <button id="desk-see-all-works" class="btn-small" type="button">全部画墙 →</button>
      </div>
    </div>
    <div class="artifacts-strip">
      ${works.map(w => {
        const isImg = (w.media_kind || w.display_kind || w.kind) === "image";
        const dateText = w.modified_at ? new Date(w.modified_at * 1000).toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" }) : "";
        return `<button type="button" class="artifact-card" data-artifact-id="${escapeHTML(w.id)}" data-artifact-kind="${isImg ? "image" : "text"}">
          ${isImg
            ? `<div class="artifact-visual" data-thumb-work="${escapeHTML(w.id)}"><span class="hint">载入画片…</span></div>`
            : `<div class="artifact-visual is-text"><span>MANUSCRIPT · 手稿</span><strong>${escapeHTML(w.title || "未命名随笔")}</strong></div>`}
          <span class="artifact-title">${escapeHTML(w.title || "未命名作品")}</span>
          <span class="artifact-meta"><span>${isImg ? "画作" : "文字"}</span><span>${escapeHTML(dateText)}</span></span>
        </button>`;
      }).join("")}
    </div>`;

  const allBtn = host.querySelector("#desk-see-all-works");
  if (allBtn) allBtn.onclick = () => tab("works");
  const outBtn = host.querySelector("#desk-open-outbox");
  if (outBtn) outBtn.onclick = () => { tab("works"); setTimeout(() => { const el = document.getElementById("works-outbox-panel"); if (el) el.classList.add("is-drawer-open"); const bd = document.getElementById("works-outbox-backdrop"); if (bd) bd.classList.add("is-open"); }, 80); };

  const loadDeskImage = async (w) => {
    if (typeof resolveWorkImage === "function") return await resolveWorkImage(s, w);
    const key = `${s.umo}:${w.id}:${w.modified_at || ""}`;
    let src = deskThumbCache.get(key);
    if (!src) {
      const res = await api("POST", "action", { umo: s.umo, action: "work_image", id: w.id });
      src = res?.image || "";
      if (src) deskThumbCache.set(key, src);
    }
    return src;
  };

  host.querySelectorAll("[data-thumb-work]").forEach(box => {
    const wid = box.dataset.thumbWork;
    const w = works.find(item => item.id === wid);
    if (!w) return;
    const runLoad = async () => {
      try {
        const src = await loadDeskImage(w);
        if (!box.isConnected) return;
        if (src) {
          const img = document.createElement("img");
          img.src = src;
          img.alt = w.title || "画作缩略图";
          img.loading = "lazy";
          box.innerHTML = "";
          box.append(img);
        } else {
          box.innerHTML = `<span class="hint">图片暂不可用</span>`;
        }
      } catch {
        if (box.isConnected) box.innerHTML = `<span class="hint">原图暂离线</span>`;
      }
    };
    if (typeof queuePreview === "function") queuePreview(runLoad);
    else runLoad();
  });

  host.querySelectorAll("[data-artifact-id]").forEach(btn => {
    btn.onclick = async () => {
      const wid = btn.dataset.artifactId;
      const w = works.find(item => item.id === wid);
      if (!w) return;
      const canShare = ["local", "inline", "remote"].includes(w.availability || "local");
      const canDl = (w.availability || "local") === "local" && typeof downloadWork === "function";
      if (btn.dataset.artifactKind === "image" && typeof openWorkLightbox === "function") {
        try {
          const src = await loadDeskImage(w);
          if (src) {
            openWorkLightbox({
              title: w.title || "画作",
              subtitle: w.path || w.url || "",
              mode: "image",
              src,
              onShare: canShare ? () => perform({ umo: s.umo, action: "work_to_outbox", id: w.id }) : null,
              onDownload: canDl ? () => downloadWork(s, w) : null,
            });
            return;
          }
        } catch {}
        tab("works");
      } else if (typeof openWorkLightbox === "function") {
        try {
          const res = await api("POST", "action", { umo: s.umo, action: "work_read", id: w.id });
          const text = res?.content || "（空文件）";
          openWorkLightbox({
            title: w.title || "手稿",
            subtitle: `${text.length} 字符`,
            mode: "text",
            content: text,
            onShare: canShare ? () => perform({ umo: s.umo, action: "work_to_outbox", id: w.id }) : null,
            onDownload: canDl ? () => downloadWork(s, w) : null,
          });
        } catch {
          tab("works");
        }
      } else {
        tab("works");
      }
    };
  });
}

function renderMetrics(list) {
  const projects = list.flatMap(item => item.state.projects || []);
  const pending = list.reduce((count, item) => count + (item.state.outbox || []).filter(entry => entry.status === "pending").length, 0);
  const active = list.filter(item => item.running).length;
  const speakList = list.filter(item => item.state.next_speak_at);
  const speakAt = speakList.map(item => item.state.next_speak_at).sort((a, b) => a - b)[0] || 0;
  const cards = [
    ["people", "accent", "陪伴对象", list.length, "settings", ""],
    ["pulse", active ? "ok" : "", "正在行动", active, "activity", ""],
    ["clock", speakList.length ? "accent" : "", "主动开口计划", speakList.length, "plans", speakAt ? soonText(speakAt) : "暂无安排"],
    ["folder", "accent", "进行中项目", projects.filter(item => item.status === "active").length, "plans", ""],
    ["outbox", pending ? "gold" : "", "待分享作品", pending, "works", ""],
  ];
  if (!changed("metrics", cards)) return;
  $("metrics").innerHTML = cards.map(([icon, tone, label, value, jump, help]) =>
    `<div class="stat" data-tone="${tone}" data-jump="${jump}" role="button" tabindex="0" title="前往${escapeHTML(TAB_LABELS[jump] || label)}">
      <span class="stat-icon">${metricIcon(icon)}</span>
      <div class="stat-body"><b>${value}</b><span class="stat-label">${label}</span>${help ? `<small>${escapeHTML(help)}</small>` : ""}</div>
    </div>`
  ).join("");
  $("metrics").querySelectorAll("[data-jump]").forEach(card => {
    const go = () => { setMeterDrawerOpen(false); tab(card.dataset.jump); };
    card.onclick = go;
    card.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } };
  });
}

function renderSessions(list) {
  const current = activeGlobalUmo || list[0]?.umo || "";
  if (!changed("sessions", [data.enabled, current, list.map(item => [item.umo, item.running, item.state.next_due, item.state.next_speak_at, item.state.next_speak_reason, item.state.speak_wish, item.state.speak_wish_at, item.state.speak_wish_kept, item.state.future_task, item.state.last_error, item.state.pause_until, item.state.last_turn?.status])])) return;
  const unresolved = (data.config.targets || []).length && !list.length;
  const host = $("sessions");
  host.innerHTML = list.map(session => {
    const label = displayName(session);
    const avatar = (label || "伴").slice(0, 1);
    const paused = session.state.pause_until > Date.now() / 1000;
    const status = session.running ? ["行动中", "accent"] : data.enabled && !paused ? ["等待心跳", "ok"] : ["已暂停", "warn"];
    const next = session.state.next_due ? timeShort(session.state.next_due) : "尚未安排";
    const nextState = soonText(session.state.next_due);
    const speakAt = session.state.next_speak_at;
    const isCurrent = session.umo === current;
    return `<article class="persona-card ${isCurrent ? "is-selected" : ""}" data-focus-umo="${escapeHTML(session.umo)}">
      <div class="persona-head">
        <div class="persona-id">
          <div class="persona-avatar" aria-hidden="true">${escapeHTML(avatar)}</div>
          <div>
            <div class="persona-name">
              <span>${escapeHTML(label)}</span>
              <span class="pill ${status[1]}">${status[0]}</span>
              ${isCurrent ? '<span class="pill dark">当前焦点</span>' : ""}
            </div>
            <div class="persona-sub">${escapeHTML(session.umo)}</div>
          </div>
        </div>
        <div class="actions">
          <button class="btn-small btn-primary" data-action="now" data-umo="${escapeHTML(session.umo)}" ${(!data.enabled || session.running || paused) ? "disabled" : ""} type="button">立即判断</button>
          <button class="btn-small" data-action="stop" data-umo="${escapeHTML(session.umo)}" type="button">结束本轮</button>
          <button class="btn-small" data-open-plan="${escapeHTML(session.umo)}" type="button">计划</button>
        </div>
      </div>
      <div class="item-sub">下次判断 ${next}${nextState ? `（${nextState}）` : ""} · ${escapeHTML(session.state.future_task ? clipText(session.state.future_task, 68) : "没有固定计划，让想法自然发生")}</div>
      ${speakAt ? `<div class="persona-note">她自己约定的开口时间 ${timeShort(speakAt)} · ${soonText(speakAt)}${session.state.next_speak_reason ? " · " + escapeHTML(clipText(session.state.next_speak_reason, 32)) : ""}</div>` : ""}
      ${session.state.speak_wish ? `<div class="persona-wish">心里存着想说的话（${agoText(session.state.speak_wish_at)}记下${session.state.speak_wish_kept ? `，已搁置 ${session.state.speak_wish_kept} 轮` : ""}）· ${escapeHTML(clipText(session.state.speak_wish, 64))}</div>` : ""}
      ${session.state.last_error ? `<div class="hint" data-tone="bad">${escapeHTML(session.state.last_error)}</div>` : ""}
    </article>`;
  }).join("") || `<div class="empty">${unresolved ? "对象平台尚未识别，请在设定中选择 QQ 平台实例。" : "在设定中填入对象 QQ 号，保存后自动持续运行。"}</div>`;

  host.querySelectorAll("[data-focus-umo]").forEach(card => {
    card.onclick = e => {
      if (e.target.closest("button")) return;
      selectGlobalTarget(card.dataset.focusUmo);
    };
  });
}

function renderUsage() {
  const session = selectedSession("overview-target");
  const host = $("usage");
  if (!session) {
    host.innerHTML = '<p class="empty">先添加一个陪伴对象。</p>';
    return;
  }
  const usage = session.state.usage || {};
  const config = data.config;
  const pause = session.state.pause_until > Date.now() / 1000;
  const pool = session.pool || {};
  const nightMode = pool.pool === "night";
  const nightStart = String(config.night_window_start_hour ?? 23).padStart(2, "0");
  const nightEnd = String(config.night_window_end_hour ?? 8).padStart(2, "0");
  const nightPercent = config.night_budget_percent ?? 0;
  const poolLine = nightMode
    ? `夜间 ${nightStart}:00–${nightEnd}:00 · 判断 ${pool.checks || 0}/${pool.limit_checks || 0} · 执行 ${pool.rounds || 0}/${pool.limit_rounds || 0} · 工具 ${pool.tools || 0}/${pool.limit_tools || 0} · 发送 ${pool.messages || 0}/${pool.limit_messages || 0}`
    : `白天 · 到 ${nightStart}:00 换成夜间额度（占白天 ${nightPercent}%）`;
  const morning = session.state.morning_report || {};
  const morningLine = !config.morning_report_enabled
    ? "未开启"
    : morning.day
      ? `${morning.day} ${timeShort(morning.at)} 讲过一段（${String(morning.text || "").length} 字）`
      : `每天 ${String(config.morning_report_hour ?? 8).padStart(2, "0")}:00 之后讲一次，今天还没讲`;
  const segmentLine = config.proactive_segmented_reply
    ? `分段发送 · 每段约 ${config.proactive_segment_chars ?? 0} 字 · 间隔 ${config.proactive_segment_interval_ms ?? 0} 毫秒`
    : "一次发一整条";
  const alerts = (session.state.security_alerts || []).filter(text => String(text || "").trim());
  const tokenUsage = session.token_usage_today && typeof session.token_usage_today === "object" ? session.token_usage_today : null;
  const tokenCalls = Number(tokenUsage?.calls || 0);
  const tokenUnknown = Number(tokenUsage?.unknown_calls || 0);
  const tokenTotal = Number(tokenUsage?.total || 0);
  const tokenInput = Number(tokenUsage?.total_input || 0);
  const tokenCached = Number(tokenUsage?.input_cached || 0);
  const tokenOutput = Number(tokenUsage?.output || 0);
  const formatTokens = value => Number(value || 0).toLocaleString("en-US");
  const tokenEmpty = tokenCalls === 0 && tokenUnknown === 0;
  const signature = [session.umo, usage, tokenUsage, pool, morning, alerts, session.state.pause_until, session.state.pause_mode, session.state.available_tool_names, session.state.available_skill_names, config.daily_check_limit, config.daily_round_limit, config.daily_tool_limit, config.daily_message_limit, config.split_night_budget, config.night_window_start_hour, config.night_window_end_hour, config.night_budget_percent, config.morning_report_enabled, config.morning_report_hour, config.proactive_segmented_reply, config.proactive_segment_chars, config.proactive_segment_interval_ms];
  if (!changed("usage", signature)) return;

  const pct = (u, l) => l > 0 ? Math.min(100, Math.round((Number(u || 0) / Number(l)) * 100)) : 0;
  const meters = [
    ["判断次数", usage.checks || 0, config.daily_check_limit],
    ["执行回合", usage.rounds || 0, config.daily_round_limit],
    ["工具调用", usage.tools || 0, config.daily_tool_limit],
    ["发送尝试", usage.messages || 0, config.daily_message_limit],
  ];

  const tokenCard = `
    <div class="token-usage-card">
      <div class="token-usage-head">
        <span class="hint">今日 Token 用量</span>
        <b class="token-usage-total">${tokenEmpty ? "今日暂无记录" : formatTokens(tokenTotal)}</b>
      </div>
      ${tokenEmpty ? "" : `
        <div class="token-usage-breakdown">
          <span>输入 <b>${formatTokens(tokenInput)}</b>（其中缓存输入 <b>${formatTokens(tokenCached)}</b>）</span>
          <span>输出 <b>${formatTokens(tokenOutput)}</b></span>
        </div>`}
      ${tokenUnknown > 0 ? `<p class="hint token-usage-warn">有 ${tokenUnknown} 次调用未返回用量，合计仅含已知用量</p>` : ""}
    </div>
  `;

  host.innerHTML = `
    <p class="hint">${escapeHTML(usage.day || "今日")} · 判断 ${usage.checks || 0}/${config.daily_check_limit || "∞"} · 执行 ${usage.rounds || 0}/${config.daily_round_limit || "∞"} · 工具 ${usage.tools || 0}/${config.daily_tool_limit || "∞"} · 发送尝试 ${usage.messages || 0}/${config.daily_message_limit || "∞"} · 失败 ${usage.failures || 0}</p>
    <div class="quota-grid">
      ${meters.map(([name, used, limit]) => `
        <div class="quota-meter">
          <div class="quota-meter-head"><span>${name}</span><b>${used}/${limit || "∞"}</b></div>
          <div class="quota-track"><div class="quota-fill" style="width:${pct(used, limit)}%"></div></div>
        </div>`).join("")}
    </div>
    ${tokenCard}
    <div class="pause-strip">
      <div class="row wrap">
        <span class="pill ${pause ? "warn" : "ok"}">${pause ? (session.state.pause_mode === "messages" ? "仅免打扰" : "全部暂停") : "正常运行"}</span>
        <span class="hint">${pause ? `暂停至 ${timeText(session.state.pause_until)}` : "当前允许自主陪伴与开口"}</span>
      </div>
      <div class="actions">
        <button class="btn-small" data-pause="all" type="button">暂停全部 1 小时</button>
        <button class="btn-small" data-pause="messages" type="button">仅免打扰 1 小时</button>
        <button class="btn-small" data-pause="custom" type="button">自定义</button>
        <button class="btn-small btn-primary" data-pause="resume" type="button">恢复运行</button>
      </div>
    </div>
    <div class="kv">
      <div class="kv-item"><span class="hint">额度池</span><b>${escapeHTML(poolLine)}</b></div>
      <div class="kv-item"><span class="hint">晨间记录</span><b>${escapeHTML(morningLine)}</b></div>
      <div class="kv-item kv-wide"><span class="hint">发送方式</span><b>${escapeHTML(segmentLine)}</b></div>
    </div>
    ${morning.text ? `<details class="work"><summary><span class="work-kind">晨间</span><span class="work-title">${escapeHTML(morning.day || "")} 早上讲过的那段话</span><span class="work-meta">${String(morning.text).length} 字</span></summary><div class="work-detail"><pre class="text-preview">${escapeHTML(morning.text)}</pre></div></details>` : ""}
    ${alerts.length ? `<div class="persona-note is-wish"><p class="hint">读到可疑内容，原文只留了摘要：</p>${alerts.slice(-3).map(text => `<p class="hint">${escapeHTML(clipText(String(text), 90))}</p>`).join("")}</div>` : ""}
    <details class="work"><summary><span class="work-kind">本轮</span><span class="work-title">可用工具与技能</span><span class="work-meta">${(session.state.available_tool_names || []).length} 工具 · ${(session.state.available_skill_names || []).length} 技能</span></summary><div class="work-detail"><div class="stack tight"><p class="hint">工具：${escapeHTML((session.state.available_tool_names || []).join("、") || "尚无记录")}</p><p class="hint">技能：${escapeHTML((session.state.available_skill_names || []).join("、") || "尚无记录")}</p></div></div></details>
  `;
  host.querySelectorAll("[data-pause]").forEach(button => {
    button.onclick = async () => {
      let mode = button.dataset.pause, minutes = 60;
      if (mode === "resume") { perform({ umo: session.umo, action: "resume" }); return; }
      if (mode === "custom") {
        const value = await pagePrompt("暂停多少分钟？1～10080", "120");
        if (value === null) return;
        minutes = Number(value);
        if (!Number.isInteger(minutes) || minutes < 1 || minutes > 10080) { notice("请输入 1～10080 的整数分钟。", "bad"); return; }
        mode = await pageChoose("选择暂停方式", [{ label: "只暂停消息", value: "messages" }, { label: "暂停全部行动", value: "all" }]);
        if (mode === null) return;
      }
      perform({ umo: session.umo, action: "pause", mode, minutes });
    };
  });
}

function renderActivity() {
  const session = selectedSession("activity-target");
  const host = $("activity-content");
  if (!session) { host.innerHTML = '<div class="empty">先添加一个陪伴对象。</div>'; return; }
  const signature = [session.umo, activityFilter, session.state.events, session.state.journal, session.state.last_turn, session.state.evidence, session.state.stalls, session.state.comfyui_observation, session.state.progress, session.state.template_mcp_status, session.state.memory_status, session.state.memory_write_status, session.state.memory_provider, session.state.perspective_memory_status, session.state.livingmemory_status];
  if (!changed("activity", signature)) return;

  const events = session.state.events || [];
  const allJournal = [...(session.state.journal || [])].reverse().slice(0, 40);
  const journal = allJournal.filter(item => {
    const act = String(item.action || "");
    if (activityFilter === "speak") return /^(speak|wish)_|chat|dispatched/.test(act);
    if (activityFilter === "work") return /create|tool|work_saved/.test(act);
    if (activityFilter === "silent") return /silent|wait|deferred|blocked|failed/.test(act);
    return true;
  });
  const turn = session.state.last_turn || {};
  const progress = session.state.progress || {};
  const phases = { preparing: "准备会话", checking: "检查条件", deciding: "选择行动", executing: "执行任务", tool: "调用工具", sending: "提交消息", idle: "等待下一轮" };
  const fields = { trigger: "触发", action: "选择", task: "目标", reason: "依据", summary: "摘要", blocked_reason: "受阻", no_message_reason: "未发消息", error: "错误", verification: "核验", project_update_warning: "项目更新提示", continuation_status: "续行安排" };
  const verificationLabels = { verified: "已核实", unverified: "未核实", unexecuted: "未执行", observed: "已观察", failed: "失败" };
  const filterTabs = [["all", `全部 ${allJournal.length}`], ["speak", "开口与念头"], ["work", "创作与工具"], ["silent", "沉默与异常"]];
  const turnStatusText = turn.status === "completed"
    ? (turn.continuation_scheduled ? "本轮结束 · 已安排续行" : turn.manual_task_pending ? "本轮结束 · 任务保留" : "本轮结束")
    : (labels[turn.status] || turn.status || "暂无");

  host.innerHTML = `
    <div class="diary-layout">
      <!-- 左侧：实体暖白手写信纸「最近一次的念头」 -->
      <aside class="diary-letter-col">
        <article class="diary-letter">
          <div class="diary-letter-head">
            <span class="diary-kicker">LATEST THOUGHT · 最近一轮</span>
            <span class="pill ${turn.status === "completed" ? "ok" : turn.status === "failed" ? "bad" : ""}">${escapeHTML(turnStatusText)}</span>
          </div>

          <h3 class="diary-letter-title">${session.running ? "正在行动 · " + escapeHTML(phases[progress.phase] || "启动中") : escapeHTML(turn.task || "这一轮安静度过")}</h3>

          <p class="diary-letter-summary">${escapeHTML(session.running && progress.detail ? progress.detail : (turn.summary || "还没有完成过一轮判断，她正安静守在窗边。"))}</p>

          ${turn.reason ? `<blockquote class="diary-letter-reason"><span>思考依据</span>${escapeHTML(turn.reason)}</blockquote>` : ""}

          <dl class="diary-meta-dl">
            ${Object.entries(fields)
              .filter(([key]) => !["task", "summary", "reason"].includes(key) && turn[key] !== undefined && turn[key] !== "")
              .map(([key, label]) => `<div><dt>${label}</dt><dd>${escapeHTML(key === "verification" ? (verificationLabels[turn[key]] || turn[key]) : (labels[turn[key]] || turn[key]))}</dd></div>`).join("")}
          </dl>

          ${turn.verification_reason ? `<p class="diary-letter-foot">${escapeHTML(turn.verification_reason)}</p>` : ""}
          ${turn.execution_contract ? `<details class="work diary-sub"><summary><span class="work-kind">契约</span><span class="work-title">本轮执行步骤</span><span class="work-meta">${(turn.execution_contract.steps || []).length} 步</span></summary><div class="work-detail"><div class="stack tight">${(turn.execution_contract.steps || []).map(step => `<p class="hint">${escapeHTML(step.goal)} · 工具 ${escapeHTML((step.tools || []).join("、") || "无")} · ${escapeHTML(step.criterion || step.accept || "")}</p>`).join("")}</div></div></details>` : ""}
        </article>

        ${events.length ? `<section class="diary-events">
          <span class="scene-kicker">PENDING · 待处理事件</span>
          ${events.map(item => `<div class="diary-event-row"><span class="mono">${escapeHTML(item.source)}</span><p>${escapeHTML(item.text)}</p></div>`).join("")}
        </section>` : ""}

        <details class="panel diary-tech">
          <summary><span>凭据与连接记录</span><span class="hint">${(session.state.evidence || []).length} 凭据 · ${Object.keys(session.state.stalls || {}).length} 暂缓</span></summary>
          <div class="panel-body stack tight">
            ${(session.state.evidence || []).slice(-10).reverse().map(item => `<p class="hint">${timeText(item.at)} · ${escapeHTML(item.source)} · ${escapeHTML(item.text)}</p>`).join("") || '<p class="hint">暂无凭据。</p>'}
            ${Object.entries(session.state.stalls || {}).map(([key, item]) => `<p class="hint">${escapeHTML(key.split(":")[0])} · 同一失败 ${item.count} 次 · ${escapeHTML(item.reason)}${item.until > Date.now() / 1000 ? " · 暂缓至 " + timeText(item.until) : ""}</p>`).join("")}
            ${session.state.comfyui_observation ? `<p class="hint">ComfyUI ${timeText(session.state.comfyui_observation.checked_at)} · ${escapeHTML(session.state.comfyui_observation.url)} · ${escapeHTML(session.state.comfyui_observation.detail)}</p>` : ""}
            <p class="hint">模板工具连接：${escapeHTML(session.state.template_mcp_status || "尚未检查")}</p>
            <p class="hint">记忆联动：${escapeHTML([session.state.memory_status, session.state.perspective_memory_status, session.state.livingmemory_status].filter(Boolean).join(" · ") || "首次行动时检查")}</p>
            <p class="hint">最近记忆写入：${escapeHTML(session.state.memory_write_status || "尚未发送可记录文字")}</p>
          </div>
        </details>
      </aside>

      <!-- 右侧：干净的文学编年体墨迹时间轴 -->
      <section class="diary-stream-col">
        <div class="diary-stream-head">
          <div>
            <span class="scene-kicker">CHRONICLE · 足迹编年</span>
            <h3>最近 ${journal.length} 笔墨迹</h3>
          </div>
          <div class="actions" role="group" aria-label="按行动类型筛选">
            ${filterTabs.map(([id, text]) => `<button type="button" class="chip ${activityFilter === id ? "active" : ""}" data-activity-filter="${id}">${text}</button>`).join("")}
          </div>
        </div>

        ${journal.length ? `<ol class="diary-entries">
          ${journal.map(item => {
            const isSpeak = /^(speak|wish)_/.test(String(item.action || ""));
            return `<li class="diary-entry ${isSpeak ? "is-speak" : ""}">
              <time class="diary-time">${escapeHTML(item.time)}</time>
              <div class="diary-entry-body">
                <span class="pill ${isSpeak ? "accent" : ""}">${escapeHTML(labels[item.action] || item.action)}</span>
                <p>${escapeHTML(item.summary)}</p>
              </div>
            </li>`;
          }).join("")}
        </ol>` : '<div class="empty">这一类筛选下还没有足迹。</div>'}
      </section>
    </div>
  `;

  host.querySelectorAll("[data-activity-filter]").forEach(button => {
    button.onclick = () => {
      activityFilter = button.dataset.activityFilter;
      rendered.activity = "";
      renderActivity();
    };
  });
}

const groups = [
  ["对象与运行",["targets","platform_id","enabled"],"设置谁会收到陪伴消息。"],
  ["陪伴与人格",["companion_integration","livingmemory_integration","perspective_memory_integration","expose_plugin_hooks","proactive_segmented_reply","proactive_segment_chars","proactive_segment_interval_ms","general_execution_contract","task_completion_message","natural_task_closing","extra_prompt"],"调整消息怎么发、任务怎么收尾，以及各自独立的可选适配。"],
  ["节奏与自主性",["manual_task_ttl_minutes","adaptive_frequency","frequency_min_minutes","frequency_max_minutes","interval_minutes","jitter_minutes","continuation_window_minutes","max_rounds","tool_event_wakeup"],"调整多久判断一次，以及一段时间内最多做几轮。"],
  ["自己约定的开口",["self_scheduled_speak","next_speak_min_minutes","next_speak_max_minutes","speak_schedule_limit","speak_wish_ttl_hours"],"调整她能约多远、同时保留几个约定，以及没说出口的话保留多久。"],
  ["夜间与晨间",["split_night_budget","night_window_start_hour","night_window_end_hour","night_budget_percent","morning_report_enabled","morning_report_hour","morning_report_min_gap_hours","morning_report_max_chars","morning_report_timeout_seconds"],"为夜间单独计算额度，或让她早上讲讲昨晚发生了什么。"],
  ["记忆与整理",["chat_planning","preference_stale_days","notes_prompt_chars","activity_half_life_days","action_digest_chars","external_text_chars"],"调整怎么从聊天整理计划、主动轮参考多少便签、多久复核偏好，以及读多少外部文字。"],
  ["每日预算 · 每个对象独立",["ignore_budget_while_active","daily_check_limit","daily_round_limit","daily_tool_limit","daily_message_limit"],"分别限制每天判断、行动、调用工具和尝试发消息的次数。"],
  ["工具、超时与上下文",["max_tool_calls","max_agent_steps","turn_timeout_seconds","tool_timeout_seconds","recent_chat_grace_seconds","history_messages","history_chars","memory_timeout_seconds","allowed_tools","check_comfyui_each_round","comfyui_url","template_mcp_server"],"控制每轮能用哪些工具、等多久，以及参考多少聊天内容。"],
  ["文件与命令",["file_tools_enabled","file_tools_root","file_tools_extra_read_roots","file_tools_snapshot_before_write","allow_shell_commands","shell_command_timeout"],"设置可访问的本机目录、写入前备份，以及是否允许执行命令。"],
  ["条件查询与作品目录",["condition_query_tools","condition_file_roots","work_library_roots"],"设置可只读检查的服务和目录，以及去哪里找已有作品。"],
  ["高级 · 发送守卫",["state_claim_guard","tool_work_message","delivery_tools","action_memory_write","pending_message_ttl_hours"],"调整发送前怎么检查消息，以及暂时没发出的内容怎么处理。"],
  ["高级 · DSH 集成",["dsh_enabled","dsh_command","dsh_home","dsh_working_dir","dsh_timeout","dsh_snapshot_before_task","dsh_snapshot_keep","dsh_max_result_chars","dsh_max_concurrency","dsh_api_key","dsh_base_url"],"只在需要连接本机 DSH 时配置；不使用就保持关闭。"],
];

const names = {
  enabled: "持续运行", targets: "对象 QQ 号", platform_id: "QQ 平台实例",
  companion_integration: "可选适配我会永远陪着你", livingmemory_integration: "适配 LivingMemory",
  perspective_memory_integration: "适配拾光印象",
  expose_plugin_hooks: "对外暴露插件钩子",
  proactive_segmented_reply: "她的消息分段发送",
  proactive_segment_chars: "每段最多 / 字",
  proactive_segment_interval_ms: "两段之间间隔 / 毫秒",
  general_execution_contract: "执行契约",
  task_completion_message: "完成时交代一句", natural_task_closing: "允许自然收尾",
  check_comfyui_each_round: "每轮检查 ComfyUI", comfyui_url: "ComfyUI 地址",
  template_mcp_server: "模板 MCP 服务", manual_task_ttl_minutes: "手动任务有效期 / 分钟",
  adaptive_frequency: "自主调整间隔", frequency_min_minutes: "最短间隔 / 分钟",
  frequency_max_minutes: "最长间隔 / 分钟", interval_minutes: "基础检查间隔 / 分钟",
  self_scheduled_speak: "自己约定开口时间", next_speak_min_minutes: "开口约定最短 / 分钟",
  next_speak_max_minutes: "开口约定最长 / 分钟",
  speak_schedule_limit: "同时保留的开口约定数", speak_wish_ttl_hours: "想说的话保留 / 小时",
  split_night_budget: "夜里单独算一份额度",
  night_window_start_hour: "夜里从几点算起",
  night_window_end_hour: "夜里到几点结束",
  night_budget_percent: "夜间额度占白天 / 百分比",
  morning_report_enabled: "早上先讲一遍昨晚",
  morning_report_hour: "几点算早上",
  morning_report_min_gap_hours: "两次至少隔 / 小时",
  morning_report_max_chars: "这段最多 / 字",
  morning_report_timeout_seconds: "生成超时 / 秒",
  preference_stale_days: "偏好多久算过时 / 天",
  notes_prompt_chars: "主动轮参考便签上限 / 字",
  activity_half_life_days: "活跃统计多久淡化一半 / 天",
  action_digest_chars: "做事摘要最多 / 字",
  external_text_chars: "外部文本最多 / 字",
  jitter_minutes: "随机浮动 / 分钟", continuation_window_minutes: "短时续行窗口 / 分钟",
  max_rounds: "每个窗口最多回合", chat_planning: "从日常聊天整理计划",
  tool_event_wakeup: "工具返回触发事件", extra_prompt: "额外行为偏好",
  allowed_tools: "限定可用工具", ignore_budget_while_active: "窗口内忽略每日预算",
  daily_check_limit: "每日判断上限", daily_round_limit: "每日执行回合上限",
  daily_tool_limit: "每日工具调用上限", daily_message_limit: "每日发送尝试上限",
  max_tool_calls: "单回合工具上限", max_agent_steps: "单回合模型步骤上限",
  turn_timeout_seconds: "回合超时 / 秒", tool_timeout_seconds: "工具超时 / 秒",
  recent_chat_grace_seconds: "新消息保护 / 秒", history_messages: "上下文消息条数",
  history_chars: "上下文总字符数", memory_timeout_seconds: "记忆读取超时 / 秒",
  condition_query_tools: "只读查询工具", condition_file_roots: "允许检查的目录",
  work_library_roots: "补充作品目录",
  file_tools_enabled: "允许她读写文件",
  file_tools_root: "文件工具根目录",
  file_tools_extra_read_roots: "额外可读目录",
  file_tools_snapshot_before_write: "改文件前先留快照",
  allow_shell_commands: "允许执行命令",
  shell_command_timeout: "命令超时 / 秒",
  dsh_snapshot_before_task: "接任务前留快照",
  dsh_snapshot_keep: "保留几份快照",
};

function updateSettingsDirtyBar(isDirty) {
  const bar = $("settings-sticky-bar");
  const text = $("settings-sticky-status");
  if (!bar || !text) return;
  bar.classList.toggle("is-dirty", Boolean(isDirty));
  text.textContent = isDirty ? "有未保存的参数修改，点击右侧立即生效" : "所有设定已同步，保存后无需重启";
}

function applySettingsSearch(form, rawQuery) {
  settingsSearchQuery = rawQuery || "";
  const query = settingsSearchQuery.trim().toLocaleLowerCase();
  const advanced = form.querySelector(".settings-advanced");
  const groupsEls = [...form.querySelectorAll(".settings-group")];
  let matchedFields = 0;
  let matchedGroups = 0;

  groupsEls.forEach(group => {
    const controls = [...group.querySelectorAll(".field, .check")];
    let groupHit = false;
    controls.forEach(ctrl => {
      const hay = (ctrl.dataset.searchText || "").toLocaleLowerCase();
      const visible = !query || hay.includes(query);
      ctrl.classList.toggle("is-search-hidden", !visible);
      if (visible) { groupHit = true; matchedFields += 1; }
    });
    const groupTitle = (group.dataset.groupTitle || "").toLocaleLowerCase();
    if (query && groupTitle.includes(query)) {
      controls.forEach(ctrl => ctrl.classList.remove("is-search-hidden"));
      groupHit = true;
      matchedFields += controls.length;
    }
    group.classList.toggle("is-search-hidden", Boolean(query) && !groupHit);
    if (groupHit) matchedGroups += 1;
    if (query && groupHit) group.open = true;
  });

  if (query && advanced) advanced.open = true;
  const counter = $("settings-search-count");
  if (counter) counter.textContent = query ? `命中 ${matchedGroups} 组 · ${matchedFields} 项` : "";
}

function fieldHTML(key, options = {}) {
  const spec = data.schema[key];
  if (!spec) return "";
  const title = options.title || names[key] || String(spec.description || key).split(/[（(]/)[0];
  const description = options.description || spec.description || "";
  const searchData = escapeHTML(`${title} ${key} ${description}`);
  if (key === "dsh_api_key") {
    return `<label class="field" data-search-text="${searchData}"><span>${escapeHTML(title)}</span><input data-config="${key}" type="password" autocomplete="new-password" maxlength="10000" spellcheck="false" placeholder="留空保持不变"><span class="hint">仅填写新密钥；留空保持不变。</span></label>`;
  }
  const value = data.config[key];
  const hint = description === title || !description ? "" : `<span class="hint">${escapeHTML(description)}</span>`;
  if (spec.type === "bool") {
    return `<label class="check" data-search-text="${searchData}"><input type="checkbox" data-config="${key}" ${value ? "checked" : ""}><span><strong>${escapeHTML(title)}</strong>${hint}</span></label>`;
  }
  let input;
  if (key === "platform_id") {
    const platforms = options.platforms || [];
    input = `<select data-config="${key}"><option value="">${platforms.length === 1 ? "自动使用唯一的 QQ 平台" : "自动识别（仅有一个 QQ 平台时有效）"}</option>${platforms.map(item => `<option value="${escapeHTML(item.id)}" ${value === item.id ? "selected" : ""}>${escapeHTML(item.id)}</option>`).join("")}${value && !platforms.some(item => item.id === value) ? `<option selected value="${escapeHTML(value)}">${escapeHTML(value)}（当前不可用于 QQ 号）</option>` : ""}</select>`;
  } else if (spec.type === "list" || spec.type === "text") {
    input = `<textarea data-config="${key}" ${spec.type === "text" ? 'maxlength="10000"' : ""} ${key === "targets" ? 'rows="2" spellcheck="false" placeholder="例如：123456789"' : ""}>${escapeHTML(Array.isArray(value) ? value.join("\n") : value)}</textarea>`;
  } else {
    input = `<input data-config="${key}" type="${spec.type === "int" ? "number" : "text"}" ${spec.type === "int" ? 'min="0" max="100000"' : ""} value="${escapeHTML(value)}">`;
  }
  return `<label class="field${["list", "text"].includes(spec.type) ? " wide" : ""}" data-search-text="${searchData}"><span>${escapeHTML(title)}</span>${input}${hint}</label>`;
}

function renderSettings() {
  const host = $("config-fields");
  if (!host || !data?.schema) return;
  const opened = new Set([...host.querySelectorAll("details[data-settings-section][open]")].map(section => section.dataset.settingsSection));
  const [[title, basicKeys, lead], ...advancedGroups] = groups;
  const platforms = (data.platforms || []).filter(item => item.name === "aiocqhttp");
  const platform = data.config.platform_id;
  const unavailable = Boolean(platform && !platforms.some(item => item.id === platform));
  const showPlatform = platforms.length > 1 || (platforms.length === 1 && unavailable);
  const targetCount = (data.config.targets || []).length;
  const [targetsKey, platformIdKey, enabledKey] = basicKeys;
  const platformField = data.schema[platformIdKey] ? fieldHTML(platformIdKey, {
    title: showPlatform ? "02 · 选择 QQ 平台" : "QQ 平台实例",
    description: "选择由哪个 QQ 机器人发送陪伴消息。填完整私聊会话 ID 时，不需要选。",
    platforms,
  }) : "";
  const platformNote = !platforms.length
    ? "未检测到 QQ 平台。使用 QQ 号前，请先在 AstrBot 添加并启用 OneBot 平台。"
    : showPlatform
      ? unavailable ? "上次选择的 QQ 平台当前不可用，请改选。" : "检测到多个 QQ 平台。使用 QQ 号时，请选择一个。"
      : platform ? `QQ 平台：${platform}` : `将自动使用 QQ 平台：${platforms[0].id}`;

  const visibleAdvanced = advancedGroups
    .map(([groupTitle, keys, description]) => [groupTitle, keys.filter(key => data.schema[key]), description])
    .filter(([, present]) => present.length > 0);

  host.innerHTML = `
    <div class="calib-workbench">
      <!-- 顶部：居中搜素胶囊 + 快捷分类胶片条（彻底取代传统 SaaS 左侧菜单栏） -->
      <div class="calib-bar">
        <div class="calib-search-pill">
          <svg class="icon" viewBox="0 0 18 18"><circle cx="8" cy="8" r="5"/><path d="m12 12 3.5 3.5"/></svg>
          <input id="settings-search" class="settings-search-input" type="search" value="${escapeHTML(settingsSearchQuery)}" placeholder="搜索任意调校项（例如：夜间 / 晨间 / 分段 / 预算 / ComfyUI）…" aria-label="搜索配置项">
          <span id="settings-search-count" class="hint" aria-live="polite"></span>
        </div>
        <div class="actions">
          <button id="settings-expand-all" class="btn-small" type="button">展开全部抽屉</button>
          <button id="settings-collapse-all" class="btn-small" type="button">合上抽屉</button>
        </div>
      </div>

      <nav class="calib-pills" aria-label="配置分组导航">
        <button type="button" class="calib-pill active" data-nav-target="settings-sec-setup"><span>00 · ${escapeHTML(title)}</span></button>
        ${visibleAdvanced.map(([groupTitle, present], idx) => `<button type="button" class="calib-pill" data-nav-target="settings-grp-${escapeHTML(present[0])}"><span>${String(idx + 1).padStart(2, "0")} · ${escapeHTML(groupTitle)}</span><em>${present.length}</em></button>`).join("")}
      </nav>

      <!-- 核心实体暖白卡片：第一步只填对象，像一张贴在画室门上的入住名片 -->
      <section class="calib-paper-card settings-setup" id="settings-sec-setup">
        <div class="calib-paper-left">
          <span class="paper-kicker">ESSENTIAL SETUP · 画室门牌</span>
          <h3>${escapeHTML(title)}</h3>
          <p class="calib-paper-lead">${escapeHTML(lead)}</p>
          <span class="pill ${targetCount ? "accent" : ""}">${targetCount ? `已保存 ${targetCount} 个对象` : "尚未添加对象"}</span>
        </div>

        <div class="calib-paper-right">
          <div class="settings-targets">${data.schema[targetsKey] ? fieldHTML(targetsKey, {
            title: "01 · 添加对象 QQ 号",
            description: "每行填一个 QQ 号；也可以直接填完整私聊会话 ID。",
          }) : ""}</div>
          ${showPlatform ? platformField : ""}
          <p class="calib-paper-note">${escapeHTML(platformNote)}${data.config.enabled === false ? " · 自主陪伴已关闭" : ""}</p>
          <details class="panel settings-runtime">
            <summary><span>运行开关与平台选项</span></summary>
            <div class="panel-body stack">${data.schema[enabledKey] ? fieldHTML(enabledKey) : ""}${showPlatform ? "" : platformField}</div>
          </details>
          <div class="calib-paper-actions">
            <span class="calib-paper-hint">修改后立即生效，无需重启 AstrBot。</span>
            <button id="save-settings" class="btn-rose" data-settings-save type="submit">保存设置</button>
          </div>
        </div>
      </section>

      <!-- 进阶参数柜：大标题抽屉式陈列 -->
      <details class="panel settings-advanced calib-cabinet">
        <summary><span class="settings-summary"><strong>更多设置 · 画室精调参数柜</strong><span class="hint">全部 ${visibleAdvanced.length} 组参数均已有柔和默认值；点上方编号胶囊或搜索直接拉开对应抽屉。</span></span><span class="pill gold">${visibleAdvanced.length} 组抽屉</span></summary>
        <div class="settings-advanced-body calib-drawer-grid">
          ${visibleAdvanced.map(([groupTitle, present, description], idx) => `
            <details class="panel settings-group" id="settings-grp-${escapeHTML(present[0])}" data-settings-section="${escapeHTML(present[0])}" data-group-title="${escapeHTML(groupTitle)}"${opened.has(present[0]) ? " open" : ""}>
              <summary><span class="settings-summary"><strong>${String(idx + 1).padStart(2, "0")} · ${escapeHTML(groupTitle)}</strong><span class="hint">${escapeHTML(description)}</span></span><span class="pill">${present.length} 项</span></summary>
              <div class="panel-body field-grid">${present.map(key => fieldHTML(key)).join("")}</div>
            </details>`).join("")}
          <div class="settings-save-row">
            <span class="hint">折叠中的修改也会一起保存。</span>
            <button class="btn-rose" data-settings-save type="submit">保存全部设置</button>
          </div>
        </div>
      </details>

      <div class="settings-sticky-bar" id="settings-sticky-bar">
        <div class="sticky-status">
          <span class="sticky-dot" aria-hidden="true"></span>
          <span id="settings-sticky-status">所有设定已同步，保存后无需重启</span>
        </div>
        <button class="btn-rose btn-small" data-settings-save type="submit">保存全部设定</button>
      </div>
    </div>
  `;

  loadedForm = true;
  updateSettingsDirtyBar(dirty);

  const searchInput = $("settings-search");
  if (searchInput) searchInput.oninput = () => applySettingsSearch(host, searchInput.value);
  const expandAll = $("settings-expand-all");
  if (expandAll) expandAll.onclick = () => {
    const adv = host.querySelector(".settings-advanced");
    if (adv) adv.open = true;
    host.querySelectorAll(".settings-group").forEach(el => { el.open = true; });
  };
  const collapseAll = $("settings-collapse-all");
  if (collapseAll) collapseAll.onclick = () => {
    host.querySelectorAll(".settings-group").forEach(el => { el.open = false; });
  };
  host.querySelectorAll("[data-nav-target]").forEach(btn => {
    btn.onclick = () => {
      host.querySelectorAll("[data-nav-target]").forEach(item => item.classList.toggle("active", item === btn));
      const targetId = btn.dataset.navTarget;
      const el = $(targetId);
      if (!el) return;
      if (targetId !== "settings-sec-setup") {
        const adv = host.querySelector(".settings-advanced");
        if (adv) adv.open = true;
        if ("open" in el) el.open = true;
      }
      if (typeof el.scrollIntoView === "function") el.scrollIntoView({ behavior: "smooth", block: "start" });
    };
  });
  if (settingsSearchQuery) applySettingsSearch(host, settingsSearchQuery);
}

function renderView(name) {
  if (!data) return;
  const list = sessions();
  if (name === "overview") { renderHeroStage(list); renderDeskArtifacts(list); renderMetrics(list); renderSessions(list); renderUsage(); }
  if (name === "plans" && !planDirty && !activePageDialogs) renderPlans();
  if (name === "works") renderWorks();
  if (name === "activity") renderActivity();
  if (name === "settings" && !dirty) renderSettings();
}

function render() {
  const list = sessions();
  fillTargets(list);
  renderHeroStage(list);
  renderDeskArtifacts(list);
  renderMetrics(list);
  renderSessions(list);
  renderView(activeTab);
  renderUsage();
  if (!loadedForm) renderSettings();
}

async function refresh() {
  if (busy || refreshing || activePageDialogs) return;
  refreshing = true;
  try {
    data = await api("GET", "snapshot");
    if (data.ui_revision && data.ui_revision !== "ui-3.1") notice("网页已更新，但后台仍是旧版接口，请重载「爱：我只在乎你」插件后再刷新。", "bad");
    if (!activePageDialogs) render();
    const updated = $("updated-at");
    if (updated) updated.textContent = "更新于 " + new Date().toLocaleTimeString("zh-CN");
    const running = sessions().some(s => s.running);
    setStatusPill(
      data.enabled ? (running ? "正在行动" : "心跳已启用") : "已暂停",
      data.enabled ? "ok" : ""
    );
    const version = $("ui-version");
    if (version && data.ui_revision) version.textContent = "界面版本 " + data.ui_revision;
    if (connectionFailed) {
      notice("连接已恢复，状态已更新。", "ok");
      connectionFailed = false;
    }
  } catch (error) {
    connectionFailed = true;
    notice("读取失败：" + error.message + "；当前显示上次成功读取的数据。", "bad");
    setStatusPill("连接失败", "bad");
  } finally {
    refreshing = false;
  }
}

async function perform(body) {
  if (busy) return;
  busy = true;
  const buttons = [...document.querySelectorAll("button:not(:disabled)")];
  buttons.forEach(button => { button.disabled = true; });
  try {
    const result = await api("POST", "action", body);
    if (["work_finalize_draft", "work_restore_version"].includes(body.action) && result?.saved !== true) {
      throw new Error("未收到保存确认，请刷新核对作品状态");
    }
    if (body.action === "companion_sync" && typeof previewCache !== "undefined") previewCache.clear();
    if (["plan", "conditions"].includes(body.action)) planDrafts.delete(body.action);
    if (body.action === "cancel_plan") { planDrafts.delete("plan"); if ($("plan-editor")) $("plan-editor").value = ""; }
    planDirty = planDrafts.size > 0;
    rendered.plans = "";
    rendered.activity = "";
    rendered.works = "";
    rendered.sessions = "";
    rendered.usage = "";
    if (body.action === "work_finalize_draft") {
      const compilation = result.compilation;
      const prefix = result.chapter === true ? "章节已定稿" : "草稿已定稿";
      const detail = compilation?.status === "updated" ? `；合订已更新${compilation.chapters ? `（${compilation.chapters} 章）` : ""}`
        : compilation?.status === "not_ready" ? "；尚未生成合订"
        : compilation?.status === "unchanged" ? "；现有合订无需更新"
        : compilation?.status === "blocked" ? `；合订未更新${compilation.reason ? "：" + compilation.reason : ""}` : "";
      notice(prefix + detail + "。", compilation?.status === "blocked" ? "warn" : "ok");
    } else notice(
      result.decision ? "预览：" + JSON.stringify(result.decision)
        : body.action === "note_rewrite" ? "已请她重写，原话会保留。"
        : body.action === "companion_sync" ? result.message
        : body.action === "companion_import_works" ? `已导入 ${result.imported || 0} 份，跳过重复作品 ${result.skipped || 0} 份。`
        : body.action === "work_rescan" ? "本地补录 " + result.indexed + " 份文本文件；陪伴库有 " + (result.companion_available || 0) + " 份文本作品可导入。"
        : body.action === "now" ? "已安排自主判断，她可以选择行动或沉默。"
        : body.action === "cancel_plan" ? "临时任务已取消，不再恢复。"
        : body.action === "work_restore_version" ? "已恢复为当前草稿。"
        : "已保存",
      "ok"
    );
  } catch (error) {
    const prefix = body.action === "work_finalize_draft" ? "定稿失败："
      : body.action === "work_restore_version" ? "恢复草稿失败：" : "操作失败：";
    notice(prefix + error.message, "bad");
  } finally {
    busy = false;
    buttons.forEach(button => { button.disabled = false; });
    await refresh();
  }
}

document.querySelectorAll(".tab").forEach(button => {
  button.onclick = () => tab(button.dataset.tab);
});

const tabsNav = document.querySelector(".tabs");
if (tabsNav) {
  tabsNav.addEventListener("keydown", event => {
    const forward = ["ArrowRight", "ArrowDown"].includes(event.key);
    const backward = ["ArrowLeft", "ArrowUp"].includes(event.key);
    if (!forward && !backward && !["Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const tabs = [...document.querySelectorAll(".tab")];
    const index = tabs.indexOf(document.activeElement);
    if (index < 0) return;
    const next = tabs[event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : (index + (forward ? 1 : -1) + tabs.length) % tabs.length];
    next.focus();
    tab(next.dataset.tab);
  });
}

$("refresh").onclick = refresh;
const noticeClose = $("notice-close");
if (noticeClose) noticeClose.onclick = () => { const el = $("notice"); if (el) el.hidden = true; };

const moodToggle = $("mood-toggle");
function applyStudioMood(mood) {
  const isDay = mood === "day";
  if (document.documentElement) {
    if (isDay) document.documentElement.dataset.mood = "day";
    else delete document.documentElement.dataset.mood;
  }
  if (moodToggle) {
    moodToggle.title = isDay ? "切回黄昏画室" : "切换白昼画室";
    moodToggle.innerHTML = isDay
      ? '<svg class="icon" viewBox="0 0 18 18"><path d="M14.2 10.6A5.6 5.6 0 1 1 7.4 3.8a4.4 4.4 0 0 0 6.8 6.8Z"/></svg>'
      : '<svg class="icon" viewBox="0 0 18 18"><circle cx="9" cy="9" r="3.2"/><path d="M9 2v1.6M9 14.4V16M2 9h1.6M14.4 9H16M4.1 4.1l1.1 1.1M12.8 12.8l1.1 1.1M13.9 4.1l-1.1 1.1M5.2 12.8l-1.1 1.1"/></svg>';
  }
}
const MOOD_STORAGE_KEY = "quiet-studio-mood-v8";
try {
  applyStudioMood(window.localStorage ? window.localStorage.getItem(MOOD_STORAGE_KEY) || "day" : "day");
} catch {
  applyStudioMood("day");
}
if (moodToggle) {
  moodToggle.onclick = () => {
    const next = document.documentElement?.dataset?.mood === "day" ? "twilight" : "day";
    applyStudioMood(next);
    try { if (window.localStorage) window.localStorage.setItem(MOOD_STORAGE_KEY, next); } catch {}
  };
}

// 顶部轻时钟（随真实时间轻轻跳动）
function updateAmbientClock() {
  const el = $("ambient-clock");
  if (!el) return;
  const now = new Date();
  const h = now.getHours();
  const phase = h < 6 ? "深夜" : h < 11 ? "晨间" : h < 14 ? "正午" : h < 17 ? "午后" : h < 20 ? "黄昏" : "夜色";
  el.textContent = `${String(h).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")} · ${phase}`;
}
updateAmbientClock();
setInterval(updateAmbientClock, 30000);

// 右侧「刻度与静音」抽屉开关
const meterDrawer = $("meter-drawer");
const meterBackdrop = $("meter-backdrop");
const meterBtn = $("meter-drawer-btn");
const meterClose = $("meter-close");
function setMeterDrawerOpen(open) {
  if (meterDrawer) {
    meterDrawer.classList.toggle("is-open", open);
    meterDrawer.setAttribute("aria-hidden", String(!open));
  }
  if (meterBackdrop) meterBackdrop.hidden = !open;
}
if (meterBtn) meterBtn.onclick = () => setMeterDrawerOpen(true);
if (meterClose) meterClose.onclick = () => setMeterDrawerOpen(false);
if (meterBackdrop) meterBackdrop.onclick = () => setMeterDrawerOpen(false);
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && meterDrawer && meterDrawer.classList.contains("is-open")) setMeterDrawerOpen(false);
});
const globalTarget = $("global-target");
if (globalTarget) globalTarget.onchange = () => selectGlobalTarget(globalTarget.value);
$("overview-target").onchange = () => selectGlobalTarget($("overview-target").value);
$("activity-target").onchange = () => selectGlobalTarget($("activity-target").value);

const manageTargets = $("manage-targets");
if (manageTargets) manageTargets.onclick = () => { setMeterDrawerOpen(false); tab("settings"); };

$("run-diag").onclick = async () => {
  const button = $("run-diag");
  button.disabled = true;
  try {
    const report = await api("GET", "diagnostics");
    $("diag-out").innerHTML = (report.targets || []).map(row => `<div class="stack tight"><p class="mono">${escapeHTML(row.target || row.umo)}</p>${(row.checks || []).map(check => `<div class="row wrap"><span class="pill ${{ ok: "ok", waiting: "warn", error: "bad" }[check.status] || (check.ok ? "ok" : "warn")}">${{ ok: "正常", waiting: "待确认", error: "异常" }[check.status] || (check.ok ? "正常" : "异常")}</span><span>${escapeHTML(check.name)}</span><span class="hint">${escapeHTML(check.detail)}</span></div>`).join("")}</div>`).join("") || '<p class="hint">请先在设定中添加对象。</p>';
    notice(report.note || "自检完成。", "ok");
  } catch (error) {
    notice("自检失败：" + error.message, "bad");
  } finally {
    button.disabled = false;
  }
};

document.addEventListener("click", async event => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.openPlan) {
    if (typeof plansHasUnsaved === "function" && plansHasUnsaved() && !await pageConfirm("当前有未保存的编辑，切换会丢弃，是否继续？")) return;
    syncTargetValue(button.dataset.openPlan);
    tab("plans");
    return;
  }
  if (button.dataset.action) perform({ umo: button.dataset.umo, action: button.dataset.action });
});

const settingsForm = $("config-form");
if (settingsForm) {
  settingsForm.addEventListener("input", event => {
    if (event?.target?.id === "settings-search") return;
    dirty = true;
    updateSettingsDirtyBar(true);
  });
  settingsForm.addEventListener("invalid", event => {
    for (let section = event.target.parentElement; section && section !== event.currentTarget; section = section.parentElement) {
      if (section.tagName === "DETAILS") section.open = true;
    }
  }, true);
  settingsForm.onsubmit = async event => {
    event.preventDefault();
    if (busy || !data) return;
    const form = event.currentTarget;
    const config = {};
    const fields = form.querySelectorAll("[data-config]");
    const buttons = form.querySelectorAll("[data-settings-save]");
    fields.forEach(element => {
      const key = element.dataset.config, type = data.schema[key].type;
      if (key === "dsh_api_key") {
        if (element.value.trim()) config[key] = element.value;
        element.value = "";
        return;
      }
      config[key] = type === "bool" ? element.checked
        : type === "int" ? Number(element.value)
        : type === "list" ? element.value.split(/[\n,，]+/).map(value => value.trim()).filter(Boolean)
        : element.value;
    });
    busy = true;
    buttons.forEach(button => { button.disabled = true; });
    fields.forEach(field => { field.disabled = true; });
    try {
      await api("POST", "config", config);
      dirty = false;
      loadedForm = false;
      updateSettingsDirtyBar(false);
      notice("设置已保存，无需重启。", "ok");
    } catch (error) {
      notice("保存失败：" + error.message, "bad");
    } finally {
      busy = false;
      await refresh();
      buttons.forEach(button => { button.disabled = false; });
      fields.forEach(field => { field.disabled = false; });
    }
  };
}

window.addEventListener("beforeunload", event => {
  if (dirty || (typeof plansHasUnsaved === "function" && plansHasUnsaved())) { event.preventDefault(); event.returnValue = ""; }
});

async function waitForBridge(timeoutMs = 3000) {
  const deadline = Date.now() + timeoutMs;
  while (!window.AstrBotPluginPage && Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  return window.AstrBotPluginPage || null;
}

(async () => {
  try {
    bridge = await waitForBridge();
    if (!bridge) throw new Error("请从 AstrBot 左侧栏打开本页面");
    await bridge.ready();
    await refresh();
    setInterval(() => { if (!document.hidden) refresh(); }, 15000);
  } catch (error) {
    setStatusPill("未连接", "bad");
    notice(error.message, "bad");
  }
})();
