const states = new Map(), checked = new Map();
const LABELS = {queued: "Queued", added: "✓ Added", downloaded: "✓ Downloaded", offline: "App not running", failed: "⚠ Failed, retry"};
const videoId = url => (String(url).match(/(?:[?&]v=|\/shorts\/)([\w-]{11})/) || [])[1];
const el = (tag, props, ...children) => {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...children);
  return e;
};

function send(path, data, callback) {
  try {
    chrome.runtime.sendMessage({path, data}, callback);
  } catch {
    callback(null);  // расширение перезагрузили, нужно обновить страницу
  }
}

function paint(b, id) {
  b.dataset.id = id;
  const state = states.get(id);
  const text = b.dataset.idle === "⬇" && state === "downloaded" ? "✓" : LABELS[state] || state || b.dataset.idle;  // state может быть "Video 45%"
  if (b.textContent !== text) b.textContent = text;
  b.classList.toggle("ytdl-done", state === "downloaded");
  b.classList.toggle("ytdl-queued", state === "queued" || /%$/.test(state || ""));
  b.classList.toggle("ytdl-failed", state === "failed");
}

function makeButton(idle, getUrl) {
  const b = el("div", {className: "ytdl-btn", title: "Download with ytdl", textContent: idle});
  b.dataset.idle = idle;
  b.addEventListener("click", e => {
    e.preventDefault();
    e.stopPropagation();
    const id = videoId(getUrl());
    if (!id) return;
    send("add", {id}, result => {
      states.set(id, result || "offline");
      paint(b, id);
    });
  }, true);
  return b;
}

// ---------- список на странице подписок ----------
const leaf = (item, pattern) => [...item.querySelectorAll("span, div, badge-shape")]
  .filter(e => !e.children.length && !e.closest(".ytdl-row"))
  .map(e => e.textContent.trim()).find(t => pattern.test(t)) || "";

function buildRow(item) {
  const own = e => !e.closest(".ytdl-row");
  const links = [...item.querySelectorAll('a[href*="/watch?v="]')].filter(own);
  const id = links.length && videoId(links[0].href);
  const old = item.querySelector(":scope > .ytdl-row");
  const title = (item.querySelector("h3")?.textContent || "").trim();
  if (!id || !title) return;
  const channel = [...item.querySelectorAll('a[href^="/@"], a[href^="/channel/"]')]
    .filter(own).find(a => a.textContent.trim());
  const date = leaf(item, /(ago|назад|^vor |Premier|Scheduled|Премьера|Запланир)/i);
  const time = leaf(item, /^\d+(:\d\d)+$/);
  // сколько просмотрено: берём из скрытой карточки YouTube
  const watched = item.querySelector('yt-thumbnail-overlay-progress-bar-view-model [style*="width"], ' +
    'ytd-thumbnail-overlay-resume-playback-renderer #progress, [class*="WatchedProgressBarSegment"]')?.style.width || "";
  const key = [id, title, date, time, watched].join("|");
  if (old && old.dataset.key === key) {
    paint(old.querySelector(".ytdl-btn"), id);
    return playlists(old, id);
  }
  old?.remove();

  const url = "/watch?v=" + id;
  const row = el("div", {className: "ytdl-row"},
    el("a", {className: "ytdl-thumb", href: url},
      el("img", {src: `https://i.ytimg.com/vi/${id}/mqdefault.jpg`, loading: "lazy"}),
      el("span", {textContent: time || "LIVE"}),
      watched ? el("i", {style: "width:" + watched}) : ""),
    el("div", {className: "ytdl-info"},
      el("a", {className: "ytdl-title", href: url, textContent: title}),
      el("div", {className: "ytdl-meta"},
        channel ? el("a", {href: channel.href, textContent: channel.textContent.trim()}) : "",
        date ? " · " + date : ""),
      el("div", {className: "ytdl-actions"}, makeButton("⬇ Download", () => url), ...(channel ? [filterButton()] : []))));
  row.dataset.key = key;
  row.dataset.title = title;
  if (channel) {
    row.dataset.channel = new URL(channel.href).pathname;
    row.dataset.name = channel.textContent.trim();
  }
  item.appendChild(row);
  item.classList.add("ytdl-ready");
  paint(row.querySelector(".ytdl-btn"), id);
  playlists(row, id);
}

function listMode() {
  const here = location.pathname === "/feed/subscriptions";
  let bar = document.getElementById("ytdl-bar");
  if (!bar) {
    const toggle = el("button", {onclick: () => {
      localStorage.ytdlList = localStorage.ytdlList === "off" ? "on" : "off";
      listMode();
    }});
    bar = el("div", {id: "ytdl-bar"}, toggle);
    document.body.appendChild(bar);
  }
  settingsButton(bar);
  const on = here && localStorage.ytdlList !== "off";
  if (!on) document.getElementById("ytdl-menu")?.remove();
  bar.style.display = here ? "" : "none";
  bar.firstChild.textContent = on ? "Default view" : "List view";
  document.documentElement.classList.toggle("ytdl-list", on);
  const large = localStorage.ytdlSize === "168";
  document.documentElement.style.setProperty("--ytdl-h", large ? "168px" : "120px");
  document.documentElement.style.setProperty("--ytdl-rows", large ? "4" : "3");
  if (on) {
    document.querySelectorAll("ytd-rich-item-renderer").forEach(buildRow);
    applyFilters();
  }
}

// ---------- кнопки на миниатюрах и под плеером ----------
function scan() {
  listMode();
  for (const a of document.querySelectorAll('a[href*="/watch?v="], a[href^="/shorts/"]')) {
    const id = videoId(a.href);
    if (!id || !a.querySelector("img") || a.closest(".ytdl-row")) continue;
    let b = a.querySelector(":scope > .ytdl-btn");
    if (!b) {
      a.style.position = "relative";
      a.appendChild(b = makeButton("⬇", () => a.href));
    }
    paint(b, id);
  }

  const main = document.getElementById("ytdl-main") || Object.assign(makeButton("⬇ Download", () => location.href), {id: "ytdl-main"});
  const actions = [...document.querySelectorAll("ytd-watch-metadata #actions-inner, ytd-watch-metadata #actions")]
    .find(e => e.offsetParent);
  const place = location.pathname === "/watch" && actions ? actions : document.body;
  if (main.parentElement !== place) place.prepend(main);
  main.classList.toggle("ytdl-float", place === document.body);
  const current = videoId(location.href);
  main.style.display = current && !document.fullscreenElement ? "" : "none";
  if (current) paint(main, current);

  const now = Date.now();
  const ids = [...new Set([...document.querySelectorAll(".ytdl-btn[data-id]")].map(b => b.dataset.id))]
    .filter(v => now - (checked.get(v) || 0) > 1500).slice(0, 200);
  if (!ids.length) return;
  ids.forEach(v => checked.set(v, now));
  send("status", {ids}, result => {
    if (!result) return;
    for (const v of ids) {
      if (result.progress?.[v]) states.set(v, result.progress[v]);
      else if (result.failed?.includes(v)) states.set(v, "failed");
      else if (result.done.includes(v)) states.set(v, "downloaded");
      else if (result.queued.includes(v)) states.set(v, "queued");
      else if (states.get(v) !== "added") states.delete(v);
    }
  });
}
setInterval(scan, 1000);
