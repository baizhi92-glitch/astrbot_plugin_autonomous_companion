"use strict";
let planDirty = false;
let notesFilter = "all";
let notebookSpread = "letter";
const planDrafts = new Set();

function plansHasUnsaved() { return planDirty; }

function plansSession() {
  return selectedSession("plans-target");
}

// 活跃时间：与后端同一套口径（按小时、工作日与周末分开、样本随时间衰减）。
function describeActivity(entry, settings) {
  const hoursOf = (raw) => {
    const bins = new Array(24).fill(0);
    if (Array.isArray(raw)) {
      for (let hour = 0; hour < 24; hour += 1) {
        const value = Number(raw[hour]);
        bins[hour] = Number.isFinite(value) && value > 0 ? value : 0;
      }
    }
    return bins;
  };
  const source = entry && typeof entry === "object" ? entry : {};
  const weekday = hoursOf(source.weekday);
  const weekend = hoursOf(source.weekend);
  const stamp = Number(source.updated_at || 0);
  const half = Number((settings || {}).activity_half_life_days || 30);
  const elapsed = stamp ? (Date.now() / 1000 - stamp) / 86400 : 0;
  const factor = elapsed > 0 ? Math.pow(0.5, elapsed / Math.max(half, 0.5)) : 1;
  const hours = weekday.map((value, hour) => (value + weekend[hour]) * factor);
  const samples = Number(source.samples || 0);
  const total = hours.reduce((sum, value) => sum + value, 0);
  const note = String(source.note || "");
  const label = samples ? `${samples} 次发言` : "还没有记录";
  if (!(samples >= 6 && total > 0)) {
    const summary = samples
      ? `只有 ${samples} 次发言，还看不出规律。等样本多一点再判断，她不会凭这个猜你在不在。`
      : "还没有足够记录。她不会凭空推测你的作息，也不会拿它当不开口的理由。";
    return { hours, samples, enough: false, label, summary, note };
  }
  const runs = (flags) => {
    const list = flags.reduce((acc, flag, hour) => (flag ? acc.concat(hour) : acc), []);
    if (!list.length) return [];
    if (list.length === 24) return [[0, 23]];
    const groups = [];
    let start = list[0];
    let previous = list[0];
    list.slice(1).forEach((hour) => {
      if (hour === previous + 1) { previous = hour; return; }
      groups.push([start, previous]);
      start = hour;
      previous = hour;
    });
    groups.push([start, previous]);
    if (groups.length > 1 && groups[0][0] === 0 && groups[groups.length - 1][1] === 23) {
      const first = groups.shift();
      const last = groups.pop();
      groups.push([last[0], first[1]]);
    }
    return groups;
  };
  const text = (start, end) => `${String(start).padStart(2, "0")}:00–${String((end + 1) % 24).padStart(2, "0")}:00`;
  const runLength = ([start, end]) => ((end - start + 24) % 24) + 1;
  const runWeight = ([start, end], values) => {
    const span = end >= start ? values.slice(start, end + 1) : values.slice(start).concat(values.slice(0, end + 1));
    return span.reduce((sum, value) => sum + value, 0);
  };
  const rank = (list, values, limit, byLength) => list.slice().sort((a, b) => {
    const left = byLength ? runLength(a) : runWeight(a, values);
    const right = byLength ? runLength(b) : runWeight(b, values);
    return right - left;
  }).slice(0, limit).sort((a, b) => a[0] - b[0]);
  const average = total / 24;
  const active = rank(runs(hours.map((value) => value >= average * 1.6)), hours, 4, false).map(([start, end]) => text(start, end));
  const quiet = rank(runs(hours.map((value) => value <= average * 0.25)), hours, 2, true).map(([start, end]) => text(start, end));
  const parts = [`常在线 ${active.join("、") || "没有明显高峰"}`];
  if (quiet.length) parts.push(`基本不在 ${quiet.join("、")}`);
  return { hours, samples, enough: true, label, summary: `${parts.join("；")}。`, note };
}

