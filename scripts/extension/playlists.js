// Playlists via the internal requests YouTube itself uses for "Save"
const lists = new Map(), waiting = [];  // video id -> [{id, title, has}] or "error"
let running = 0, known = [];
const stored = name => JSON.parse(localStorage[name] || "[]");
const pageValue = name => {
  for (const s of document.scripts) {
    const m = s.textContent.match(new RegExp(`"${name}":"?([^",}]+)`));
    if (m) return m[1];
  }
};

// Watch later first, then the saved order, new ones alphabetically
function sorted(items) {
  const order = stored("ytdlOrder");
  const rank = p => p.id === "WL" ? -1 : order.includes(p.id) ? order.indexOf(p.id) : order.length;
  return [...items].sort((a, b) => rank(a) - rank(b) || a.title.localeCompare(b.title));
}

async function api(path, body) {
  const sid = (document.cookie.match(/(?:^|; )(?:__Secure-3PAPISID|SAPISID)=([^;]+)/) || [])[1];
  if (!sid) throw new Error("not signed in");
  const time = Math.floor(Date.now() / 1000);
  const digest = await crypto.subtle.digest("SHA-1", new TextEncoder().encode(`${time} ${sid} ${location.origin}`));
  const hash = [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, "0")).join("");
  const headers = {"Content-Type": "application/json", "Authorization": `SAPISIDHASH ${time}_${hash}`,
    "X-Goog-AuthUser": pageValue("SESSION_INDEX") || "0"};
  const delegated = pageValue("DELEGATED_SESSION_ID");
  if (delegated) headers["X-Goog-PageId"] = delegated;
  const client = {clientName: "WEB", clientVersion: pageValue("INNERTUBE_CLIENT_VERSION") || "2.20261201.00.00"};
  const r = await fetch(`/youtubei/v1/${path}?prettyPrint=false`,
    {method: "POST", headers, body: JSON.stringify({context: {client}, ...body})});
  if (!r.ok) throw new Error("HTTP " + r.status);
  return r.json();
}

function findLists(node, out = []) {
  if (node && typeof node === "object") {
    if (node.playlistId && node.containsSelectedVideos) {
      const title = node.title?.simpleText || node.title?.runs?.map(r => r.text).join("") || node.playlistId;
      out.push({id: node.playlistId, title, has: node.containsSelectedVideos === "ALL"});
    } else Object.values(node).forEach(v => findLists(v, out));
  }
  return out;
}

function next() {
  while (running < 2 && waiting.length) {
    const video = waiting.shift();
    running++;
    api("playlist/get_add_to_playlist", {videoIds: [video], excludeWatchLater: false})
      .then(data => {
        const found = findLists(data);
        if (!found.length) throw new Error("no playlists in the response");
        known = found;
        lists.set(video, found);
      })
      .catch(e => { console.warn("ytdl playlists:", e.message); lists.set(video, "error"); })
      .finally(() => { running--; redraw(); next(); });
  }
}

async function toggle(video, item) {
  const action = item.has ? {action: "ACTION_REMOVE_VIDEO_BY_VIDEO_ID", removedVideoId: video}
                          : {action: "ACTION_ADD_VIDEO", addedVideoId: video};
  try {
    const result = await api("browse/edit_playlist", {playlistId: item.id, actions: [action]});
    if (result.status !== "STATUS_SUCCEEDED") throw new Error(result.status);
    item.has = !item.has;
  } catch (e) {
    console.warn("ytdl playlists:", e.message);
    alert("Could not change the playlist: " + e.message);
  }
}

function bookmark(filled) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
  svg.setAttribute("viewBox", "0 0 24 24");
  path.setAttribute("d", "M6 3h12v18l-6-4-6 4z");
  path.setAttribute("fill", filled ? "currentColor" : "none");
  path.setAttribute("stroke", "currentColor");
  path.setAttribute("stroke-width", "2");
  svg.appendChild(path);
  return svg;
}

function draw(row) {
  const video = row.dataset.video, data = lists.get(video);
  const shown = Array.isArray(data) ? sorted(data).filter(p => !stored("ytdlHidden").includes(p.id)) : [];
  const key = data === "error" ? "error" : shown.map(p => p.id + p.has).join();
  let box = row.querySelector(".ytdl-lists");
  if (box && box.dataset.key === key) return;
  if (!box) row.appendChild(box = el("div", {className: "ytdl-lists"}));
  box.dataset.key = key;
  box.replaceChildren(...(data === "error" ? [el("span", {className: "ytdl-meta", textContent: "playlists unavailable"})] :
    shown.map(item => el("button", {title: item.title, className: item.has ? "ytdl-in" : "", onclick: e => {
      e.stopPropagation();
      e.currentTarget.disabled = true;
      toggle(video, item).then(() => { box.dataset.key = ""; redraw(); });
    }}, bookmark(item.has), el("span", {textContent: item.title})))));
}

const redraw = () => document.querySelectorAll(".ytdl-row[data-video]").forEach(draw);

function playlists(row, video) {
  row.dataset.video = video;
  const top = row.getBoundingClientRect().top;
  if (!row.closest(".ytdl-hidden") && !lists.has(video) && !waiting.includes(video) && top < innerHeight + 600 && top > -600) {
    waiting.push(video);
    next();
  }
  draw(row);
}

// ---------- settings panel ----------
function fillMenu(menu) {
  const size = el("select", {onchange: () => { localStorage.ytdlSize = size.value; listMode(); }},
    el("option", {value: "120", textContent: "Medium"}), el("option", {value: "168", textContent: "Large"}));
  size.value = localStorage.ytdlSize === "168" ? "168" : "120";

  let dragged = null;
  const save = ids => { localStorage.ytdlOrder = JSON.stringify(ids); fillMenu(menu); redraw(); };
  const all = sorted(known);
  const items = all.map(p => {
    const box = el("input", {type: "checkbox", checked: !stored("ytdlHidden").includes(p.id), onchange: () => {
      const set = new Set(stored("ytdlHidden"));
      box.checked ? set.delete(p.id) : set.add(p.id);
      localStorage.ytdlHidden = JSON.stringify([...set]);
      redraw();
    }});
    const fixed = p.id === "WL";
    const line = el("div", {className: "ytdl-item", draggable: !fixed}, el("b", {textContent: fixed ? "📌" : "≡"}),
      el("label", {}, box, " " + p.title));
    line.ondragstart = e => { dragged = p.id; e.dataTransfer?.setData("text/plain", p.id); };
    line.ondragover = e => { if (!fixed && dragged) e.preventDefault(); };
    line.ondrop = e => {
      e.preventDefault();
      if (fixed || !dragged || dragged === p.id) return;
      const ids = all.map(x => x.id), from = ids.indexOf(dragged), to = ids.indexOf(p.id);
      ids.splice(to, 0, ...ids.splice(from, 1));
      save(ids);
    };
    return line;
  });
  menu.replaceChildren(el("label", {}, "Row size ", size), el("div", {textContent: "Playlists (drag to reorder)"}),
    ...(items.length ? items : [el("div", {textContent: "Still loading, reopen in a moment"})]),
    el("button", {textContent: "Reset order to A–Z", onclick: () => save([])}), ...filterList());
}

function settingsButton(bar) {
  if (bar.querySelector(".ytdl-pick")) return;
  bar.appendChild(el("button", {className: "ytdl-pick", textContent: "⚙ Settings", onclick: () => {
    const open = document.getElementById("ytdl-menu");
    if (open) return open.remove();
    const menu = el("div", {id: "ytdl-menu"});
    document.body.appendChild(menu);
    fillMenu(menu);
  }}));
}
