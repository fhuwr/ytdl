const done = new Set(), checked = new Map();
const videoId = url => (String(url).match(/(?:[?&]v=|\/shorts\/)([\w-]{11})/) || [])[1];

function send(path, data, callback) {
  try {
    chrome.runtime.sendMessage({path, data}, callback);
  } catch {
    callback(null);  // расширение перезагрузили, нужно обновить страницу
  }
}

function paint(b, id) {
  if (b.dataset.id !== id) {  // YouTube переиспользует элементы
    b.dataset.id = id;
    delete b.dataset.msg;
  }
  const text = done.has(id) ? "✓ downloaded" : b.dataset.msg || b.dataset.idle;
  if (b.textContent !== text) b.textContent = text;
  b.classList.toggle("ytdl-done", done.has(id));
}

function makeButton(idle, getUrl) {
  const b = document.createElement("div");
  b.className = "ytdl-btn";
  b.dataset.idle = b.textContent = idle;
  b.title = "Download with ytdl";
  b.addEventListener("click", e => {
    e.preventDefault();
    e.stopPropagation();
    const id = videoId(getUrl());
    if (!id) return;
    b.dataset.id = id;
    b.dataset.msg = "…";
    paint(b, id);
    send("add", {id}, result => {
      if (result === "downloaded") done.add(id);
      b.dataset.msg = result ? "✓ " + result : "app not running";
      paint(b, id);
    });
  }, true);
  return b;
}

function scan() {
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href*="/watch?v="], a[href^="/shorts/"]')) {
    const id = videoId(a.href);
    if (!id || !a.querySelector("img")) continue;
    let b = a.querySelector(":scope > .ytdl-btn");
    if (!b) {
      a.style.position = "relative";
      a.appendChild(b = makeButton("⬇", () => a.href));
    }
    paint(b, id);
    seen.add(id);
  }

  // кнопка на странице видео: рядом с лайками, а если их нет, то в углу окна
  const main = document.getElementById("ytdl-main") || Object.assign(makeButton("⬇ Download", () => location.href), {id: "ytdl-main"});
  const actions = [...document.querySelectorAll("ytd-watch-metadata #actions-inner, ytd-watch-metadata #actions")]
    .find(e => e.offsetParent);
  const place = location.pathname === "/watch" && actions ? actions : document.body;
  if (main.parentElement !== place) place.prepend(main);
  main.classList.toggle("ytdl-float", place === document.body);
  const id = videoId(location.href);
  main.style.display = id && !document.fullscreenElement ? "" : "none";
  if (id) {
    paint(main, id);
    seen.add(id);
  }

  const now = Date.now();
  const ids = [...seen].filter(v => now - (checked.get(v) || 0) > 10000).slice(0, 200);
  if (!ids.length) return;
  ids.forEach(v => checked.set(v, now));
  send("status", {ids}, result => {
    if (!result) return;
    ids.forEach(v => result.includes(v) ? done.add(v) : done.delete(v));
  });
}
setInterval(scan, 1000);
