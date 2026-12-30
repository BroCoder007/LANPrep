"use strict";
const $ = (id) => document.getElementById(id);
const all = (selector) => Array.from(document.querySelectorAll(selector));
const icons = {
  refresh:"M4 10a8 8 0 0 1 14-3l2 2M20 4v5h-5M20 14a8 8 0 0 1-14 3l-2-2M4 20v-5h5",
  host:"M3 3h18v7H3zM3 14h18v7H3zM6.5 6.5h1m-1 11h1",
  plug:"m14 8 5-5m-2 9 5-5M5 15l8-8 5 5-8 8H5v-5Zm0 4-3 3",
  monitor:"M3 3h18v13H3ZM12 16v5m-5 0h10",
  book:"M12 6c-3-2-6-2-10-2v14c4 0 7 0 10 2 3-2 6-2 10-2V4c-4 0-7 0-10 2v14",
  power:"M12 2v10M6 5a9 9 0 1 0 12 0",
  warning:"m12 2 10 19H2ZM12 8v5m0 4v.2",
  close:"M5 5l14 14M5 19 19 5",
  flask:"M9 3h6m-5 0v7L3 20q0 1 1 1h16q1 0 1-1l-7-10V3M7 14h10",
  layers:"m12 2 10 5-10 5L2 7Zm-10 10 10 5 10-5M2 17l10 5 10-5",
  upload:"M12 16V3m-5 5 5-5 5 5M4 15v6h16v-6",
  save:"M4 3h12l5 5v13H4ZM8 3v6h8V3M8 21v-7h9v7",
  table:"M3 4h18v16H3ZM3 10h18M3 15h18M9 10v10",
  code:"m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16",
  text:"M4 9V5h16v4M12 5v15m-4 0h8",
  image:"M3 3h18v18H3Zm0 15 6-6 4 4 3-3 5 5M15 8a1.5 1.5 0 1 0 3 0 1.5 1.5 0 1 0-3 0",
  folder:"M2 5h7l3 3h10v12H2ZM2 11h20",
  check:"m4 12 5 5L20 6",
  network:"M9 3h6v5H9Zm3 5v4M5 16v-4h14v4M2 16h6v5H2Zm14 0h6v5h-6Z",
  play:"M6 4v16l14-8Z",
  activity:"M2 12h5l3-9 4 18 3-9h5",
  list:"M4 5h.1M4 12h.1M4 19h.1M9 5h12M9 12h12M9 19h12",
  copy:"M9 9h12v12H9zM15 6V3H3v12h3",
  eye:"M2 12Q12-3 22 12 12 27 2 12Zm7 0a3 3 0 1 1 6 0 3 3 0 1 1-6 0"
};
for (const placeholder of all("[data-icon]")) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", icons[placeholder.dataset.icon]);
  for (const [k, v] of Object.entries({viewBox:"0 0 24 24", fill:"none", stroke:"currentColor",
    "stroke-width":"1.8","stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":"true"})) {
    svg.setAttribute(k, v);
  }
  svg.append(path);
  placeholder.replaceWith(svg);
}

let active = "host", state = {status:"idle"}, info, base, mode, dirty = false;
let timer, busy = false, closed = false, initial = true;
const running = s => ["starting","running","merging"].includes(s.status);
const worker = s => s.role === "worker";
const yaml = $("yaml");
const editor = () => ({yaml:yaml.value, base});
const ips = () => all("#ifaces input:checked").map(box => box.value);
const template = {
  csv: "input: sample.csv\noutput: cleaned.csv\nsteps:\n  - trim: [name, city]\n  - lowercase: [city]\n  - drop_blank: [name]\n",
  jsonl: "input: sample.jsonl\noutput: cleaned.jsonl\nsteps:\n  - trim: [title]\n  - strip_html: [body]\n  - lowercase: [body]\n  - tokenize: [body]\n",
  text: "input: sample.txt\noutput: cleaned.txt\nsteps:\n  - strip_html: true\n  - normalize_whitespace: true\n  - lowercase: true\n  - drop_blank: true\n  - tokenize: true\n  - dedup: true\n",
  images: "input: photos\noutput: resized\nbatch_rows: 2\nsteps:\n  - auto_orient: true\n  - resize: {width: 224, height: 224}\n  - grayscale: true\n"
};

