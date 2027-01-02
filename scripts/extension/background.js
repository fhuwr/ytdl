chrome.runtime.onMessage.addListener(({path, data}, sender, reply) => {
  fetch("http://127.0.0.1:4417/" + path, {method: "POST", body: JSON.stringify(data)})
    .then(r => r.json()).then(d => reply(d.result)).catch(() => reply(null));
  return true;
});
