"use strict";
let workFilter = "all";
let companionOnly = false;
let showArchivedWorks = false;
let showWorkReferences = false;
let workSearch = "";
let workSearchComposing = false;
let workPage = 0;
let workTarget;
let outboxDrawerOpen = false;
const workPageSize = 20;
const compileSelection = new Set();
const referenceProducers = new Set(["safe_read", "file_hash", "autonomous_read_file", "read_file", "autonomous_list_files", "autonomous_search_files"]);
const workSourceLabels = {
  private_companion: "陪伴作品库", private_companion_import: "从陪伴作品库导入", autonomous_save_work: "自主创作", manual: "手动添加",
  run_template: "生成图片", safe_write: "保存文件", actual_output_dispatch: "已投递记录",
  safe_read: "读取文件", autonomous_read_file: "读取文件", read_file: "读取文件",
  file_hash: "校验文件", autonomous_list_files: "列出文件", autonomous_search_files: "检索文件",
};
const availabilityLabels = { local: "本地可用", inline: "正文可用", remote: "仅远程引用", missing: "本地文件缺失", unavailable: "来源不可用" };

function isWorkArchived(item, marks) {
  return item.aliases.some(id => marks["id:" + id]) || Boolean(item.content_hash && marks["hash:" + item.content_hash]);
}

const workKinds = { image: "图片", text: "正文", code: "脚本", file: "文件", audio: "音频", video: "视频" };
const workKindMarks = {
  image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="9" r="1.5"/><path d="m3 17 5-5 4 4 3-3 6 6"/>',
  text: '<path d="M5 3h11l3 3v15H5zM8 9h8M8 13h8M8 17h5"/>',
  code: '<path d="m9 6-6 6 6 6m6-12 6 6-6 6"/>',
  file: '<path d="M5 3h9l5 5v13H5zM14 3v5h5"/>',
  audio: '<path d="M4 10v4m4-8v12m4-15v18m4-15v12m4-8v4"/>',
  video: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m10 9 5 3-5 3z"/>',
};
const outboxStates = {
  pending: { label: "待分享", tone: "accent" },
  sending: { label: "发送中", tone: "warn" },
  sent: { label: "已交给平台", tone: "ok" },
  uncertain: { label: "结果待确认", tone: "warn" },
  failed: { label: "准备失败", tone: "bad" },
  discarded: { label: "已丢弃", tone: "" },
};

function worksSession() { return selectedSession("works-target"); }

function uniqueLibrary(works, marks = {}) {
  const groups = new Map();
  const rank = item => (item.availability === "local" || item.availability === "inline" ? 8 : item.availability === "remote" ? 4 : 0)
    + (referenceProducers.has(item.producer) ? 0 : 2) + (item.status === "finished" ? 1 : 0);
  for (const item of works) {
    const digest = item.kind === "text" ? item.content_hash : item.kind === "image" ? item.image_digest : "";
    let key = digest ? `${item.kind}:${digest}` : `id:${item.id}`;
    if (item.kind === "image") key += marks["id:" + item.id] ? ":archived" : ":active";
    let entry = groups.get(key);
    if (!entry) {
      entry = { ...item, aliases: [], records: [], companion_copy: false, reference_only: true };
      groups.set(key, entry);
    } else if (rank(item) > rank(entry)) {
      const { aliases, records, companion_copy, reference_only } = entry;
      entry = { ...item, aliases, records, companion_copy, reference_only };
      groups.set(key, entry);
    }
    entry.aliases.push(item.id);
    entry.records.push(item);
    entry.companion_copy ||= ["private_companion", "private_companion_import"].includes(item.producer);
    entry.reference_only &&= referenceProducers.has(item.producer);
  }
  return [...groups.values()];
}

