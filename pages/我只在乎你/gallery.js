"use strict";
const previewCache = new Map();
const previewQueue = [];
let previewActive = 0;
let stopWorkMedia = null;
let activeLightboxOverlay = null;

function queuePreview(job) {
  previewQueue.push(job);
  const run = () => {
    if (previewActive >= 2 || !previewQueue.length) return;
    previewActive += 1;
    Promise.resolve()
      .then(previewQueue.shift())
      .catch(() => {})
      .finally(() => { previewActive -= 1; run(); });
  };
  run();
}

function detailHost(details) {
  return details.querySelector(".work-detail");
}

function closeWorkLightbox() {
  if (!activeLightboxOverlay) return;
  const overlay = activeLightboxOverlay;
  activeLightboxOverlay = null;
  if (typeof overlay._cleanup === "function") overlay._cleanup();
  if (typeof overlay.remove === "function") overlay.remove();
}

function openWorkLightbox({ title, subtitle = "", mode = "image", src = "", content = "", onDownload = null, onShare = null }) {
  if (!document || !document.body || typeof document.createElement !== "function") return;
  closeWorkLightbox();
  const previous = document.activeElement;
  const overlay = document.createElement("div");
  overlay.className = "lightbox-overlay";
  const shell = document.createElement("section");
  shell.className = "lightbox-shell";
  shell.setAttribute("role", "dialog");
  shell.setAttribute("aria-modal", "true");
  shell.setAttribute("aria-label", title || "作品预览");

  const head = document.createElement("header");
  head.className = "lightbox-head";
  const titleWrap = document.createElement("div");
  titleWrap.className = "lightbox-title";
  const heading = document.createElement("h3");
  heading.textContent = title || "未命名作品";
  titleWrap.append(heading);
  if (subtitle) {
    const sub = document.createElement("p");
    sub.textContent = subtitle;
    titleWrap.append(sub);
  }
  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "btn-small lightbox-close";
  closeBtn.textContent = "关闭预览";
  head.append(titleWrap, closeBtn);

  const stage = document.createElement("div");
  stage.className = mode === "text" ? "lightbox-stage is-reader" : "lightbox-stage";
  if (mode === "image") {
    const img = document.createElement("img");
    img.src = src;
    img.alt = title || "作品图片";
    stage.append(img);
  } else {
    let fontSize = 16;
    const prose = document.createElement("article");
    prose.className = "lightbox-reader-prose";
    prose.textContent = content || "（空文件）";
    stage.append(prose);
    const sizeTools = document.createElement("div");
    sizeTools.className = "actions";
    const smaller = document.createElement("button");
    smaller.type = "button";
    smaller.className = "btn-small btn-dark-ghost";
    smaller.textContent = "A-";
    smaller.onclick = () => { fontSize = Math.max(13, fontSize - 2); prose.style.fontSize = fontSize + "px"; };
    const larger = document.createElement("button");
    larger.type = "button";
    larger.className = "btn-small btn-dark-ghost";
    larger.textContent = "A+";
    larger.onclick = () => { fontSize = Math.min(24, fontSize + 2); prose.style.fontSize = fontSize + "px"; };
    sizeTools.append(smaller, larger);
    head.insertBefore(sizeTools, closeBtn);
  }

  const foot = document.createElement("footer");
  foot.className = "lightbox-foot";
  const tip = document.createElement("span");
  tip.className = "hint";
  tip.textContent = mode === "image" ? "按 Esc 或点击空白处退出大图预览" : "沉浸阅读模式 · 按 Esc 退出";
  const actions = document.createElement("div");
  actions.className = "actions";
  if (typeof onShare === "function") {
    const shareBtn = document.createElement("button");
    shareBtn.type = "button";
    shareBtn.className = "btn-small btn-rose";
    shareBtn.textContent = "加入成果箱";
    shareBtn.onclick = () => { onShare(); closeWorkLightbox(); };
    actions.append(shareBtn);
  }
  if (typeof onDownload === "function") {
    const dlBtn = document.createElement("button");
    dlBtn.type = "button";
    dlBtn.className = "btn-small";
    dlBtn.textContent = "下载原文件";
    dlBtn.onclick = () => onDownload();
    actions.append(dlBtn);
  }
  const doneBtn = document.createElement("button");
  doneBtn.type = "button";
  doneBtn.className = "btn-small btn-primary";
  doneBtn.textContent = "关闭";
  actions.append(doneBtn);
  foot.append(tip, actions);

  shell.append(head, stage, foot);
  overlay.append(shell);

  const onKeydown = event => {
    if (event.key === "Escape") {
      event.preventDefault();
      closeWorkLightbox();
    }
  };
  overlay._cleanup = () => {
    if (typeof document.removeEventListener === "function") document.removeEventListener("keydown", onKeydown);
    if (previous?.isConnected && typeof previous.focus === "function") previous.focus();
  };
  if (typeof document.addEventListener === "function") document.addEventListener("keydown", onKeydown);
  overlay.onclick = event => { if (event.target === overlay) closeWorkLightbox(); };
  closeBtn.onclick = doneBtn.onclick = closeWorkLightbox;

  activeLightboxOverlay = overlay;
  document.body.append(overlay);
  if (typeof closeBtn.focus === "function") closeBtn.focus();
}