function renderPlans() {
  if (activePageDialogs) return;
  planDirty = false;
  planDrafts.clear();
  const s = plansSession();
  const host = $("plans-content");
  if (!s) {
    host.innerHTML = '<div class="empty">先添加一个陪伴对象，手账与纸条会收在这里。</div>';
    return;
  }
  const settings = data.config;
  const projects = s.state.projects || [];
  const workingProjects = projects.filter(project => ["active", "paused"].includes(project.status));
  const projectHistory = projects.filter(project => !workingProjects.includes(project)).reverse();
  const jobs = s.state.long_tasks || [];
  const activeJobs = jobs.filter(job => !["completed", "cancelled"].includes(job.status));
  const finishedJobs = jobs.filter(job => ["completed", "cancelled"].includes(job.status)).reverse();
  const jobTone = status => status === "running" ? "accent" : status === "completed" ? "ok" : status === "failed" ? "bad" : status === "waiting" ? "warn" : "";
  const jobCard = job => `<details class="work nb-subcard" ${["running", "waiting", "failed"].includes(job.status) ? "open" : ""}><summary><span class="work-kind">后台</span><span class="work-title">${escapeHTML(job.title)}</span><span class="pill ${jobTone(job.status)}">${escapeHTML(({queued:"排队中",running:"执行中",waiting:"等待核对",paused:"已暂停",failed:"失败",completed:"已完成",cancelled:"已取消"})[job.status] || job.status)}</span></summary><div class="work-detail stack"><p>${escapeHTML(job.goal)}</p><p class="hint">已推进 ${job.steps} 个阶段 · 尝试 ${job.attempts} 次</p>${job.error ? `<p class="hint" data-tone="bad">${escapeHTML(job.error)}</p>` : ""}<pre class="text-preview">${escapeHTML(job.result || "尚无结果")}</pre><details><summary>阶段记录（${(job.log || []).length}）</summary>${(job.log || []).map(entry => `<p class="hint">${timeText(entry.at)} · ${escapeHTML(entry.summary)}</p>`).join("") || '<p class="hint">暂无阶段记录</p>'}</details><div class="actions">${([...(["queued","running"].includes(job.status) ? ["pause","cancel"] : ["paused","waiting","failed"].includes(job.status) ? ["resume","cancel"] : []), "delete"]).map(op => `<button class="btn-small ${op === "delete" ? "btn-danger" : ""}" data-long-task="${escapeHTML(job.id)}" data-operation="${op}" type="button">${({pause:"暂停",resume:"核对后恢复",cancel:"取消",delete:"删除记录"})[op]}</button>`).join("")}</div></div></details>`;

  const allNotes = Object.entries(s.state.notes || {}).sort((a, b) =>
    Number(b[1].updated_at || b[1].created_at || 0) - Number(a[1].updated_at || a[1].created_at || 0)
  );
  const review = s.state.last_note_review;
  const pendingMessages = Number(s.state.pending_note_messages || 0);
  const reviewParts = [];
  if (settings.enabled === false || settings.chat_planning === false || s.active === false) {
    reviewParts.push("自动整理已关闭");
  } else if (s.state.pause_mode === "all" && s.state.pause_until > Date.now() / 1000) {
    reviewParts.push("自动整理已暂停");
  } else if (pendingMessages) {
    reviewParts.push(`有 ${pendingMessages} 条消息等待整理`);
  }
  if (review && review.at) {
    reviewParts.push(`上次整理 ${timeText(review.at)} · 看过 ${review.messages} 条消息`);
    if (review.added) reviewParts.push(`新增 ${review.added} 条`);
    if (review.updated > review.retracted) reviewParts.push(`更新 ${review.updated - review.retracted} 条`);
    if (review.retracted) reviewParts.push("已将你撤回的内容转为待确认");
    if (review.local) reviewParts.push(`本机补记 ${review.local} 条`);
    if (review.unchanged) reviewParts.push(`${review.unchanged} 条已记过`);
    if (review.semantic) reviewParts.push(`按语义核实 ${review.semantic} 条`);
    if (review.unmatched) reviewParts.push(`${review.unmatched} 条未对上完整原话`);
    if (review.rejected > (review.unmatched || 0)) reviewParts.push(`${review.rejected - (review.unmatched || 0)} 条未确认为长期记录`);
    if (review.check_missing) reviewParts.push("部分内容复核未完成，已用本机规则检查");
    if (review.model_failed) reviewParts.push("模型整理失败，已用本机规则检查");
    else if (!review.added && !review.updated && !review.unchanged && !review.rejected) {
      reviewParts.push("没有发现明确的长期偏好或习惯");
    }
  }
  const impressionStatus = s.state.user_impression_status || "pending";
  const impressionText = impressionStatus === "ready"
    ? String(s.state.user_impression || "")
    : impressionStatus === "updating" ? "正在根据当前便签整理印象……"
      : impressionStatus === "failed" ? "这次没有整理成功。可以稍后重试。"
        : impressionStatus === "empty" ? "目前还没有已确认的偏好、事实或爱好。"
          : "便签有更新，正在准备新的印象。";
  const impressionNoteCount = allNotes.filter(([, note]) => !note.retracted && (note.kind === "preference" || note.confirmed)).length;
  const impressionUpdated = impressionStatus === "ready" && s.state.user_impression_at
    ? "最近整理于 " + timeText(s.state.user_impression_at)
    : impressionStatus === "ready" ? "根据目前已确认的便签整理"
      : impressionStatus === "failed" ? "可点击重新整理"
        : impressionStatus === "empty" ? "添加并确认便签后会自动整理"
          : "原有便签不会被改写";
  const pendingCount = allNotes.filter(([, note]) => note.retracted || (note.kind !== "preference" && !note.confirmed)).length;
  if (!pendingCount && notesFilter === "pending") notesFilter = "all";
  const notes = allNotes.filter(([, note]) => {
    if (notesFilter === "pending") return !note.confirmed;
    if (notesFilter === "preference") return note.kind === "preference";
    if (notesFilter === "interest") return note.kind === "interest";
    if (notesFilter === "fact") return note.kind === "fact";
    return true;
  });
  const activityInfo = describeActivity(s.state.activity, settings);
  const activityTop = Math.max(...activityInfo.hours, 0.0001);
  const activityBars = activityInfo.hours.map((value, hour) => {
    const tone = !activityInfo.enough ? "hour-off" : value >= activityTop * 0.5 ? "hour-on" : "";
    return `<span class="hour ${tone}" data-hour="${hour}" title="${String(hour).padStart(2, "0")}:00" style="height:${Math.max(Math.round((value / activityTop) * 58), 3)}px"></span>`;
  }).join("");
  const appointments = s.state.appointments || [];
  const checkpoints = Object.values(s.state.execution_checkpoints || {});
  if (s.state.execution_checkpoint && !checkpoints.length) checkpoints.push(s.state.execution_checkpoint);
  const cancelled = s.state.cancelled_tasks || [];
  const ownerName = typeof displayName === "function" ? displayName(s) : (s.state.identity?.user_name || s.umo);

  const bookmarks = [
    ["letter", "01", "留笺与心率", s.state.future_task ? "有字条" : ""],
    ["projects", "02", "项目与长任务", workingProjects.length ? `${workingProjects.length} 进行中` : ""],
    ["notes", "03", "关于你的便签", `${allNotes.length}`],
    ["rhythm", "04", "作息与条件", activityInfo.samples ? `${activityInfo.samples} 次` : ""],
  ];

  host.innerHTML = `
    <div class="notebook-desk">
      <nav class="nb-bookmarks" aria-label="手账章节书签">
        ${bookmarks.map(([id, num, label, badge]) => `
          <button type="button" class="nb-bookmark ${notebookSpread === id ? "is-active" : ""}" data-nb-spread="${id}">
            <span class="nb-bm-num">${num}</span>
            <span class="nb-bm-label">${label}</span>
            ${badge ? `<span class="nb-bm-badge">${escapeHTML(badge)}</span>` : ""}
          </button>`).join("")}
      </nav>

      <div class="nb-hardcover">
        <!-- 跨页 01：留笺与心率 -->
        <div class="nb-spread ${notebookSpread === "letter" ? "is-open" : "is-folded"}" data-spread-pane="letter">
          <section class="nb-page nb-page-left letter-paper" id="plan-next">
            <div class="nb-page-head">
              <div>
                <span class="nb-folio">PAGE 01 · 夹在书页里的纸条</span>
                <h3>下一次想请她做的事</h3>
              </div>
              <span class="pill ${s.state.future_task ? "accent" : ""}">${s.state.future_task ? "已有临时安排" : "自然发生"}</span>
            </div>
            <p class="nb-lead">写在这里的话，会在她下次抬头看你时先映入眼帘；她仍会结合最新聊天自然判断，随时可以撤回。</p>
            ${s.state.pending_message ? `
            <div class="nb-slip">
              <div class="row wrap" style="justify-content:space-between">
                <strong>后台轮暂存的话（待补发）</strong>
                <button id="discard-pending-message" class="btn-small btn-danger" type="button">丢弃</button>
              </div>
              <p class="nb-sub">上次后台工作时写下、尚未发出的话，下次正常主动时自动补发${s.state.pending_message.expires_at ? "，过期时间 " + timeText(s.state.pending_message.expires_at) : ""}。</p>
              <pre class="text-preview">${escapeHTML(s.state.pending_message.content || "")}</pre>
            </div>` : ""}
            <textarea id="plan-editor" maxlength="2000" aria-label="未来计划" placeholder="写下想让她在下一次主动时做的事…">${escapeHTML(s.state.future_task || "")}</textarea>
            <div class="nb-page-foot">
              <div class="actions">
                <button id="save-plan" class="btn-rose" type="button">保存计划</button>
                <button id="cancel-plan" class="btn-small" type="button">取消临时任务</button>
                <button id="preview-plan" class="btn-small" type="button">仅预览判断</button>
              </div>
              <span class="nb-folio-note">${s.state.manual_plan_expires_at ? "有效至 " + timeText(s.state.manual_plan_expires_at) : "按默认有效期执行"}</span>
            </div>
            <p class="nb-sub">${escapeHTML(s.state.plan_status || "尚未手动保存。暂停、预算及工具条件仍然生效。")}</p>
          </section>

          <section class="nb-page nb-page-right" id="plan-rhythm">
            <div class="nb-page-head">
              <div>
                <span class="nb-folio">PAGE 02 · 她的心率与约定</span>
                <h3>${escapeHTML(ownerName)} 的节奏刻度</h3>
              </div>
              <button id="rhythm-reset" class="btn-small" type="button">恢复默认间隔</button>
            </div>
            <p class="nb-lead">${settings.adaptive_frequency ? "自主调整已开启" : "固定配置节奏"} · ${settings.self_scheduled_speak === false ? "自己约定开口已关闭" : "可自己约定开口"}</p>

            <div class="nb-stat-strip">
              <div class="nb-stat"><b>${escapeHTML(settings.adaptive_frequency ? (s.state.rhythm_minutes ?? settings.interval_minutes) : settings.interval_minutes)}</b><span>基础间隔 · 分钟</span></div>
              <div class="nb-stat"><b>${escapeHTML(s.state.rounds || 0)}</b><span>本窗口 · 上限 ${escapeHTML(settings.max_rounds)}</span></div>
              <div class="nb-stat ${s.state.next_speak_at ? "is-accent" : ""}"><b>${escapeHTML(s.state.next_speak_at ? soonText(s.state.next_speak_at) : "未约定")}</b><span>她自己约定的开口</span></div>
            </div>

            ${(s.state.next_speak_at || s.state.speak_wish) ? `<div class="nb-slips">
              ${s.state.next_speak_at ? `<div class="nb-slip is-rose"><span class="nb-slip-tag">约定开口 · SCHEDULED</span>她自己约定的开口时间 ${timeShort(s.state.next_speak_at)}${s.state.next_speak_reason ? " · " + escapeHTML(clipText(s.state.next_speak_reason, 60)) : ""} · 到点只唤醒她一次，默认开口说话</div>` : ""}
              ${s.state.speak_wish ? `<div class="nb-slip is-gold"><span class="nb-slip-tag">心里存话 · HELD NOTE</span>心里存着想说的话（${agoText(s.state.speak_wish_at)}记下${s.state.speak_wish_kept ? `，已搁置 ${s.state.speak_wish_kept} 轮` : ""}）：${escapeHTML(clipText(s.state.speak_wish, 80))}</div>` : ""}
            </div>` : '<p class="nb-sub">当前没有约定的开口时间，也没有暂存的话，她会按自然节奏观察与陪伴。</p>'}

            <div class="nb-margin-notes">
              <p>${escapeHTML(s.state.rhythm_reason || "尚未自主调整，使用默认节奏")} · 下次判断 ${timeShort(s.state.next_due)}${s.state.next_due ? "（" + soonText(s.state.next_due) + "）" : ""}</p>
              <p>${s.state.window_end > Date.now() / 1000 && (s.state.next_task || s.state.short_followup?.open) ? "续行：" + escapeHTML(s.state.next_task || "稍后再想想") + " · 下次判断：" + timeText(s.state.next_due) + " · 窗口至 " + timeText(s.state.window_end) : escapeHTML(s.state.continuation_status || "暂无短时续行安排")}</p>
              ${s.state.rhythm_ignored_reason ? `<p>最近忽略的调频：${escapeHTML(s.state.rhythm_ignored_reason)}</p>` : ""}
              ${s.state.speak_ignored_reason ? `<p>最近忽略的开口约定：${escapeHTML(s.state.speak_ignored_reason)}</p>` : ""}
              ${(s.state.rhythm_history || []).length ? `<details class="work nb-subcard"><summary><span class="work-kind">历史</span><span class="work-title">最近节奏变化</span><span class="work-meta">${(s.state.rhythm_history || []).length} 条</span></summary><div class="work-detail"><div class="stack tight">${[...(s.state.rhythm_history || [])].reverse().map(item => `<p class="hint">${timeText(item.at)} · ${escapeHTML(item.minutes)} 分钟 · ${escapeHTML(item.reason)}</p>`).join("")}</div></div></details>` : ""}
            </div>
          </section>
        </div>

        <!-- 跨页 02：持续项目与后台任务 -->
        <div class="nb-spread ${notebookSpread === "projects" ? "is-open" : "is-folded"}" data-spread-pane="projects">
          <section class="nb-page nb-page-left" id="plan-projects">
            <div class="nb-page-head">
              <div>
                <span class="nb-folio">PAGE 03 · 正在进行的长卷</span>
                <h3>持续项目（${workingProjects.length} / 5）</h3>
              </div>
              <button id="add-project" class="btn-small btn-rose" type="button">+ 新建项目</button>
            </div>
            <div class="stack">
              ${workingProjects.map(project => `
                <article class="nb-project ${project.status === "paused" ? "is-paused" : ""}">
                  <div class="nb-project-head">
                    <h4>${escapeHTML(project.title)}</h4>
                    <span class="pill ${project.status === "active" ? "ok" : "gold"}">${labels[project.status] || escapeHTML(project.status)}</span>
                  </div>
                  <div class="nb-project-grid">
                    ${[["目标", project.goal], ["实际进展", project.progress], ["下一步", project.next_step], ["作品位置", project.artifact]]
                      .filter(([, value]) => value)
                      .map(([name, value]) => `<div class="nb-project-cell"><span>${name}</span><p>${escapeHTML(value)}</p></div>`).join("")}
                  </div>
                  <p class="nb-sub">最后推进 ${timeText(project.last_progress_at)} · 最近尝试 ${timeText(project.last_attempt_at)} · 失败 ${project.failure_count || 0}${project.last_error ? " · " + escapeHTML(project.last_error) : ""}${project.retry_after > Date.now() / 1000 ? " · 冷却至 " + timeText(project.retry_after) : ""}</p>
                  ${project.compilation_status ? `<p class="nb-sub">${escapeHTML(project.compilation_status)}</p>` : ""}
                  <div class="row wrap">
                    ${project.status === "active" ? `<button class="btn-small btn-rose" data-project-run="${escapeHTML(project.id)}" type="button">安排推进</button>` : ""}
                    <button class="btn-small" data-project-edit="${escapeHTML(project.id)}" type="button">编辑</button>
                    ${[[project.status === "active" ? "paused" : "active", project.status === "active" ? "暂停" : "恢复"], ["completed", "完成"], ["cancelled", "取消"]].map(([status, text]) => `<button class="btn-small" data-project="${escapeHTML(project.id)}" data-status="${status}" type="button">${text}</button>`).join("")}
                    <span class="grow"></span>
                    <button class="btn-small btn-danger" data-project-delete="${escapeHTML(project.id)}" type="button">删除</button>
                  </div>
                  ${(project.history || []).length ? `<details><summary class="nb-sub">历史版本（${project.history.length}）</summary><div class="stack tight" style="margin-top:8px">${[...project.history].reverse().map(version => `<details><summary class="nb-sub">${timeText(version.at)} · ${escapeHTML(version.title)}</summary><pre class="text-preview">${escapeHTML(JSON.stringify(version, null, 2))}</pre></details>`).join("")}</div></details>` : ""}
                </article>`).join("") || '<p class="nb-empty">这一页还是空白。点右上角新建一个让她持续画下去的灵感吧。</p>'}
              ${projectHistory.length ? `<details class="nb-subcard"><summary class="nb-sub">已归档项目（${projectHistory.length}）</summary><div class="stack tight" style="margin-top:10px">${projectHistory.map(project => `<details class="work"><summary><span class="work-title">${escapeHTML(project.title)}</span><span class="pill">${labels[project.status] || escapeHTML(project.status)}</span></summary><div class="work-detail stack"><p>${escapeHTML(project.goal || "")}</p><pre class="text-preview">${escapeHTML(project.progress || "暂无记录")}</pre>${project.artifact ? `<p class="hint">${escapeHTML(project.artifact)}</p>` : ""}<div class="actions"><button class="btn-small btn-danger" data-project-delete="${escapeHTML(project.id)}" type="button">删除记录</button></div></div></details>`).join("")}</div></details>` : ""}
            </div>
          </section>

          <section class="nb-page nb-page-right" id="plan-background">
            <div class="nb-page-head">
              <div>
                <span class="nb-folio">PAGE 04 · 案头长期工作与约定</span>
                <h3>后台任务与日期约定</h3>
              </div>
              <button id="add-long-task" class="btn-small" type="button">+ 添加任务</button>
            </div>
            <p class="nb-lead">后台任务分阶段推进，中断后等你核对，绝不擅自重做。</p>
            <div class="stack">
              ${activeJobs.map(jobCard).join("") || '<p class="nb-empty">暂无运行中的后台长期任务。</p>'}
              ${finishedJobs.length ? `<details><summary class="nb-sub">已完成或取消的任务（${finishedJobs.length}）</summary><div class="stack tight" style="margin-top:10px">${finishedJobs.map(jobCard).join("")}</div></details>` : ""}
            </div>

            ${appointments.length ? `<div class="nb-divider"></div>
            <section id="plan-appointments" class="stack tight">
              <span class="nb-folio">APPOINTMENTS · 你们说好的日期</span>
              ${appointments.map(item => `
                <div class="nb-slip">
                  <div class="row wrap" style="justify-content:space-between">
                    <strong>${escapeHTML(item.title)}</strong>
                    <span class="pill ${item.status === "pending" ? "accent" : ""}">${({ pending: "待发生", resolved: "已了结", cancelled: "已取消" })[item.status] || escapeHTML(item.status)}</span>
                  </div>
                  <div class="nb-sub">${timeText(item.due_at)}${item.result ? " · " + escapeHTML(item.result) : ""}</div>
                  ${item.status === "pending" ? `<div class="actions" style="margin-top:6px">
                    <button data-appointment="${escapeHTML(item.id)}" data-status="resolved" class="btn-small" type="button">了结</button>
                    <button data-appointment="${escapeHTML(item.id)}" data-status="cancelled" class="btn-small" type="button">取消</button>
                  </div>` : ""}
                </div>`).join("")}
            </section>` : ""}
          </section>
        </div>

        <!-- 跨页 03：关于你的便签墙（整张跨页直接摊开 + 内部限高滚动） -->
        <div class="nb-spread nb-spread-full ${notebookSpread === "notes" ? "is-open" : "is-folded"}" data-spread-pane="notes">
          <section class="nb-page nb-page-wide" id="plan-notes">
            <div class="nb-page-head">
              <div>
                <span class="nb-folio">PAGE 05–06 · SCRAPBOOK OF YOU</span>
                <h3>关于你的便签墙</h3>
                <p class="nb-lead">她会用自己的口吻记下你喜欢什么、在意哪些细节、希望怎样相处。「让她重写」保留原话，只改写法。「重新整理」更新整体印象。</p>
                ${reviewParts.length ? `<p class="nb-sub" role="status">${escapeHTML(reviewParts.join(" · "))}</p>` : ""}
              </div>
              <div class="actions">
                <span class="pill">共 ${allNotes.length} 条${pendingCount ? ` · ${pendingCount} 条待确认` : ""}</span>
                <button id="add-note" class="btn-small btn-rose" type="button">+ 贴一条</button>
              </div>
            </div>
            <article class="nb-project nb-user-impression">
              <div class="nb-project-head">
                <h4>她眼中的你</h4>
                <button id="refresh-impression" class="btn-small" type="button">重新整理</button>
              </div>
              <p class="nb-lead">${escapeHTML(impressionText)}</p>
              <p class="nb-sub">${escapeHTML(impressionUpdated)} · 参考 ${impressionNoteCount} 条已确认记录。整理结果只用于主动聊天，原始便签仍在下方。</p>
            </article>
            <div id="notes-wall-body">
              ${allNotes.length ? `<div class="nb-filter-row" role="group" aria-label="按记录类型筛选">
                ${[["all", `全部 ${allNotes.length}`], ["preference", "互动偏好"], ["interest", "口味与爱好"], ["fact", "习惯与事实"], ...(pendingCount ? [["pending", `待确认 ${pendingCount}`]] : [])]
                  .map(([id, text]) => `<button type="button" class="chip ${notesFilter === id ? "active" : ""}" data-note-filter="${id}">${text}</button>`).join("")}
              </div>` : ""}
              <div class="sticky-notes-wall nb-scrapbook-grid">
                ${notes.map(([key, note]) => {
                  const kindLabel = note.kind === "preference" ? "偏好" : note.kind === "interest" ? "爱好" : "事实";
                  const writing = note.voice_status === "pending" && impressionStatus === "updating";
                  const voiceHint = ({
                    pending: writing ? "她正在写这张便签……" : "上次没写完，可以点「让她重写」重试",
                    unverified: "改写没能核对上原话或偏离了你的意思，已保留原内容",
                    fallback: "这次没能写好，已保留原内容",
                    no_persona: "当前没有可用人格，已保留原内容",
                    stale: "原对话已切换，已保留原内容",
                  })[note.voice_status] || "";
                  const stale = note.kind === "preference" && !note.pinned && note.updated_at && Date.now() / 1000 - note.updated_at > (settings.preference_stale_days || 90) * 86400;
                  return `
                  <article class="nb-sticky ${note.kind === "preference" ? "is-pref" : ""} ${note.pinned ? "is-pinned" : ""}">
                    <div class="item-title">
                      <span class="pill ${note.kind === "fact" ? "" : "accent"}">${kindLabel}</span>
                      <span>${escapeHTML(note.title || key)}</span>
                      ${note.retracted ? '<span class="pill warn">已撤回，不用于聊天</span>' : note.confirmed ? "" : '<span class="pill warn">未确认</span>'}
                      ${note.pinned ? '<span class="pill gold">固定</span>' : ""}
                      ${stale ? '<span class="pill warn">较久未更新</span>' : ""}
                      ${note.source === "manual" ? '<span class="pill">手动记录</span>' : ""}
                      ${note.voice_status === "ready" ? '<span class="pill">她写的</span>' : ""}
                    </div>
                    <div class="nb-sticky-val">${escapeHTML(note.summary || note.value)}</div>
                    ${note.can_rewrite && voiceHint ? `<div class="nb-sub" role="status">${escapeHTML(voiceHint)}</div>` : ""}
                    <div class="nb-sub">${note.evidence === "用户手动添加" ? "手动添加" : "原话：" + escapeHTML(note.evidence || "")} · 更新 ${note.updated_at ? timeText(note.updated_at) : "未知"}${note.confirmed && note.confirmed_at ? " · 确认于 " + timeText(note.confirmed_at) : ""}${note.previous ? " · 之前是：" + escapeHTML(clipText(note.previous, 40)) : ""}</div>
                    <div class="actions">
                      ${note.confirmed ? "" : `<button data-note-confirm="${escapeHTML(key)}" class="btn-small btn-rose" type="button">确认</button>`}
                      <button data-note-pin="${escapeHTML(key)}" data-pinned="${note.pinned ? "1" : "0"}" class="btn-small" type="button">${note.pinned ? "取消固定" : "固定"}</button>
                      ${note.can_rewrite && !writing ? `<button data-note-rewrite="${escapeHTML(key)}" class="btn-small" type="button">让她重写</button>` : ""}
                      <button data-note-edit="${escapeHTML(key)}" class="btn-small" type="button">修改</button>
                      <button data-note-delete="${escapeHTML(key)}" class="btn-small btn-danger" type="button">删除</button>
                    </div>
                  </article>`;
                }).join("") || '<p class="nb-empty">还没有记录。她只有在聊天里真的听到关于你的事才会写下来，不会自己编。</p>'}
              </div>
            </div>
          </section>
        </div>

        <!-- 跨页 04：24h 作息声波与高级条件 -->
        <div class="nb-spread ${notebookSpread === "rhythm" ? "is-open" : "is-folded"}" data-spread-pane="rhythm">
          <section class="nb-page nb-page-left" id="plan-activity">
            <div class="nb-page-head">
              <div>
                <span class="nb-folio">PAGE 07 · 24-HOUR PULSE</span>
                <h3>你的作息 · 24 小时声波</h3>
              </div>
              <div class="actions">
                <span class="pill accent">${activityInfo.label}</span>
                <button id="reset-activity" class="btn-small" type="button">清空</button>
              </div>
            </div>
            <p class="nb-lead">仅统计你平时说话的时段，不看聊天内容；样本不足时绝不臆测。</p>
            <div class="nb-chart-box">
              <div class="hours" role="img" aria-label="按小时的活跃程度">${activityBars}</div>
              <div class="hours-axis">${[0, 6, 12, 18, 23].map(hour => `<span style="left:${(((hour + 0.5) / 24) * 100).toFixed(2)}%">${String(hour).padStart(2, "0")}</span>`).join("")}</div>
            </div>
            <p class="nb-sub">${activityInfo.summary}</p>
            <label class="field nb-field">
              <span>你亲口说过的作息（留空仅看统计）</span>
              <div class="row">
                <input id="activity-note" class="grow" type="text" maxlength="160" value="${escapeHTML(activityInfo.note)}" placeholder="例如：通常凌晨一点睡，七点起" />
                <button id="save-activity-note" class="btn-small btn-rose" type="button">保存</button>
              </div>
            </label>
          </section>

          <section class="nb-page nb-page-right">
            <div class="nb-page-head">
              <div>
                <span class="nb-folio">PAGE 08 · CONDITION RULES</span>
                <h3>待办条件与断点记录</h3>
              </div>
              <span class="pill">${(s.state.condition_observations || []).length} 条观察</span>
            </div>
            <p class="nb-lead">支持服务、文件与已批准的只读工具查询；没有结果时保持未知。</p>
            <div class="stack">
              ${(s.state.condition_observations || []).map(item => `<p class="nb-sub mono">${escapeHTML(item.label || item.id)} · ${timeText(item.checked_at)} · ${escapeHTML(item.status)}${item.changed ? " · 有变化" : ""} · ${escapeHTML(typeof item.detail === "string" ? item.detail : JSON.stringify(item.detail))}</p>`).join("")}
              <textarea id="conditions-editor" class="nb-code-area" aria-label="条件描述 JSON">${escapeHTML(JSON.stringify(s.state.conditions || [], null, 2))}</textarea>
              <div class="actions"><button id="save-conditions" class="btn-small btn-rose" type="button">保存条件 JSON</button></div>
              ${cancelled.length || checkpoints.length ? `<div class="nb-divider"></div>
              <details class="nb-subcard">
                <summary class="nb-sub">断点与已取消历史（${checkpoints.length} 断点 · ${cancelled.length} 取消）</summary>
                <div class="stack tight" style="margin-top:8px">
                  ${checkpoints.map(item => `<p class="nb-sub">${escapeHTML(item.task)} · ${item.pending ? "未完成，保留断点" : "已核验完成"} · ${timeText(item.updated_at)}</p>`).join("")}
                  ${cancelled.map(item => `<p class="nb-sub">${timeText(item.at)} · 已取消：${escapeHTML(item.text)}（不会自动恢复）</p>`).join("")}
                </div>
              </details>` : ""}
            </div>
          </section>
        </div>
      </div>
    </div>
  `;

  host.querySelectorAll("[data-nb-spread]").forEach(btn => {
    btn.onclick = () => {
      notebookSpread = btn.dataset.nbSpread;
      host.querySelectorAll("[data-nb-spread]").forEach(b => b.classList.toggle("is-active", b === btn));
      host.querySelectorAll("[data-spread-pane]").forEach(pane => {
        const active = pane.dataset.spreadPane === notebookSpread;
        pane.classList.toggle("is-open", active);
        pane.classList.toggle("is-folded", !active);
      });
    };
  });

  host.querySelectorAll("[data-note-filter]").forEach(button => {
    button.onclick = () => { notesFilter = button.dataset.noteFilter; notebookSpread = "notes"; renderPlans(); };
  });
  $("plan-editor").oninput = () => { planDrafts.add("plan"); planDirty = true; };
  $("add-long-task").onclick = async () => {
    const title = await pagePrompt("长期任务标题"); if (!title?.trim()) return;
    const goal = await pagePrompt("明确目标、范围和完成标准；后台任务不会自动向对方发送消息"); if (!goal?.trim()) return;
    perform({ umo: s.umo, action: "long_task", operation: "create", title, goal });
  };
  host.querySelectorAll("[data-long-task]").forEach(button => button.onclick = async () => {
    const operation = button.dataset.operation;
    const question = { pause: "暂停这个任务？进度会保留。", resume: "确认已核对外部结果并恢复这个任务？", cancel: "取消这个任务？它不会继续执行，已有结果会保留。", delete: "停止任务并删除记录？已生成的文件不会删除。" }[operation];
    if (await pageConfirm(question)) perform({ umo: s.umo, action: "long_task", id: button.dataset.longTask, operation });
  });
  $("save-plan").onclick = () => perform({ action: "plan", umo: s.umo, value: $("plan-editor").value });
  $("cancel-plan").onclick = () => perform({ action: "cancel_plan", umo: s.umo });
  $("preview-plan").onclick = () => perform({ umo: s.umo, action: "preview" });
  const discardPending = $("discard-pending-message");
  if (discardPending) discardPending.onclick = async () => {
    if (await pageConfirm("丢弃这条后台轮暂存的话？丢弃后不会再补发。")) perform({ umo: s.umo, action: "pending_message_discard" });
  };
  $("add-project").onclick = async () => {
    const title = await pagePrompt("项目名称");
    if (!title?.trim()) return;
    const goal = await pagePrompt("希望完成的目标");
    if (goal === null) return;
    perform({ umo: s.umo, action: "project_add", title, goal });
  };
  document.querySelectorAll("[data-project]").forEach(element => {
    element.onclick = async () => {
      const status = element.dataset.status;
      const question = { completed: "标为完成并移入项目历史？", cancelled: "取消这个项目？已有进展会保留，不再自动推进。" }[status];
      if (!question || await pageConfirm(question)) perform({ action: "project", umo: s.umo, id: element.dataset.project, status });
    };
  });
  document.querySelectorAll("[data-project-delete]").forEach(element => {
    element.onclick = async () => {
      if (await pageConfirm("停止此项目并删除进展记录？已保存的作品文件不会删除。")) perform({ umo: s.umo, action: "project_delete", id: element.dataset.projectDelete });
    };
  });
  document.querySelectorAll("[data-project-edit]").forEach(element => {
    element.onclick = async () => {
      const project = projects.find(item => item.id === element.dataset.projectEdit);
      const update = { id: project.id };
      for (const [key, label] of [["title", "项目名称"], ["goal", "目标"], ["progress", "实际进展（最多6000字符）"], ["next_step", "下一步"], ["artifact", "作品路径或引用"]]) {
        const value = await pagePrompt(label, project[key] || "");
        if (value === null) return;
        update[key] = value;
      }
      perform({ umo: s.umo, action: "project_edit", ...update });
    };
  });
  document.querySelectorAll("[data-project-run]").forEach(element => {
    element.onclick = async () => {
      const project = projects.find(item => item.id === element.dataset.projectRun);
      if (await pageConfirm("将该项目安排为临时任务？会替换当前临时计划，随后可在概览立即判断。")) {
        perform({ umo: s.umo, action: "plan", project_id: project.id, value: `推进持续项目“${project.title}”，接续已有进展。下一步：${project.next_step || project.goal || "先明确可执行的一步"}`.slice(0, 2000) });
      }
    };
  });
  const submitNote = async (key0) => {
    const note = (s.state.notes || {})[key0] || {};
    const result = await pageForm(key0 ? "修改这条记录" : "添加一条关于你的记录", [
      { label: "主题（例如 作息、宠物、爱好、工作）", value: note.title || key0 || "", maxLength: 80, placeholder: "稳定的短标签，同一件事复用同一个" },
      { label: note.voice_status ? "记录的事实（修改后转为手动便签）" : "内容（越接近原话越好）", value: (note.voice_status ? note.value : note.summary || note.value) || "", maxLength: 600 },
      { label: "类型", value: note.kind || "fact", options: [
        { label: "事实：身份、宠物、工作、日程这类", value: "fact" },
        { label: "爱好：喜欢什么、口味、习惯", value: "interest" },
        { label: "偏好：她该怎么对待你（会约束她的说法与时机）", value: "preference" },
      ] },
    ]);
    if (!result) return;
    const [key, value, kind] = result.map(item => String(item || "").trim());
    if (!key || !value) { notice("主题和内容都不能为空"); return; }
    if (key0 && key !== key0 && Object.hasOwn(s.state.notes || {}, key)) {
      notice("已有同名主题，请换一个标题，避免覆盖其他记录。"); return;
    }
    perform({ umo: s.umo, action: "note_save", key, value, kind: kind || "fact", replace_key: key0 || "", evidence: note.evidence || "" });
  };
  $("add-note").onclick = () => submitNote("");
  const refreshImpression = $("refresh-impression");
  if (refreshImpression) {
    refreshImpression.onclick = () => perform({ umo: s.umo, action: "impression_refresh" });
  }
  document.querySelectorAll("[data-note-rewrite]").forEach(element => {
    element.onclick = () => perform({ umo: s.umo, action: "note_rewrite", key: element.dataset.noteRewrite });
  });
  document.querySelectorAll("[data-note-edit]").forEach(element => { element.onclick = () => submitNote(element.dataset.noteEdit); });
  document.querySelectorAll("[data-note-pin]").forEach(element => { element.onclick = () => perform({ umo: s.umo, action: "note_pin", key: element.dataset.notePin, pinned: element.dataset.pinned !== "1" }); });
  document.querySelectorAll("[data-note-confirm]").forEach(element => { element.onclick = () => perform({ umo: s.umo, action: "note_confirm", key: element.dataset.noteConfirm, confirmed: true }); });
  $("reset-activity").onclick = async () => {
    if (await pageConfirm("清空活跃统计？清空之后她只能从头重新观察，你写的备注会保留。")) perform({ umo: s.umo, action: "activity_reset" });
  };
  $("save-activity-note").onclick = () => perform({ umo: s.umo, action: "activity_note", note: $("activity-note").value.trim() });
  document.querySelectorAll("[data-note-delete]").forEach(element => {
    element.onclick = async () => {
      if (await pageConfirm("删除这条关于你的记录？删掉之后她就不会再按它行事，也不会再记得这件事。")) perform({ umo: s.umo, action: "note_delete", key: element.dataset.noteDelete });
    };
  });
  $("rhythm-reset").onclick = () => perform({ umo: s.umo, action: "rhythm_reset" });
  $("conditions-editor").oninput = () => { planDrafts.add("conditions"); planDirty = true; };
  $("save-conditions").onclick = () => {
    try { perform({ umo: s.umo, action: "conditions", value: JSON.parse($("conditions-editor").value) }); }
    catch (error) { notice("条件 JSON 格式错误：" + error.message); }
  };
  document.querySelectorAll("[data-appointment]").forEach(element => {
    element.onclick = () => perform({ umo: s.umo, action: "appointment_status", id: element.dataset.appointment, status: element.dataset.status });
  });
}

$("plans-target").onchange = async () => {
  const select = $("plans-target");
  const next = select.value;
  if (typeof selectGlobalTarget === "function") { await selectGlobalTarget(next); return; }
  if (planDirty && !await pageConfirm("当前有未保存的编辑，切换会丢弃，是否继续？")) { select.value = select.dataset.previous || next; return; }
  select.dataset.previous = next;
  renderPlans();
};