function workSeriesIndex(library) {
  const index = new Map();
  const manuscripts = new Map();
  const editionSources = new Map();
  const verified = new Set();
  const digits = { 零: 0, 〇: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9 };
  for (const item of library) {
    if (item.kind !== "text" || item.reference_only) continue;
    const explicit = new Set();
    const numbered = new Map();
    const editions = new Map();
    for (const row of item.records) {
      const name = (row.title || "").trim();
      const series = (row.series_title || "").trim();
      if (series) explicit.add(series);
      const editionTitle = row.compilation && name.match(/^(.+?)\s*[·•・]\s*(?:已定稿章节合订|合订草稿|合订终稿)$/)?.[1].trim();
      if (row.compilation && (series || editionTitle)) {
        const title = series || editionTitle;
        const sources = editions.get(title) || [];
        sources.push(...(row.chapter_ids || []));
        editions.set(title, sources);
      }
      const chapter = !row.compilation && name.match(/^(.+?)[·•・：:\s_—-]*第([零〇一二两三四五六七八九十百\d０-９]+)[章节段回](?:$|[\s·•・：:—_-].*|《[^》]+》)$/);
      if (!chapter) continue;
      const number = chapter[2].normalize("NFKC");
      const positional = number.match(/^(?:([一二两三四五六七八九])百(?:[零〇]([一二两三四五六七八九])|([一二两三四五六七八九])十([一二两三四五六七八九])?)?|([一二两三四五六七八九])?十([一二两三四五六七八九])?)$/);
      const ordinal = /^\d{1,3}$/.test(number) ? Number(number)
        : positional ? 100 * (digits[positional[1]] || 0) + 10 * (positional[1] ? digits[positional[3]] || 0 : digits[positional[5]] || 1)
          + (digits[positional[2] || positional[4] || positional[6]] || 0)
        : /^[零〇一二两三四五六七八九]{1,3}$/.test(number) ? Number([...number].map(digit => digits[digit]).join("")) : 0;
      if (ordinal >= 1 && ordinal <= 999) numbered.set(chapter[1].trim(), ordinal);
    }
    const candidates = explicit.size ? explicit : new Set([...editions.keys(), ...numbered.keys()]);
    if (candidates.size === 1) {
      const [title] = candidates;
      const edition = editions.has(title);
      const ordinal = numbered.get(title);
      index.set(item.id, { title, order: edition ? -1 : ordinal || 0 });
      if (edition || ordinal) verified.add(title);
      for (const id of editions.get(title) || []) {
        if (!editionSources.has(id)) editionSources.set(id, new Set());
        editionSources.get(id).add(title);
      }
    } else if (!candidates.size) {
      const title = (item.title || "").trim();
      const list = manuscripts.get(title) || [];
      list.push(item);
      manuscripts.set(title, list);
    }
  }
  for (const [title, items] of manuscripts) {
    if (!verified.has(title)) continue;
    for (const item of items) {
      const links = new Set(item.aliases.flatMap(id => [...(editionSources.get(id) || [])]));
      const sections = [...new Set(item.records.flatMap(row =>
        row.producer === "autonomous_save_work" && row.title?.trim() === title && Array.isArray(row.manuscript_sections)
          ? row.manuscript_sections : []))].sort((a, b) => a - b);
      if (links.size ? links.size === 1 && links.has(title) : sections.length > 0) {
        index.set(item.id, { title, order: 0, ...(sections.length ? { sections } : {}) });
      }
    }
  }
  return index;
}

function previewText(content) {
  const text = String(content ?? "");
  return text.length > 800 ? text.slice(0, 800) : text;
}