async function resolveWorkImage(session, item) {
  const key = session.umo + ":" + item.id + ":" + (item.modified_at || "");
  let source = previewCache.get(key);
  if (!source) {
    const result = await api("POST", "action", { umo: session.umo, action: "work_image", id: item.id });
    source = result.image;
    previewCache.set(key, source);
    if (previewCache.size > 24) previewCache.delete(previewCache.keys().next().value);
  }
  return source;
}

function mountGallery(details, session, item) {
  let loaded = false;
  let cachedSrc = "";
  const thumbFrame = typeof details.querySelector === "function" ? details.querySelector(".works-thumb-frame") : null;
  const loadThumb = () => {
    if (!thumbFrame || !["local", "remote"].includes(item.availability)) return;
    queuePreview(async () => {
      if (details.isConnected === false) return;
      try {
        const source = await resolveWorkImage(session, item);
        cachedSrc = source;
        if (details.isConnected === false) return;
        const img = document.createElement("img");
        img.src = source;
        img.alt = item.title || "作品缩略图";
        img.loading = "lazy";
        thumbFrame.innerHTML = "";
        thumbFrame.append(img);
        const badge = document.createElement("span");
        badge.className = "works-thumb-zoom";
        badge.textContent = "大图";
        thumbFrame.append(badge);
        thumbFrame.onclick = event => {
          event.preventDefault();
          event.stopPropagation();
          openWorkLightbox({
            title: item.title,
            subtitle: item.path || item.url || "",
            mode: "image",
            src: source,
            onShare: ["local", "inline", "remote"].includes(item.availability)
              ? () => perform({ umo: session.umo, action: "work_to_outbox", id: item.id })
              : null,
            onDownload: item.availability === "local" && typeof downloadWork === "function"
              ? () => downloadWork(session, item)
              : null,
          });
        };
      } catch {
        // 缩略图加载失败时保留默认画框图标，不打断浏览
      }
    });
  };
  loadThumb();

  const load = () => {
    if (loaded) return;
    loaded = true;
    const host = detailHost(details);
    const meta = document.createElement("p");
    meta.className = "hint";
    meta.textContent = "正在加载图片…";
    host.append(meta);
    queuePreview(async () => {
      try {
        const source = cachedSrc || await resolveWorkImage(session, item);
        cachedSrc = source;
        const image = document.createElement("img");
        image.className = "preview";
        image.alt = item.title;
        image.loading = "lazy";
        image.src = source;
        image.title = "点击打开灯箱大图";
        image.onclick = () => openWorkLightbox({
          title: item.title,
          subtitle: item.path || item.url || "",
          mode: "image",
          src: source,
          onShare: ["local", "inline", "remote"].includes(item.availability)
            ? () => perform({ umo: session.umo, action: "work_to_outbox", id: item.id })
            : null,
          onDownload: item.availability === "local" && typeof downloadWork === "function"
            ? () => downloadWork(session, item)
            : null,
        });
        meta.replaceWith(image);
      } catch (error) {
        meta.textContent = "图片未能加载：" + error.message + "；原服务可能已离线。";
        meta.dataset.tone = "bad";
      }
    });
  };
  details.addEventListener("toggle", () => { if (details.open) load(); });
  if (details.open) load();
}

