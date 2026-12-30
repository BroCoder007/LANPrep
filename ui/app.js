"use strict";
const $ = (id) => document.getElementById(id);
const all = (selector) => Array.from(document.querySelectorAll(selector));
const icons = {
  trend:"M3 3v18h18M6 15l5-5 4 3 6-8m-5 0h5v5",
  target:"M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20M12 6a6 6 0 1 0 0 12 6 6 0 1 0 0-12M12 11v2",
  box:"M12 2 3 7v10l9 5 9-5V7L12 2Zm0 10L3 7m9 5 9-5m-9 5v10M7.5 4.5l9 5",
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
  const match = yaml.value.match(/^format:\s*["']?(csv|jsonl|text|images|train|predict)\b/m);
  if (match) return match[1];
  const input = yaml.value.match(/^input:\s*(.*)$/m)?.[1] || "";
  if (/\.jsonl\b/i.test(input)) return "jsonl";
  if (/\.txt\b/i.test(input)) return "text";
  return "csv";
}
function taskType() {
  return ["train","predict"].includes(format()) ? format() : "prepare";
}
function readScalar(key) {
  // Keep the editor authoritative. These shortcuts only edit simple block scalars.
  const hits = [...yaml.value.matchAll(new RegExp("^" + key + ":[ \\t]*(.*)$","gm"))];
  if (hits.length !== 1) return null;
  const source = hits[0][1].trim();
  if (/^"[^"]*"$/.test(source)) {
    try { return JSON.parse(source); } catch { return null; }
  }
  if (/^'[^']*'$/.test(source)) return source.slice(1,-1);
  if (!source || /^[>&*!|[{]/.test(source) || source.includes("#")) return null;
  return source;
}
function setScalar(key, value) {
  const text = key + ": " + (typeof value === "number" || ["linear","logistic"].includes(value)
    ? value : JSON.stringify(value));
  const re = new RegExp("^" + key + ":.*$","m");
  yaml.value = re.test(yaml.value) ? yaml.value.replace(re, () => text) : yaml.value.trimEnd() + "\n" + text + "\n";
}
function syncTraining() {
  const algorithm = readScalar("model"), target = readScalar("target"), epochs = readScalar("epochs");
  const enabled = ["linear","logistic"].includes(algorithm) && !!target && /^\d+$/.test(epochs);
  $("train-note").textContent = !enabled ? "Edit the model, target or epochs directly in the YAML below." :
    algorithm === "linear" ? "Predict a numeric value. Set the feature columns in the YAML below." :
    "Predict one of two classes. Set the feature columns in the YAML below.";
  for (const [id,value] of Object.entries({algorithm,target,epochs})) {
    $(id).disabled = !enabled;
    if ($(id).value !== value) $(id).value = value || "";
  }
}
$("epochs").max = 1000;
for (const id of ["algorithm","target","epochs"]) {
  $(id).onchange = function() {
    if (this.disabled) return;
    if (!this.value.trim() || !this.checkValidity()) {
      syncTraining();
      alertUser(id === "epochs" ? "Choose an epoch limit from 1 to 1,000." : "Enter a target column.");
      return;
    }
    alertUser("");
    if (id === "algorithm") {
      setScalar("model", this.value);
      if (readScalar("input") === "training.csv") {
        if (this.value === "linear" && readScalar("target")==="label") setScalar("target","score");
        if (this.value === "logistic" && readScalar("target")==="score") setScalar("target","label");
      }
    } else setScalar(id, id === "epochs" ? Number(this.value) : this.value);
    dirty = true;
    drawCode();
  };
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
  const kind = format(), task = taskType();
  all("[data-task]").forEach(btn => btn.setAttribute("aria-pressed", btn.dataset.task === task));
  $("formats").hidden = task !== "prepare";
  $("train-options").hidden = $("checkpoint-picker").hidden = task !== "train";
  $("predict-options").hidden = task !== "predict";
  if (task === "train") syncTraining();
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
async function loadStarter(task) {
  info = await api("info");
  const text = {prepare:info.sample, train:info.training, predict:info.prediction}[task];
  if (!text) throw new Error("Sample unavailable. Check your LANPrep version.");
  loadCode(text, info.base);
}
for (const btn of all("[data-task]")) btn.onclick = () => action(btn, async () => {
  if (btn.dataset.task === taskType() || !await replaceOK()) return;
  await loadStarter(btn.dataset.task);
});
on("sample",async () => {
  if (!await replaceOK()) return;
  await loadStarter(taskType());
  toast(taskType() === "predict" ? "Prediction template loaded. Choose a saved model." : "Sample loaded. Start the job to run it.");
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
for (const key of ["input","output","model","checkpoint"]) on(key, async () => {
  let kind = key;
  if (format() === "images") kind = key === "input" ? "folder" : "directory";
  if (format() === "train" && key === "output") kind = "directory";
  if (key === "checkpoint") kind = "resume";
  const data = await api("pick",{kind,yaml:yaml.value,currentYamlBase:base,suffix:format()==="train" ? "trained" : "processed"});
  if (data.path) loadCode(data.yaml,base,true);
});
on("use-model", async () => {
  if (!await replaceOK()) return;
  await loadStarter("predict");
  if (state.input) setScalar("input",state.input);
  setScalar("model",state.output.replace(/[\\/]$/,"") + "/model.json");
  dirty = true;
  drawCode();
  show("host");
  toast("Model loaded. Choose your input CSV or use the training data.");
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
    const os = p.system === "Darwin" ? "macOS" : p.system;
    const title = worker(s) ? p.ip : p.name + (os ? " · " + os : "") + (running(s) && !p.active ? " · Inactive" : "");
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
function score(value) {
  return Number.isFinite(value) ? Number(value.toPrecision(4)).toLocaleString(undefined,{maximumSignificantDigits:4}) : "—";
}
function evaluation(report) {
  const scores = report.metrics;
  $("model-type").textContent = report.model === "linear" ? "Regression" : "Classification";
  const labels = {
    accuracy:"Accuracy",precision:"Precision",recall:"Recall",f1:"F1 score",log_loss:"Log loss",
    rmse:"Root mean square error",mae:"Mean absolute error",r2:"R²"
  };
  const rows = [];
  for (const [key,label] of Object.entries(labels)) {
    if (!(key in scores)) continue;
    const row = document.createElement("div");
    row.className="row";
    const value = scores[key];
    const metric = key === "accuracy" && Number.isFinite(value) ? value.toLocaleString(undefined,{style:"percent",maximumFractionDigits:2}) : score(value);
    row.append(make("span",label),make("strong",metric));
    rows.push(row);
  }
  $("scores").replaceChildren(...rows);
  $("split").textContent = report.split ? ["train","validation","test"].map(k => Number(report.split[k]).toLocaleString() + " " + k).join(" · ") : "";
}

const chart = $("loss-chart");
function svgNode(type, attrs, parent, text) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", type);
  for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
  if (text!=null) el.textContent = text;
  parent.append(el);
  return el;
}
let plotKey;
function plot(progress, best) {
  const series = (progress.history || []).filter(d => Number.isFinite(d.validation_loss) && Number.isFinite(d.train_loss));
  const last = series.at(-1);
  const w = chart.clientWidth;
  if (!w) return;
  const key = [w,series.length,best,last?.train_loss,last?.validation_loss,last?.epoch].join(":");
  if (key===plotKey) return;
  plotKey = key;
  chart.replaceChildren();
  if (!series.length) {
    chart.append(make("small","The first epoch will appear here once validation finishes."));
    return;
  }
  const h = w < 390 ? 150 : 188, left = 62, right = w-18, top = 12, bottom = h-27;
  const root = svgNode("svg",{viewBox:"0 0 "+w+" "+h,role:"img","aria-label":"Training and validation loss over "+series.length+" epochs"},chart);
  const max = Math.max(1e-10,...series.flatMap(d=>[d.train_loss,d.validation_loss]));
  const x = i => left + (right-left) * i / Math.max(1,series.length-1);
  const y = loss => bottom - loss/max * (bottom-top);
  for (let i=0;i<=4;i++) {
    const tick = max*i/4;
    svgNode("line",{x1:left,x2:right,y1:y(tick),y2:y(tick),stroke:"#e3ebe8"},root);
    const text = tick>9999 || (tick>0 && tick<.001) ? tick.toExponential(1) : Number(tick.toPrecision(3)).toString();
    svgNode("text",{x:left-10,y:y(tick)+4,"text-anchor":"end"},root,text);
  }
  const ticks = Math.min(series.length,w < 400 ? 4 : 6);
  for (let n=0;n<ticks;n++) {
    const i = Math.round((series.length-1)*n/Math.max(1,ticks-1));
    svgNode("text",{x:x(i),y:h-6,"text-anchor":"middle"},root,series[i].epoch);
  }
  const colors = ["#007867","#bd631e"];
  for (const [k,field] of ["train_loss","validation_loss"].entries()) {
    const points = series.map((d,i) => x(i).toFixed(1)+","+y(d[field]).toFixed(1)).join(" ");
    svgNode("polyline",{points,stroke:colors[k],"stroke-width":2.5,"stroke-linejoin":"round",fill:"none"},root);
    svgNode("circle",{cx:x(series.length-1),cy:y(last[field]),r:3.5,fill:colors[k]},root);
  }
  const marker = series.findIndex(d=>d.epoch===best);
  if (marker >= 0) svgNode("circle",{cx:x(marker),cy:y(series[marker].validation_loss),r:4,stroke:colors[1],"stroke-width":2,fill:"white"},root);
  for (let i=0;i<series.length;i++) {
    const l = i === 0 ? left : (x(i-1)+x(i))/2;
    const r = i === series.length-1 ? right+8 : (x(i)+x(i+1))/2;
    const area = svgNode("rect",{x:l,y:0,width:r-l,height:bottom+6,fill:"transparent"},root);
    const d = series[i];
    svgNode("title",{},area,"Epoch "+d.epoch+"\nTraining loss  "+score(d.train_loss)+"\nValidation loss  "+score(d.validation_loss));
  }
}
new ResizeObserver(() => {
  if (!$("learning").hidden) plot(state.progress || {},state.report?.best_epoch);
}).observe(chart);

function metrics(s) {
  const p = s.progress || {}, r = s.report || {};
  const train = s.format === "train" || !!r.metrics || p.stage === "Training";
  const predicting = s.format === "predict" || p.stage === "Predicting";
  const trained = train && s.status === "complete" && s.role === "host";
  const epoch = p.epoch || 0, limit = p.epochs;
  $("learning").hidden = !train || !limit;
  $("evaluation").hidden = !trained || !r.metrics;
  $("use-model").hidden = !trained;
  $("record-label").textContent = train ? "Rows processed" : "Input records";
  if (trained) $("written").textContent = "Model and evaluation saved";
  if (predicting) $("written").textContent = s.written.toLocaleString()+" predictions written";
  if (train && !worker(s)) {
    $("job-title").textContent = "Model training";
    if (p.stage && s.status==="running" && !s.waiting) $("message").textContent = p.stage + (limit && epoch ? " · Epoch " + epoch + " of " + limit : "");
    if (limit) {
      $("progress").max=limit;
      $("progress").value=trained ? limit : epoch;
      $("progress").setAttribute("aria-label","Epoch progress");
    }
  } else {
    $("progress").setAttribute("aria-label","Batches completed");
    if (predicting && !worker(s)) $("job-title").textContent = "Prediction job";
  }
  if (!$("learning").hidden) {
    $("epoch").textContent = "Epoch " + epoch + " of " + limit;
    $("train-loss").textContent = score(p.train_loss);
    $("val-loss").textContent = score(p.validation_loss);
    const footer = [];
    if (r.best_epoch) footer.push("Best epoch " + r.best_epoch);
    if (p.trials>1) footer.push(p.trials+" learning rates");
    if (r.learning_rate ?? p.learning_rate) footer.push("Learning rate " + (r.learning_rate ?? p.learning_rate));
    $("best-epoch").textContent = footer.join(" · ");
    plot(p,r.best_epoch);
  }
  if (!$("evaluation").hidden) evaluation(r);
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
  metrics(s);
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