function make(tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  return element;
}
function alertUser(text) {
  $("notice-text").textContent = text;
  $("notice").hidden = !text;
  if (text) $("notice").scrollIntoView({block:"nearest"});
}
function toast(text) {
  clearTimeout(timer);
  $("toast").textContent = text;
  $("toast").hidden = false;
  timer = setTimeout(() => $("toast").hidden = true, 3400);
}
function confirmAction(prompt, explain, ok) {
  const box = $("confirm");
  $("prompt").textContent = prompt;
  $("explain").textContent = explain;
  $("proceed").textContent = ok;
  box.returnValue = "";
  box.showModal();
  return new Promise(resolve => box.onclose = () => resolve(box.returnValue === "ok"));
}
function replaceOK() {
  return !dirty || confirmAction("Replace your pipeline?", "Unsaved YAML edits will be lost.", "Replace");
}
async function api(action, data = {}) {
  const response = await fetch("/api/" + action, {
    method:"POST", credentials:"omit",
    headers:{"Content-Type":"application/json","X-LANPrep":location.hash.slice(1)},
    body:JSON.stringify(data)
  });
  const body = await response.json();
  if (!response.ok || body.error) throw new Error(body.error || "Request failed");
  return body;
}

async function action(button, fn) {
  if (busy) return;
  busy = true;
  button.disabled = true;
  try {
    alertUser("");
    await fn();
  } catch (err) {
    alertUser(err.message);
  } finally {
    busy = false;
    button.disabled = false;
  }
}
function on(id, fn) {
  $(id).addEventListener("click", () => action($(id), fn));
}
$("dismiss").onclick = () => alertUser("");
function show(page) {
  active = page;
  alertUser("");
  for (const id of ["host","worker","monitor"]) {
    $(id).hidden = page !== id;
    const tab = $(id + "-tab");
    if (id === page) tab.setAttribute("aria-current","page");
    else tab.removeAttribute("aria-current");
  }
  if (page === "host") align();
  window.scrollTo({top:0});
  if (page !== "monitor") hideKey();
}
for (const id of ["host","worker","monitor"]) $(id+"-tab").onclick = () => show(id);