async function downloadWork(session, item) {
  const result = await api("POST", "action", { umo: session.umo, action: "work_download", id: item.id });
  const bytes = Uint8Array.from(atob(result.base64), c => c.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], { type: "application/octet-stream" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = result.filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

function setOutboxDrawer(open) {
  outboxDrawerOpen = Boolean(open);
  const outboxEl = $("works-outbox-panel");
  const backdrop = $("works-outbox-backdrop");
  if (outboxEl && outboxEl.classList) outboxEl.classList.toggle("is-drawer-open", outboxDrawerOpen);
  if (backdrop && backdrop.classList) backdrop.classList.toggle("is-open", outboxDrawerOpen);
}

function renderWorks(openWorkId) {
  const s = worksSession();
  if (workSearchComposing && s?.umo === workTarget) return;
  workSearchComposing = false;
  const host = $("works-content");
  const filters = $("work-filters");
  if (typeof stopWorkMedia === "function") stopWorkMedia();
  if (!s) {
    workTarget = undefined;
    compileSelection.clear();
    filters.innerHTML = "";
    host.innerHTML = `<section class="works-empty"><h3>先添加一个陪伴对象</h3><p class="hint">请先前往「设定」填写 QQ 号，再回到画廊收藏她的作品。</p></section>`;
    return;
  }
  if (workTarget !== s.umo) {
    workTarget = s.umo;
    workPage = 0;
    compileSelection.clear();
  }
  const archiveMarks = s.state.library_archived || {};
  const library = uniqueLibrary(s.state.work_library || [], archiveMarks);
  const selectable = new Set(library.filter(item => item.kind === "text" && !item.compilation && !item.shared_catalogue).map(item => item.id));
  for (const id of compileSelection) if (!selectable.has(id)) compileSelection.delete(id);
  const series = workSeriesIndex(library);
  const archivedCount = library.filter(item => isWorkArchived(item, archiveMarks)).length;
  const section = library.filter(item => Boolean(isWorkArchived(item, archiveMarks)) === showArchivedWorks);
  const query = workSearch.trim().toLocaleLowerCase();
  const view = section.filter(item => item.reference_only === showWorkReferences && (!companionOnly || item.companion_copy))
    .map(item => ({ ...item, display_kind: item.media_kind || item.kind }))
    .filter(item => !query || [series.get(item.id)?.title, ...item.records.flatMap(row => [row.title, row.path, row.url])]
      .some(value => value?.toLocaleLowerCase().includes(query)))
    .sort((a, b) => (b.modified_at || 0) - (a.modified_at || 0));
  const shelves = new Map();
  for (const item of view) {
    const group = series.get(item.id);
    const key = group ? `series:${group.title}` : `work:${item.id}`;
    if (!shelves.has(key)) shelves.set(key, { title: group?.title, items: [] });
    shelves.get(key).items.push(item);
  }
  const catalogue = [...shelves.values()];
  const entries = catalogue.filter(entry => workFilter === "all" || entry.items[0].display_kind === workFilter);
  const pageCount = Math.max(1, Math.ceil(entries.length / workPageSize));
  workPage = Math.max(0, Math.min(workPage, pageCount - 1));
  const pageEntries = entries.slice(workPage * workPageSize, (workPage + 1) * workPageSize);
  const outbox = s.state.outbox || [];
  const saved = s.state.saved_works || [];
  const pendingCount = outbox.filter(item => item.status === "pending").length;
  const referenceCount = section.filter(item => item.reference_only).length;
  const shelfTitle = `${showArchivedWorks ? "已移出的" : ""}${showWorkReferences ? "引用资料" : "画廊与书架"}`;
  const firstRun = !library.length;
  const focusedFilter = document.activeElement?.closest("#work-filters button, #work-search, #works-management > summary");
  const searchSelection = focusedFilter?.id === "work-search" ? [focusedFilter.selectionStart, focusedFilter.selectionEnd] : null;
  const managementOpen = $("works-management")?.open;
  const openSeries = new Set([...host.querySelectorAll("[data-work-series][open]")].map(card => card.dataset.workSeries));

  filters.innerHTML = `
    <div class="museum-rail">
      <div class="museum-rail-top">
        <div class="museum-search-pill">
          <svg class="icon" viewBox="0 0 18 18"><circle cx="8" cy="8" r="5"/><path d="m12 12 3.5 3.5"/></svg>
          <input id="work-search" type="text" inputmode="search" value="${escapeHTML(workSearch)}" placeholder="按画题、系列或路径检索展品…" aria-label="搜索作品目录">
        </div>
        <div class="museum-actions">
          <button id="sync-companion" class="btn-small ${firstRun ? "btn-rose" : ""}" type="button">检查陪伴作品</button>
          <button id="import-companion-works" class="btn-small btn-rose" type="button">导入陪伴作品</button>
          <button id="add-text-work" class="btn-small" type="button">+ 收录手稿</button>
          <button id="jump-works-outbox" class="btn-small ${pendingCount ? "btn-rose" : ""}" type="button">成果箱${pendingCount ? ` <span class="outbox-badge">${pendingCount}</span>` : ""}</button>
        </div>
      </div>

      <div class="museum-rail-filters">
        <div class="museum-kind-pills" role="group" aria-label="按类型筛选">
          ${[["all", "全部展品"], ...Object.entries(workKinds)].map(([kind, label]) =>
            `<button class="chip ${workFilter === kind ? "active" : ""}" data-filter="${kind}" type="button" aria-pressed="${workFilter === kind}">${label} ${catalogue.filter(entry => kind === "all" || entry.items[0].display_kind === kind).length}</button>`).join("")}
        </div>
        <div class="museum-scope-pills" role="group" aria-label="范围筛选">
          <button class="chip ${showWorkReferences ? "active" : ""}" id="filter-work-references" type="button" aria-pressed="${showWorkReferences}">引用 ${referenceCount}</button>
          <button class="chip ${companionOnly ? "active" : ""}" id="filter-companion" type="button" aria-pressed="${companionOnly}">只看陪伴库</button>
          <button class="chip ${showArchivedWorks ? "active" : ""}" id="toggle-archived" type="button" aria-pressed="${showArchivedWorks}">已移出 ${archivedCount}</button>
        </div>
      </div>

      <details class="panel works-management museum-tools" id="works-management" ${managementOpen ? "open" : ""}>
        <summary>
          <span>策展工具 · 补录文本与章节合订</span>
          <span class="hint" id="works-selection-count" aria-live="polite">已选 ${compileSelection.size} 项（跨页保留） · ${escapeHTML(s.state.companion_library_status || "等待同步")}</span>
        </summary>
        <div class="panel-body row wrap" style="justify-content:space-between">
          <div class="actions">
            <button id="rescan-works" class="btn-small" type="button">补录文本作品</button>
            <button id="compile-works" class="btn-small btn-rose" type="button">合并已完结章节</button>
            <button id="clear-works-selection" class="btn-small btn-ghost" type="button" ${compileSelection.size ? "" : "disabled"}>清除选择</button>
          </div>
          <span class="hint">合订前在正文条目中勾选章节；原章保留，不会自动发送。${s.state.companion_status ? " · " + escapeHTML(s.state.companion_status) : ""}</span>
        </div>
      </details>
    </div>`;

  const renderCard = (item, inSeries = false, isLead = false) => {
    const kind = workKinds[item.display_kind] || "作品";
    const source = workSourceLabels[item.producer] || item.producer || "来源未记录";
    const status = item.status === "finished" ? "完稿" : item.status === "drafting" ? "草稿" : "";
    const confirmedShare = item.records.some(row => row.share_status === "sent");
    const shareState = confirmedShare ? "sent" : ["uncertain", "sending", "pending"].find(status => item.records.some(row => row.share_status === status));
    const shareLabel = ({sent: "已分享", uncertain: "分享待确认", sending: "分享中", pending: "待分享"})[shareState] || "无分享记录";
    const date = item.modified_at ? new Date(item.modified_at * 1000) : null;
    const dateStr = date && Number.isFinite(date.getTime()) ? date.toLocaleDateString() : "";
    const usable = ["local", "inline", "remote"].includes(item.availability);
    const isDraft = item.status === "drafting" && item.producer === "autonomous_save_work";
    const isImage = item.kind === "image";
    const id = escapeHTML(item.id);
    const coverHtml = isImage
      ? `<div class="works-cover museum-mat"><span class="works-thumb-frame" title="点击打开全屏暗房灯箱"><svg class="icon" style="width:28px;height:28px" viewBox="0 0 24 24">${workKindMarks.image}</svg></span></div>`
      : `<div class="works-cover museum-chapbook"><div class="works-book-cover is-single"><span class="book-kicker">${escapeHTML(kind)} · ${escapeHTML(status || source)}</span><span class="book-title">${escapeHTML(item.title || "未命名作品")}</span><span class="book-foot"><span>${escapeHTML(dateStr)}</span><span>翻开手稿 →</span></span></div></div>`;

    return `<details class="work works-entry ${isImage ? "is-image" : "is-manuscript"} ${isLead ? "is-lead" : ""}" data-work-id="${id}">
      <summary>
        ${coverHtml}
        <div class="works-card-meta museum-plaque">
          <div class="plaque-top">
            <span class="work-title">${escapeHTML(item.title || "未命名作品")}</span>
            ${dateStr ? `<time class="work-meta" datetime="${date.toISOString()}">${escapeHTML(dateStr)}</time>` : ""}
          </div>
          <div class="works-entry-index">
            <span class="work-kind">${kind}</span>
            <span class="works-source">${escapeHTML(source)}${item.records.length > 1 ? ` · ${item.records.length} 条来源` : ""}</span>
            ${status ? `<span class="pill ${item.status === "finished" ? "gold" : ""}">${status}</span>` : ""}
            ${item.shared_catalogue ? '<span class="pill">共享作品</span>' : ""}
            ${!isDraft ? `<span class="pill ${confirmedShare ? "ok" : shareState ? "warn" : ""}" title="当前对象的分享状态">${shareLabel}</span>` : ""}
            ${item.archive_status === "saved" && item.availability === "local" ? '<span class="pill ok">已备份</span>' : ""}
            ${Number.isFinite(item.media_duration) && item.media_duration > 0 ? `<span class="pill">${item.media_duration.toFixed(1)} 秒</span>` : ""}
            ${series.get(item.id)?.sections?.length ? `<span class="pill">含编号 ${escapeHTML(series.get(item.id).sections.join("、"))}</span>` : ""}
            ${!["local", "inline"].includes(item.availability) ? `<span class="pill warn">${availabilityLabels[item.availability] || "来源不可用"}</span>` : ""}
          </div>
        </div>
      </summary>
      <div class="works-entry-body">
        <div class="work-detail"></div>
        <div class="stack">
          <div class="actions" role="group" aria-label="作品操作">
            ${selectable.has(item.id) ? `<label class="check works-compile-check"><input type="checkbox" data-compile-id="${id}" ${compileSelection.has(item.id) ? "checked" : ""}><span>选择此项合订</span></label>` : ""}
            ${isDraft ? `<button data-finalize-draft="${id}" type="button" class="btn-small btn-primary">定稿</button>` : ""}
            ${usable && !isDraft && !shareState && s.active ? `<button data-share="${id}" type="button" class="btn-small btn-rose">加入成果箱</button>` : ""}
            ${item.kind === "image" && item.availability === "remote" ? `<button data-save-image="${id}" type="button" class="btn-small">补存本地图片</button>` : ""}
            ${item.availability === "local" ? `<button data-download="${id}" type="button" class="btn-small">下载原文件</button>` : ""}
            ${!item.shared_catalogue ? `<button data-organize="${id}" type="button" class="btn-small">${showArchivedWorks ? "恢复到作品库" : "移出作品库"}</button>` : ""}
            ${!item.shared_catalogue && showArchivedWorks && !(item.kind === "image" && item.aliases.length > 1) ? `<button data-delete-work="${id}" type="button" class="btn-small btn-danger">彻底删除</button>` : ""}
            ${item.chapter_ids?.length && !showArchivedWorks ? `<button data-archive-chapters="${id}" type="button" class="btn-small">收起已合订章节</button>` : ""}
          </div>
          ${isDraft ? `<details class="work works-history"><summary>草稿版本记录</summary><div class="works-history-body" aria-live="polite"></div></details>` : ""}
          <div class="works-provenance">
            <span class="hint">来源记录</span>
            <ul>
              ${item.records.map(row => `<li>
                <span>${escapeHTML(workSourceLabels[row.producer] || row.producer || "来源未记录")}</span>
                <span class="pill">${escapeHTML(availabilityLabels[row.availability] || "来源不可用")}</span>
                ${row.path || row.url ? `<span class="works-path">${escapeHTML(row.path || row.url)}</span>` : ""}
                ${row.archive_error ? `<span class="works-path">备份失败：${escapeHTML(row.archive_error)}</span>` : ""}
              </li>`).join("")}
            </ul>
          </div>
        </div>
      </div>
    </details>`;
  };

  host.innerHTML = `
    <div class="works-outbox-backdrop ${outboxDrawerOpen ? "is-open" : ""}" id="works-outbox-backdrop"></div>
    <section aria-labelledby="works-catalogue-title">
      <header class="works-stage-head">
        <h3 id="works-catalogue-title" tabindex="-1">${shelfTitle}</h3>
        <span class="works-count">${entries.length} 项 · 全画幅策展陈列</span>
      </header>

      <div id="work-list" class="museum-wall">
        ${pageEntries.map((entry, idx) => {
          const { title, items } = entry;
          if (title) items.sort((a, b) => series.get(a.id).order - series.get(b.id).order);
          const isLead = !title && workPage === 0 && idx === 0 && pageEntries.length >= 2 && items[0].kind === "image";
          const contents = items.map(item => renderCard(item, Boolean(title), isLead)).join("");
          return title ? `<details class="work works-entry works-series" data-work-series="${escapeHTML(title)}" ${openSeries.has(title) ? "open" : ""}>
            <summary>
              <div class="works-cover museum-slipcase">
                <div class="works-book-cover">
                  <span class="book-kicker">ANTHOLOGY · 精装合集</span>
                  <span class="book-title">${escapeHTML(title)}</span>
                  <span class="book-foot"><span>共 ${items.length} 卷 / 章</span><span>抽出书函 →</span></span>
                </div>
              </div>
              <div class="works-card-meta museum-plaque">
                <div class="plaque-top"><span class="work-title">${escapeHTML(title)}</span><span class="pill gold">${items.length} 册</span></div>
                <div class="works-entry-index"><span class="work-kind">系列书函</span><span class="works-source">点击展开全部章节与合订本</span></div>
              </div>
            </summary>
            <div class="works-series-items">${contents}</div>
          </details>` : contents;
        }).join("") || `<div class="works-empty">
          <strong>${firstRun ? "画廊还是空的" : "当前筛选下没有作品"}</strong>
          <p class="hint">${firstRun ? "点上方「同步陪伴作品」或「添加文本」，收藏她的第一份创作。" : "试试清空搜索词或将类型切回「全部」。"}</p>
        </div>`}
      </div>

      ${pageCount > 1 ? `<nav class="actions works-pagination" aria-label="作品目录分页">
        <button id="works-prev-page" class="btn-small" type="button" ${workPage === 0 ? "disabled" : ""}>上一页</button>
        <span class="works-count" role="status">第 ${workPage + 1} / ${pageCount} 页</span>
        <button id="works-next-page" class="btn-small" type="button" ${workPage === pageCount - 1 ? "disabled" : ""}>下一页</button>
      </nav>` : ""}
    </section>

    ${saved.length ? `<details class="panel" style="margin-top:20px">
      <summary><span>保存回执</span><span class="hint">${saved.length} 份历史文本</span></summary>
      <div class="panel-body stack tight">
        ${saved.map(work => `<div><p>${escapeHTML(work.title)} · ${escapeHTML(work.characters)} 字符</p><p class="hint">${escapeHTML(work.path)}</p><p class="hint">陪伴作品库：${work.companion?.saved ? "已同步 · 项目 " + escapeHTML(work.companion.project_id) : "未同步 · " + escapeHTML(work.companion?.reason || "旧回执")}</p></div>`).join("")}
      </div>
    </details>` : ""}

    ${pendingCount ? `<button id="outbox-dock-btn" class="outbox-dock" type="button">
      <span class="pulse-dot" aria-hidden="true"></span>
      <span>成果箱有 <strong>${pendingCount}</strong> 份待分享作品</span>
    </button>` : ""}

    <aside class="works-outbox ${outboxDrawerOpen ? "is-drawer-open" : ""}" id="works-outbox-panel" aria-labelledby="works-outbox-title">
      <header class="row" style="justify-content:space-between">
        <div><span class="editorial-kicker" style="margin:0 0 4px">DISPATCH TRAY</span><h3 id="works-outbox-title" tabindex="-1" style="font-family:var(--serif);font-size:20px">成果箱（${pendingCount} 待分享）</h3></div>
        <button id="close-works-outbox" class="btn-small" type="button">收起</button>
      </header>
      <p class="hint">加入时保存版本快照，只有你确认点击「发送」后才会寄出。</p>
      <div class="list">
        ${outbox.map(item => {
          const state = outboxStates[item.status] || { label: item.status, tone: "" };
          const id = escapeHTML(item.id);
          return `<article class="works-post">
            <div class="item-title"><h4>${escapeHTML(item.title || "未命名成果")}</h4><span class="pill ${state.tone}">${escapeHTML(state.label)}</span></div>
            ${item.reason ? `<p class="hint">${escapeHTML(item.reason)}</p>` : ""}
            ${item.error ? `<p class="hint" data-tone="bad">${escapeHTML(item.error)}</p>` : ""}
            ${item.content ? `<details class="work"><summary><span class="work-title">查看保存的内容快照</span></summary><div class="work-detail"><pre class="text-preview">${escapeHTML(previewText(item.content))}</pre>${String(item.content).length > 800 ? '<p class="hint">仅显示前 800 字符，发送时使用完整内容。</p>' : ""}</div></details>` : ""}
            <div class="actions">
              ${item.work_id ? `<button class="btn-small" data-open-work="${escapeHTML(item.work_id)}" type="button">原作品</button>` : ""}
              ${item.status === "failed" ? `<button class="btn-small" data-outbox-retry="${id}" type="button">重新准备</button>` : ""}
              ${item.status === "pending" ? `<button class="btn-small btn-rose" data-outbox-send="${id}" type="button">确认发送</button>` : ""}
              ${!["sending", "discarded"].includes(item.status) ? `<button class="btn-small btn-ghost" data-outbox-discard="${id}" type="button">丢弃</button>` : ""}
            </div>
          </article>`;
        }).join("") || '<p class="empty">成果箱空空的。打开任意作品，点击「加入成果箱」。</p>'}
      </div>
    </aside>
  `;

  const kindButtons = [...document.querySelectorAll("#work-filters [data-filter]")];
  kindButtons.forEach(button => {
    button.onclick = () => { workFilter = button.dataset.filter; workPage = 0; renderWorks(); };
  });
  const search = $("work-search");
  search.oncompositionstart = () => { workSearchComposing = true; };
  search.oninput = search.oncompositionend = event => {
    if (event.type === "compositionend") workSearchComposing = false;
    if (workSearchComposing || event.isComposing || (event.type !== "compositionend" && search.value === workSearch)) return;
    if (search.value !== workSearch) { workSearch = search.value; workPage = 0; }
    renderWorks();
  };
  if (focusedFilter?.id) $(focusedFilter.id)?.focus();
  else if (focusedFilter?.dataset.filter) kindButtons.find(button => button.dataset.filter === focusedFilter.dataset.filter)?.focus();
  else if (focusedFilter?.tagName === "SUMMARY") $("works-management")?.querySelector("summary")?.focus();
  if (searchSelection) search.setSelectionRange(...searchSelection);
  if (pageCount > 1) {
    for (const [id, step] of [["works-prev-page", -1], ["works-next-page", 1]]) {
      $(id).onclick = () => {
        workPage += step;
        renderWorks();
        $("works-catalogue-title").focus({ preventScroll: true });
        $("works-catalogue-title").scrollIntoView({ block: "start" });
      };
    }
  }
  const openDrawer = () => { setOutboxDrawer(true); $("works-outbox-title").focus(); };
  $("jump-works-outbox").onclick = openDrawer;
  const dockBtn = $("outbox-dock-btn");
  if (dockBtn) dockBtn.onclick = openDrawer;
  const closeOutbox = $("close-works-outbox");
  if (closeOutbox) closeOutbox.onclick = () => setOutboxDrawer(false);
  const backdrop = $("works-outbox-backdrop");
  if (backdrop) backdrop.onclick = () => setOutboxDrawer(false);

  $("filter-work-references").onclick = () => { showWorkReferences = !showWorkReferences; companionOnly = false; workFilter = "all"; workPage = 0; renderWorks(); };
  $("filter-companion").onclick = () => { companionOnly = !companionOnly; workPage = 0; renderWorks(); };
  $("sync-companion").onclick = () => perform({ umo: s.umo, action: "companion_sync" });
  $("import-companion-works").onclick = async event => {
    const button = event.currentTarget;
    if (busy || button.disabled) return;
    button.disabled = true;
    notice("正在读取当前私聊可访问的陪伴作品…");
    try {
      const result = await api("POST", "action", { umo: s.umo, action: "companion_list_works" });
      const works = Array.isArray(result.works) ? result.works : [];
      if (!works.length) {
        notice("当前陪伴作品库没有可导入的文本作品。", "warn");
        return;
      }
      const ids = await pageChooseMany("选择要复制到本地作品库的作品（草稿也可以导入）", works, 10);
      if (ids?.length) {
        const versions = Object.fromEntries(works.filter(work => ids.includes(work.id)).map(work => [work.id, work.version_id]));
        await perform({ umo: s.umo, action: "companion_import_works", ids, versions });
      } else {
        notice("已取消导入。", "");
      }
    } catch (error) {
      notice("读取陪伴作品失败：" + error.message, "bad");
    } finally {
      button.disabled = false;
    }
  };
  $("rescan-works").onclick = () => perform({ umo: s.umo, action: "work_rescan" });
  $("toggle-archived").onclick = () => { showArchivedWorks = !showArchivedWorks; workPage = 0; renderWorks(); };
  $("add-text-work").onclick = async () => {
    const title = await pagePrompt("作品标题");
    if (!title?.trim()) return;
    const content = await pagePrompt("粘贴完整正文（最多20万字符）");
    if (!content?.trim()) return;
    perform({ umo: s.umo, action: "work_add_text", title, content });
  };
  const clearSelection = $("clear-works-selection");
  const selectionCount = $("works-selection-count");
  host.onchange = event => {
    const input = event.target;
    if (!input.matches("[data-compile-id]")) return;
    if (input.checked) compileSelection.add(input.dataset.compileId);
    else compileSelection.delete(input.dataset.compileId);
    selectionCount.textContent = `已选 ${compileSelection.size} 项（跨页保留）`;
    clearSelection.disabled = !compileSelection.size;
  };
  clearSelection.onclick = () => { compileSelection.clear(); renderWorks(); $("compile-works").focus(); };
  $("compile-works").onclick = async () => {
    const ids = [...compileSelection];
    const title = await pagePrompt("整篇作品标题（可勾选同名合稿及独立章节；若有不同版本，请只勾选要采用的版本。合订不代表完结）");
    if (!title?.trim()) return;
    if (await pageConfirm("按章节顺序整理合订？有草稿时生成合订草稿，不标记完结。原文件保留，不自动发送。")) {
      perform({ umo: s.umo, action: "work_compile", title: title.trim(), ...(ids.length ? { ids } : {}) });
    }
  };

  const cards = new Map([...host.querySelectorAll("[data-work-id]")].map(details => [details.dataset.workId, details]));
  pageEntries.flatMap(entry => entry.items).forEach(item => {
    const details = cards.get(item.id);
    if (!details) return;
    if (item.kind === "image") mountGallery(details, s, item);
    else if (item.kind === "text" || item.kind === "code") mountTextWork(details, s, item);
    else if (["audio", "video"].includes(item.display_kind)) mountWorkMedia(details, s, item);
    const share = details.querySelector("[data-share]");
    const saveImage = details.querySelector("[data-save-image]");
    if (saveImage) saveImage.onclick = () => perform({ umo: s.umo, action: "work_archive_image", id: item.id });
    const organize = details.querySelector("[data-organize]");
    if (organize) organize.onclick = async () => {
      if (!showArchivedWorks && !await pageConfirm("移出此作品及重复副本？可从“已移出”恢复，原文件和陪伴库不删除。")) return;
      perform({ umo: s.umo, action: showArchivedWorks ? "work_restore" : "work_archive", ids: item.aliases });
    };
    const archiveChapters = details.querySelector("[data-archive-chapters]");
    if (archiveChapters) archiveChapters.onclick = async () => {
      if (await pageConfirm("收起这份终稿关联的原章节？保留终稿，章节可在“已移出”恢复。")) perform({ umo: s.umo, action: "work_archive_chapters", id: item.id });
    };
    if (share) share.onclick = () => perform({ umo: s.umo, action: "work_to_outbox", id: item.id });
    const download = details.querySelector("[data-download]");
    if (download) download.onclick = async () => {
      download.disabled = true;
      try { await downloadWork(s, item); }
      catch (error) { notice("下载失败：" + error.message); }
      finally { download.disabled = false; }
    };
    const deleteBtn = details.querySelector("[data-delete-work]");
    if (deleteBtn) deleteBtn.onclick = async () => {
      if (!await pageConfirm(`彻底删除作品 "${item.title}"？此操作不可恢复，原文件保留。`)) return;
      perform({ umo: s.umo, action: "work_delete", id: item.id });
    };
    const finalizeBtn = details.querySelector("[data-finalize-draft]");
    if (finalizeBtn) finalizeBtn.onclick = () => perform({ umo: s.umo, action: "work_finalize_draft", id: item.id });
    const history = details.querySelector(".works-history");
    if (history) history.addEventListener("toggle", async () => {
      if (!history.open || history.dataset.loaded) return;
      history.dataset.loaded = "true";
      const body = history.querySelector(".works-history-body");
      body.textContent = "正在读取版本记录…";
      try {
        const { versions } = await api("POST", "action", { umo: s.umo, action: "work_versions", id: item.id });
        body.textContent = versions.length ? "" : "暂无历史版本。";
        for (const version of versions) {
          const row = document.createElement("div");
          row.className = "actions";
          const date = new Date(version.saved_at * 1000);
          const label = document.createElement("span");
          label.className = "hint";
          label.textContent = version.saved_at && Number.isFinite(date.getTime()) ? date.toLocaleString() : "保存时间未知";
          const restore = document.createElement("button");
          restore.type = "button";
          restore.className = "btn-small";
          restore.textContent = "恢复此版本";
          restore.onclick = async () => {
            if (await pageConfirm("恢复此历史版本作为当前草稿？不会自动定稿或发送。")) {
              await perform({ umo: s.umo, action: "work_restore_version", id: item.id, version_id: version.id });
            }
          };
          row.append(label, restore);
          body.append(row);
        }
      } catch (error) {
        delete history.dataset.loaded;
        body.textContent = "版本记录读取失败：" + error.message + "；可重新展开重试。";
      }
    });
  });

  document.querySelectorAll("[data-outbox-send]").forEach(button => {
    button.onclick = async () => {
      if (await pageConfirm("发送这份成果到当前对象？")) perform({ umo: s.umo, action: "outbox", id: button.dataset.outboxSend, operation: "send" });
    };
  });
  document.querySelectorAll("[data-outbox-retry]").forEach(button => {
    button.onclick = () => perform({ umo: s.umo, action: "outbox", id: button.dataset.outboxRetry, operation: "retry" });
  });
  document.querySelectorAll("[data-outbox-discard]").forEach(button => {
    button.onclick = async () => {
      if (await pageConfirm("丢弃这份待分享成果？")) perform({ umo: s.umo, action: "outbox", id: button.dataset.outboxDiscard, operation: "discard" });
    };
  });
  document.querySelectorAll("[data-open-work]").forEach(button => {
    button.onclick = () => {
      setOutboxDrawer(false);
      const id = button.dataset.openWork;
      const index = entries.findIndex(entry => entry.items.some(item => item.aliases.includes(id)));
      if (index < 0) { notice("原作品不在当前筛选或目录中。"); return; }
      const destination = Math.floor(index / workPageSize);
      if (destination !== workPage) {
        workPage = destination;
        renderWorks(id);
      } else {
        const work = entries[index].items.find(item => item.aliases.includes(id));
        const details = cards.get(work.id);
        const parent = details.closest("[data-work-series]");
        if (parent) parent.open = true;
        details.open = true;
        details.querySelector("summary").focus({ preventScroll: true });
        details.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    };
    if (button.dataset.openWork === openWorkId) button.onclick();
  });
}

$("works-target").onchange = () => {
  if (typeof selectGlobalTarget === "function") selectGlobalTarget($("works-target").value);
  else renderWorks();
};