function mountWorkMedia(details, session, item) {
  const host = detailHost(details);
  const status = document.createElement("p");
  status.className = "hint";
  status.setAttribute("role", "status");
  host.append(status);
  if (item.availability !== "local" || item.media_preview !== "ready") {
    status.textContent = item.availability !== "local" ? "本地媒体文件缺失或不可用，无法预览。"
      : item.media_preview === "too_large" ? "媒体超过 256 MB 预览上限。"
      : item.media_preview === "empty" ? "媒体文件为空，无法预览。" : "此媒体格式不支持网页预览。";
    return;
  }

  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "加载" + (item.media_kind === "audio" ? "音频" : "视频") + "播放器";
  host.append(button);
  let player = null;
  let objectURL = null;
  let activation = 0;
  const stop = () => {
    ++activation;
    if (stopWorkMedia === stop) stopWorkMedia = null;
    if (player) {
      player.pause();
      player.removeAttribute("src");
      player.load();
      player.remove();
      player = null;
    }
    if (objectURL) { URL.revokeObjectURL(objectURL); objectURL = null; }
    status.textContent = "";
    button.hidden = false;
  };
  button.onclick = () => {
    if (!details.open || !details.isConnected || stopWorkMedia === stop) return;
    if (stopWorkMedia) stopWorkMedia();
    stopWorkMedia = stop;
    button.hidden = true;
    status.textContent = "正在准备播放器…";
    const requested = ++activation;
    queuePreview(async () => {
      if (requested !== activation || !details.open || !details.isConnected) return;
      try {
        const { token } = await api("POST", "action", { umo: session.umo, action: "work_media", id: item.id });
        if (requested !== activation || !details.open || !details.isConnected) return;
        if (typeof token !== "string" || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(token)) throw new Error("未收到有效的媒体凭据");
        player = document.createElement(item.media_kind === "audio" ? "audio" : "video");
        player.className = "preview";
        player.controls = true;
        player.preload = "metadata";
        player.playsInline = true;
        player.setAttribute("aria-label", item.title || button.textContent);
        let fallbackUsed = false;
        const cannotPlay = () => {
          if (requested !== activation) return;
          stop();
          status.textContent = "预览播放失败。若原文件仍可下载，可以用本地播放器打开。";
        };
        player.addEventListener("error", async () => {
          if (requested !== activation) return;
          const mime = /\.wav$/i.test(item.path || item.title || "") ? "audio/wav"
            : /\.mp3$/i.test(item.path || item.title || "") ? "audio/mpeg" : "";
          if (fallbackUsed || item.media_kind !== "audio" || !mime || !(item.bytes > 0 && item.bytes <= 10 * 1024 * 1024)) {
            cannotPlay();
            return;
          }
          fallbackUsed = true;
          status.textContent = "串流失败，正在尝试读取本地音频…";
          try {
            const result = await api("POST", "action", { umo: session.umo, action: "work_download", id: item.id });
            if (requested !== activation || !details.open || !details.isConnected) return;
            if (typeof result.base64 !== "string" || result.base64.length > Math.ceil(10 * 1024 * 1024 / 3) * 4) throw new Error("音频超过备用预览限制");
            const bytes = Uint8Array.from(atob(result.base64), char => char.charCodeAt(0));
            objectURL = URL.createObjectURL(new Blob([bytes], { type: mime }));
            player.src = objectURL;
          } catch {
            cannotPlay();
          }
        });
        player.addEventListener("loadedmetadata", () => {
          if (requested === activation) status.textContent = "";
        });
        player.src = "/api/v1/files/tokens/" + token;
        status.textContent = "";
        host.append(player);
      } catch (error) {
        if (requested !== activation) return;
        stop();
        status.textContent = "无法加载媒体：" + error.message;
      }
    });
  };
  details.addEventListener("toggle", () => {
    if (!details.open && stopWorkMedia === stop) stop();
  });
}

function mountTextWork(details, session, item) {
  let loaded = false;
  let loadedContent = "";
  const load = () => {
    if (loaded) return;
    loaded = true;
    const host = detailHost(details);
    const status = document.createElement("p");
    status.className = "hint";
    status.textContent = "正在读取正文…";
    host.append(status);
    queuePreview(async () => {
      try {
        const result = await api("POST", "action", { umo: session.umo, action: "work_read", id: item.id });
        loadedContent = result.content || "（空文件）";
        const wrap = document.createElement("div");
        wrap.className = "stack tight";
        const bar = document.createElement("div");
        bar.className = "row";
        const meta = document.createElement("span");
        meta.className = "hint grow";
        meta.textContent = `共 ${loadedContent.length} 字符`;
        const readBtn = document.createElement("button");
        readBtn.type = "button";
        readBtn.className = "btn-small btn-ghost";
        readBtn.textContent = "沉浸阅读";
        readBtn.onclick = () => openWorkLightbox({
          title: item.title,
          subtitle: `${loadedContent.length} 字符`,
          mode: "text",
          content: loadedContent,
          onShare: ["local", "inline", "remote"].includes(item.availability)
            ? () => perform({ umo: session.umo, action: "work_to_outbox", id: item.id })
            : null,
          onDownload: item.availability === "local" && typeof downloadWork === "function"
            ? () => downloadWork(session, item)
            : null,
        });
        bar.append(meta, readBtn);
        const pre = document.createElement("pre");
        pre.className = "text-preview";
        pre.textContent = loadedContent;
        wrap.append(bar, pre);
        status.replaceWith(wrap);
      } catch (error) {
        status.textContent = "读取失败：" + error.message;
        status.dataset.tone = "bad";
      }
    });
  };
  details.addEventListener("toggle", () => { if (details.open) load(); });
  if (details.open) load();
}