function format() {
  const match = yaml.value.match(/^format:\s*["']?(csv|jsonl|text|images)\b/m);
  if (match) return match[1];
  const input = yaml.value.match(/^input:\s*(.*)$/m)?.[1] || "";
  if (/\.jsonl\b/i.test(input)) return "jsonl";
  if (/\.txt\b/i.test(input)) return "text";
  return "csv";
}
function align() {
  const code = $("highlight");
  code.style.right = (yaml.offsetWidth - yaml.clientWidth) + "px";
  code.style.bottom = (yaml.offsetHeight - yaml.clientHeight) + "px";
  $("lines").style.bottom = code.style.bottom;
  code.scrollTop = $("lines").scrollTop = yaml.scrollTop;
  code.scrollLeft = yaml.scrollLeft;
}
function drawCode() {
  const kind = format();
  all("[data-type]").forEach(btn => btn.setAttribute("aria-pressed", btn.dataset.type === kind));
  $("network-note").hidden = !/^network:/m.test(yaml.value);
  $("image-note").hidden = kind !== "images";
  $("valid-text").textContent = "Check paths and steps before running.";
  delete $("valid-text").dataset.valid;
  const lines = yaml.value.split("\n");
  $("lines").textContent = lines.map((_,i) => i + 1).join("\n");
  const code = document.createDocumentFragment();
  for (const line of lines) {
    const match = line.match(/^(\s*(?:-\s*)?[\w-]+:)(.*)$/);
    if (match) {
      code.append(make("b",match[1]), make(/^\s*(true|false|\d+)\s*$/.test(match[2]) ? "em" : "span",match[2]));
    } else {
      code.append(make(line.trimStart().startsWith("#") ? "i" : "span", line));
    }
    code.append("\n");
  }
  $("highlight").replaceChildren(code);
  align();
}
function loadCode(text, path, modified = false) {
  yaml.value = text;
  base = path;
  $("base").textContent = "Working folder  ·  " + path;
  $("base").title = path;
  dirty = modified;
  yaml.scrollTop = yaml.scrollLeft = 0;
  drawCode();
}
yaml.addEventListener("scroll",align);
new ResizeObserver(align).observe(yaml);
yaml.oninput = () => {dirty = true; drawCode();};
yaml.onkeydown = event => {
  if (event.key === "Tab" && !event.shiftKey && !event.ctrlKey && !event.altKey && !event.metaKey) {
    event.preventDefault();
    yaml.setRangeText("  ", yaml.selectionStart, yaml.selectionEnd, "end");
    yaml.oninput();
  }
  if ((event.ctrlKey || event.metaKey) && event.key === "s") {
    event.preventDefault();
    $("save").click();
  }
};
for (const btn of all("[data-type]")) btn.onclick = () => action(btn, async () => {
  if (btn.getAttribute("aria-pressed") === "true" || !await replaceOK()) return;
  const kind = btn.dataset.type;
  loadCode("format: " + kind + "\n" + template[kind], info.base);
});
on("sample",async () => {
  if (!await replaceOK()) return;
  info = await api("info");
  loadCode(info.sample,info.base);
  toast("Sample loaded. Start the job to process it.");
});
on("import",async () => {
  if (!await replaceOK()) return;
  const data = await api("pick",{kind:"yaml"});
  if (data.path) loadCode(data.yaml,data.base);
});
on("save",async () => {
  const data = await api("save",editor());
  if (!data.path) return;
  dirty = false;
  toast("YAML saved.");
});
for (const key of ["input","output"]) on(key, async () => {
  const kind = format() === "images" ? (key === "input" ? "folder" : "directory") : key;
  const data = await api("pick",{kind,yaml:yaml.value,currentYamlBase:base});
  if (data.path) loadCode(data.yaml,base,true);
});
on("validate",async () => {
  try {
    const data = await api("validate",editor());
    $("valid-text").dataset.valid = "yes";
    $("valid-text").textContent = "Validated · " + data.format.toUpperCase();
  } catch (err) {
    $("valid-text").dataset.valid = "no";
    $("valid-text").textContent = "Check the YAML and file paths.";
    throw err;
  }
});

function setMode(choice) {
  mode = choice;
  all("[data-mode]").forEach(btn => btn.setAttribute("aria-pressed", btn.dataset.mode === mode));
  $("route-tip").textContent = {
    auto:"Test available paths and choose the fastest route for each worker.",
    direct:"Connect workers directly to this host without forwarding.",
    ring:"Prefer a path through a forwarding worker when available."
  }[mode];
}
setMode("auto");
for (const btn of all("[data-mode]")) btn.onclick = () => setMode(btn.dataset.mode);
function updateScope() {
  const network = ips().filter(ip => ip !== "127.0.0.1");
  $("scope").textContent = network.length ? "LAN enabled" : ips().length ? "Local only" : "Select a link";
}
on("refresh", async () => {
  const data = await api("info");
  setInterfaces(data.interfaces, ips());
  toast("Network interfaces refreshed.");
});
function setInterfaces(interfaces, checked = ["127.0.0.1"]) {
  $("ifaces").replaceChildren(...interfaces.map(({ip,name,speed}) => {
    const row = document.createElement("label"), box = document.createElement("input");
    row.className = "iface";
    row.title = speed > 0 ? "Reported link speed · " + speed + " Mbps" : name;
    box.type = "checkbox";
    box.value = ip;
    box.checked = checked.includes(ip);
    box.onchange = updateScope;
    row.append(box, make("span",name),make("small",ip));
    return row;
  }));
  updateScope();
}

async function enter(actionName, payload) {
  await api(actionName,payload);
  hideKey();
  $("key").value = "";
  show("monitor");
  await poll(true);
}
on("start", async () => {
  if (running(state)) return show("monitor");
  if (!ips().length && !/^network:/m.test(yaml.value)) throw new Error("Select at least one network interface.");
  if (!$("local").checked && ips().every(ip => ip === "127.0.0.1") && !/^network:/m.test(yaml.value)) {
    if (!await confirmAction("Wait for local workers?", "Only workers on this computer can join via 127.0.0.1. Select a LAN interface for other devices.", "Start anyway")) return;
  }
  await enter("start",{...editor(),mode,local:$("local").checked,ips:ips()});
});
$("join-form").onsubmit = event => {
  event.preventDefault();
  action($("join"), async () => {
    if (running(state)) return show("monitor");
    if (!/^[a-f0-9]{64}$/i.test($("key").value.trim())) throw new Error("Paste all 64 characters of the pairing key from the host.");
    await enter("join",{key:$("key").value.trim(),name:$("name").value.trim(),host:$("address").value.trim(),relay:$("relay").checked});
  });
};
on("stop",async () => {
  const label = worker(state) ? "Disconnect" : "Stop job";
  if (await confirmAction(label + "?",worker(state) ? "Unfinished batches may be reassigned." : "All workers will stop receiving tasks. Unmerged batches will be discarded.",label)) {
    await api("stop");
    await poll(true);
  }
});
on("back",() => show(worker(state) ? "worker" : "host"));
on("resume", () => api("resume"));
on("reveal",() => api("open"));
on("quit", async () => {
  if (!await confirmAction("Quit LANPrep?", "Any running job will stop. Unsaved edits will be lost.", "Quit")) return;
  await api("quit");
  closed = true;
  window.close();
  document.body.replaceChildren(make("main","LANPrep has closed. You can close this window."));
});
function hideKey() {
  $("pair-key").type = "password";
  $("show").setAttribute("aria-pressed","false");
}
$("show").onclick = () => {
  const show = $("pair-key").type === "password";
  $("pair-key").type = show ? "text" : "password";
  $("show").setAttribute("aria-pressed", String(show));
};
on("copy",async () => {
  try {
    await navigator.clipboard.writeText(state.key);
    toast("Key copied. Share it privately.");
  } catch {
    $("pair-key").type = "text";
    $("pair-key").select();
    toast("Press Ctrl+C to copy the selected key.");
  }
});


function clock(seconds) {
  const t = Math.floor(seconds);
  return Math.floor(t/60) + ":" + String(t%60).padStart(2,"0");
}
function paintDevices(s) {
  const list = worker(s) ? s.routes : s.peers;
  $("table-title").textContent = worker(s) ? "Network paths" : "Workers";
  $("count").textContent = worker(s) ? list.length + " available" :
    running(s) ? list.filter(p => p.active).length + " active" : list.length + " joined";
  const body = $("devices");
  if (!list.length) {
    body.replaceChildren(make("small",worker(s) ? "Looking for a host…" : running(s) ? "Waiting for workers…" : "No workers joined."));
    return;
  }
  body.replaceChildren(...list.map((p,i) => {
    const row = document.createElement("div");
    row.className = "row";
    const left = document.createElement("div"), right = document.createElement("div");
    const title = worker(s) ? p.ip : p.name + (running(s) && !p.active ? " · Inactive" : "");
    left.append(make("span",title),make("small",(worker(s) ? "" : p.ip + " · ") + p.via + (p.mbps ? " · " + p.mbps + " Mbps probe" : "")));
    if (worker(s)) {
      if (!i) right.append(make("small","Selected path"));
    } else {
      right.append(make("span",p.batches.toLocaleString() + " batches"),make("small",p.records.toLocaleString() + " records · " + p.cores + " cores"));
    }
    row.append(left,right);
    return row;
  }));
}
function paint(s) {
  const open = running(s), host = !worker(s);
  $("monitor-tab").hidden = s.status === "idle";
  $("worker-tab").disabled = $("host-tab").disabled = open;
  if (open || (initial && s.status !== "idle")) {
    if (active !== "monitor") show("monitor");
  }
  initial = false;
  if (s.status === "idle") return;
  $("message").textContent = s.message || (host ? "Preparing coordinator…" : "Looking for a host…");
  $("job-title").textContent = host ? "Job activity" : "Worker activity";
  $("stop").textContent = s.status === "merging" ? "Finishing…" : host ? "Stop job" : "Disconnect";
  $("stop").hidden = !open;
  $("stop").disabled = s.status === "merging";
  $("back").hidden = open;
  $("status").textContent = s.status;
  $("status").dataset.state = s.status;
  $("batches").textContent = s.completed.toLocaleString() + (s.total ? " / " + s.total.toLocaleString() : "");
  $("records").textContent = s.records.toLocaleString();
  $("elapsed").textContent = clock(s.elapsed);
  $("progress").max = s.total || 1;
  if (s.total || !open) $("progress").value = s.total ? s.completed : Number(s.status === "complete");
  else $("progress").removeAttribute("value");
  $("partial").textContent = s.assigned.toLocaleString() + " assigned · " + s.completed.toLocaleString() + " accepted";
  $("result").hidden = !host || s.status !== "complete";
  $("written").textContent = s.written.toLocaleString() + " records written";
  $("destination").textContent = s.output;
  $("pair").hidden = !open || !host || s.status === "merging";
  $("resume").hidden = !s.waiting;
  const lan = s.addresses.filter(ip => ip !== "127.0.0.1");
  $("addresses").textContent = (lan.length ? lan : s.addresses).join(" · ");
  $("pair-help").textContent = lan.length ?
    "Choose Join a job on a trusted device and share this key privately." :
    "Local only. To pair other devices, restart the job with a LAN interface selected.";
  const secret = $("pair").hidden ? "" : s.key;
  if ($("pair-key").value !== secret) $("pair-key").value = secret;
  if ($("events").firstChild?.textContent !== s.events[0]) {
    $("events").replaceChildren(...s.events.map(event => make("p",event)));
  }
  paintDevices(s);
}
let request = 0;
async function poll(force = false) {
  const ticket = ++request;
  if (closed) return;
  try {
    if (!info) {
      info = await api("info");
      $("device").textContent = $("name").value = info.name;
      $("version").textContent = "LANPrep " + info.version;
      setInterfaces(info.interfaces);
      loadCode(info.sample, info.base);
    }
    const snapshot = await api("state");
    if (ticket !== request || closed) return;
    state = snapshot;
    paint(state);
    $("connection").textContent = "Local service connected";
    $("connection").classList.remove("offline");
  } catch (err) {
    $("connection").textContent = "Service disconnected";
    $("connection").classList.add("offline");
    if (force || initial) alertUser(err.message);
    console.error(err);
  }
}
async function refresh() {
  await poll();
  if (!closed) setTimeout(refresh,1000);
}
refresh();
