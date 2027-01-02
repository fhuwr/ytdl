// Per-channel title filters: {channel path: {name, items: [{text, on}]}}
const readFilters = () => JSON.parse(localStorage.ytdlFilters || "{}");

function changeFilters(channel, name, change) {
  const all = readFilters(), entry = all[channel] || {name, items: []};
  change(entry.items);
  if (entry.items.length) all[channel] = entry;
  else delete all[channel];
  localStorage.ytdlFilters = JSON.stringify(all);
  applyFilters();
}

const matches = (entry, title) =>
  !!entry && entry.items.some(f => f.on && title.toLocaleLowerCase().includes(f.text.toLocaleLowerCase()));

function applyFilters() {
  const all = readFilters();
  for (const row of document.querySelectorAll(".ytdl-row[data-channel]")) {
    row.parentElement.classList.toggle("ytdl-hidden", matches(all[row.dataset.channel], row.dataset.title));
    row.querySelector(".ytdl-filter")?.classList.toggle("ytdl-active", !!all[row.dataset.channel]);
  }
}

function openFilters(channel, name) {
  document.getElementById("ytdl-dialog")?.remove();
  const input = el("input", {placeholder: "Word or phrase to hide"});
  const list = el("div", {className: "ytdl-phrases"}), count = el("small");
  const dialog = el("div", {id: "ytdl-dialog"});

  const edit = (line, i, text) => {
    const old = line.querySelector("input");
    const save = value => {
      if (value.trim()) changeFilters(channel, name, items => items[i].text = value.trim());
      render();
    };
    if (old) return save(old.value);
    const field = el("input", {value: text});
    field.onkeydown = e => {
      e.stopPropagation();
      if (e.key === "Enter") save(field.value);
      if (e.key === "Escape") render();
    };
    line.firstChild.replaceWith(field);
    field.focus();
  };

  const render = () => {
    const entry = readFilters()[channel];
    list.replaceChildren(...(entry?.items || []).map((f, i) => el("div", {className: "ytdl-phrase" + (f.on ? "" : " ytdl-off")},
      el("span", {textContent: f.text}),
      el("button", {textContent: "✏", title: "Edit (Enter saves, Esc cancels)",
        onclick: e => edit(e.currentTarget.parentElement, i, f.text)}),
      el("button", {textContent: f.on ? "👁" : "🚫", title: f.on ? "Disable filter" : "Enable filter",
        onclick: () => { changeFilters(channel, name, items => items[i].on = !items[i].on); render(); }}),
      el("button", {textContent: "🗑", title: "Delete",
        onclick: () => { changeFilters(channel, name, items => items.splice(i, 1)); render(); }}))));
    const hiddenNow = [...document.querySelectorAll(".ytdl-hidden > .ytdl-row")]
      .filter(r => r.dataset.channel === channel).length;
    count.textContent = `Hidden on this page: ${hiddenNow}`;
  };
  const add = () => {
    const text = input.value.trim();
    if (text) changeFilters(channel, name, items => {
      if (!items.some(f => f.text.toLocaleLowerCase() === text.toLocaleLowerCase())) items.push({text, on: true});
    });
    input.value = "";
    render();
  };
  input.onkeydown = e => {
    e.stopPropagation();  // горячие клавиши YouTube не должны срабатывать
    if (e.key === "Enter") add();
    if (e.key === "Escape") dialog.remove();
  };
  dialog.onclick = e => { if (e.target === dialog) dialog.remove(); };
  dialog.appendChild(el("div", {className: "ytdl-box"},
    el("b", {textContent: name}),
    el("div", {className: "ytdl-add"}, input, el("button", {textContent: "Add", onclick: add})),
    list, count, el("button", {textContent: "Close", onclick: () => dialog.remove()})));
  document.body.appendChild(dialog);
  render();
  input.focus();
}

function filterButton() {
  return el("button", {className: "ytdl-filter", textContent: "Filter", title: "Hide videos of this channel by words",
    onclick: e => {
      e.stopPropagation();
      const row = e.currentTarget.closest(".ytdl-row");
      openFilters(row.dataset.channel, row.dataset.name);
    }});
}

// список каналов для панели настроек
function filterList() {
  const entries = Object.entries(readFilters()).sort((a, b) => a[1].name.localeCompare(b[1].name));
  return [el("div", {textContent: "Channel filters"}),
    ...(entries.length ? entries.map(([channel, entry]) => el("button", {
      textContent: `${entry.name} (${entry.items.length})`,
      onclick: () => openFilters(channel, entry.name)})) : [el("small", {textContent: "No filters yet"})])];
}
