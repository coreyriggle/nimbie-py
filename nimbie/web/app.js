"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const SVGNS = "http://www.w3.org/2000/svg";

let lastLogId = 0;
let status = { connected: false };
let shownPromptId = null;
let lastResultSeen = null;
let defaultTray = "eject";

// ---------- API ----------
async function api(path, body) {
  const opts = { headers: { "X-Nimbie-Token": window.NIMBIE_TOKEN } };
  if (body !== undefined) {
    opts.method = "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

async function post(path, body = {}) {
  try {
    await api(path, body);
    await refresh();
  } catch (e) {
    toast(e.message);
  }
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove("show"), 3500);
}

// ---------- setup ----------
async function init() {
  const info = await api("/api/info");
  const traySel = $("#tray");
  defaultTray = info.default_tray;
  // List this computer's tray control first, then the rest
  const backends = [...info.tray_backends].sort((a, b) => (b.id === defaultTray) - (a.id === defaultTray));
  for (const b of backends) traySel.add(new Option(b.label, b.id, false, b.id === defaultTray));
  traySel.add(new Option("Simulated drive", "sim"));
  if (!info.has_pyusb) {
    const opt = $("#mode option[value=usb]");
    opt.disabled = true;
    opt.textContent = "USB device (install pyusb)";
  }
  syncTraySelect();

  const tbody = $("#codes tbody");
  for (const c of info.codes) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${c.code}</td><td><span class="${c.error ? "err" : "ok"}">${c.name}</span></td>
      <td>${esc(c.message)}${c.note ? `<br><span class="note">${esc(c.note)}</span>` : ""}</td>`;
    tbody.append(tr);
  }

  $("#mode").addEventListener("change", syncTraySelect);
  $("#connect-form").addEventListener("submit", e => {
    e.preventDefault();
    post("/api/connect", { mode: $("#mode").value, tray: $("#tray").value });
  });
  $("#disconnect-btn").addEventListener("click", () => post("/api/disconnect"));

  $$("[data-action]").forEach(b => b.addEventListener("click", () => post("/api/action", { name: b.dataset.action })));
  $$("[data-tray]").forEach(b => b.addEventListener("click", () => post("/api/tray", { which: b.dataset.tray })));
  $$("[data-sim]").forEach(b => b.addEventListener("click", () =>
    post("/api/sim", { op: b.dataset.sim, count: Number(b.dataset.count || 0) })));
  $("#refresh-btn").addEventListener("click", () => post("/api/poll"));

  for (const [id, key, fmt] of [["latency", "latency", v => `${v}s`], ["good", "good_ratio", v => `${Math.round(v * 100)}%`]]) {
    const input = $("#" + id);
    input.addEventListener("input", () => { $(`#${id === "latency" ? "lat" : "good"}-out`).textContent = fmt(input.value); });
    input.addEventListener("change", () => post("/api/sim", { op: "settings", [key]: Number(input.value) }));
  }

  $$(".tabs button").forEach(b => b.addEventListener("click", () => {
    $$(".tabs button").forEach(x => x.setAttribute("aria-selected", x === b));
    $$(".tab").forEach(t => { t.hidden = t.id !== "tab-" + b.dataset.tab; });
  }));

  $("#batch-form").addEventListener("submit", e => {
    e.preventDefault();
    post("/api/batch", {
      strategy: $("input[name=strategy]:checked").value,
      forever: $("#forever").checked,
      read_time: Number($("#read-time").value),
      probability: Number($("#probability").value),
      command: $("#command").value,
    });
  });
  $("#batch-stop").addEventListener("click", () => post("/api/stop"));

  // copy discs: remember the settings between visits
  const saved = JSON.parse(localStorage.getItem("nimbie-copy") || "{}");
  $("#copy-dest").value = saved.dest || info.default_dest;
  if (saved.pattern) $("#copy-pattern").value = saved.pattern;
  $("#copy-ask").checked = !!saved.ask_name;
  $("#copy-disc-path").value = saved.disc_path || "";
  if (saved.mount_timeout) $("#copy-timeout").value = saved.mount_timeout;
  $("#copy-forever").checked = !!saved.forever;
  if (saved.disc_path) $("#copy-advanced").open = true;
  if (!info.auto_detect) {
    $("#copy-advanced").open = true;
    $("#copy-detect-note").textContent = `Automatic detection isn't available on ${info.platform}: ` +
      "enter where the disc appears, e.g. D:\\";
  }
  const showExample = () => { $("#copy-example").textContent = examplePattern($("#copy-pattern").value); };
  $("#copy-pattern").addEventListener("input", showExample);
  showExample();
  $("#copy-form").addEventListener("submit", e => {
    e.preventDefault();
    const opts = {
      dest: $("#copy-dest").value.trim(),
      pattern: $("#copy-pattern").value.trim(),
      ask_name: $("#copy-ask").checked,
      disc_path: $("#copy-disc-path").value.trim(),
      mount_timeout: Number($("#copy-timeout").value) || 90,
      forever: $("#copy-forever").checked,
    };
    localStorage.setItem("nimbie-copy", JSON.stringify(opts));
    post("/api/copy", opts);
  });
  $("#copy-stop").addEventListener("click", () => post("/api/stop"));
  $("#prompt").addEventListener("cancel", e => e.preventDefault());
  $("#command").addEventListener("focus", () => { $("input[value=command]").checked = true; });
  $("#probability").addEventListener("focus", () => { $("input[value=random]").checked = true; });

  $("#raw-form").addEventListener("submit", e => {
    e.preventDefault();
    const tokens = $("#raw-bytes").value.trim().split(/[\s,]+/).filter(Boolean);
    const bytes = tokens.map(t => parseInt(t.replace(/^0x/i, ""), 16));
    if (!bytes.length || bytes.some(b => isNaN(b) || b < 0 || b > 255)) return toast("Enter 1–6 hex bytes, e.g. 52 01");
    $("#raw-result").textContent = "";
    post("/api/raw", { bytes });
  });
  $$("[data-raw]").forEach(b => b.addEventListener("click", () => { $("#raw-bytes").value = b.dataset.raw; }));

  $("#show-usb").addEventListener("change", e => $("#log").classList.toggle("hide-usb", !e.target.checked));
  $("#show-poll").addEventListener("change", e => $("#log").classList.toggle("show-poll", e.target.checked));
  $("#clear-log").addEventListener("click", () => { $("#log").innerHTML = ""; });

  await refresh();
  // An NB21 is plugged in: select it and connect straight away
  if (info.usb_detected && !status.connected) {
    $("#mode").value = "usb";
    syncTraySelect();
    toast("NB21 detected: connecting");
    await post("/api/connect", { mode: "usb", tray: $("#tray").value });
  } else if (info.usb_detected) {
    $("#mode").value = status.mode || "usb";
  }
  setInterval(refresh, 300);
  setInterval(() => {
    if (status.connected && !status.job && $("#autopoll").checked) api("/api/poll", {}).catch(() => {});
  }, 1500);
}

function syncTraySelect() {
  const sim = $("#mode").value === "sim";
  const sel = $("#tray");
  if (sim) sel.value = "sim";
  else if (sel.value === "sim") sel.value = defaultTray;
  sel.disabled = sim;
}

// ---------- refresh / render ----------
let refreshing = null;
function refresh() {
  if (!refreshing) refreshing = doRefresh().finally(() => { refreshing = null; });
  return refreshing;
}

async function doRefresh() {
  try {
    status = await api(`/api/status?since=${lastLogId}`);
  } catch (e) {
    $("#conn-pill").textContent = "Server offline";
    $("#conn-pill").className = "pill";
    return;
  }
  render();
}

function render() {
  const s = status;
  const busy = !!s.job;
  $("#conn-pill").textContent = s.connected ? (s.mode === "sim" ? "Simulator connected" : "USB connected") : "Not connected";
  $("#conn-pill").className = "pill" + (s.connected ? " on" : "");
  $("#connect-btn").hidden = s.connected;
  $("#disconnect-btn").hidden = !s.connected;
  if (s.connected) {
    // Show what we're actually connected with
    $("#mode").value = s.mode === "sim" ? "sim" : "usb";
    if (s.tray_backend && $(`#tray option[value="${s.tray_backend}"]`)) $("#tray").value = s.tray_backend;
  }
  $("#mode").disabled = s.connected;
  $("#tray").disabled = s.connected || $("#mode").value === "sim";
  $("#job-pill").textContent = busy ? `Running ${s.job}` : "Idle";
  $("#job-pill").className = "pill " + (busy ? "busy" : "idle");

  $$("[data-action], [data-tray], #batch-start, #copy-start, #raw-form button, #refresh-btn").forEach(b => { b.disabled = !s.connected || busy; });
  $("#batch-stop").disabled = !busy;
  $("#copy-stop").disabled = !busy;
  $$("[data-sim]").forEach(b => { b.disabled = b.dataset.sim === "reset" && busy; });
  $("input[value=simulated]").disabled = s.connected && s.mode !== "sim";

  // sensors
  $$(".leds li").forEach(li => {
    const v = s.state ? s.state[li.dataset.key] : null;
    li.classList.toggle("on", v === true);
    li.classList.toggle("unknown", v == null);
  });
  $("#raw-state").textContent = s.raw_state ? JSON.stringify(s.raw_state) : "—";

  // simulator panel
  $("#sim-card").hidden = !s.sim;
  if (s.sim) {
    syncSlider("latency", s.sim.latency, v => `${v}s`, "lat-out");
    syncSlider("good", s.sim.good_ratio, v => `${Math.round(v * 100)}%`, "good-out");
  }

  renderMachine(s);

  // batch stats
  const b = s.batch || {};
  $("#st-processed").textContent = b.processed ?? 0;
  $("#st-accepted").textContent = b.accepted ?? 0;
  $("#st-rejected").textContent = b.rejected ?? 0;
  $("#st-current").textContent = b.running ? (b.current || "loading…") : "—";

  renderCopy(b);

  // results
  const r = s.last_result;
  if (r && !busy && JSON.stringify(r) !== lastResultSeen) {
    lastResultSeen = JSON.stringify(r);
    const target = r.job.startsWith("send_command") ? $("#raw-result") : $("#last-result");
    target.textContent = `${r.job} → ${typeof r.value === "string" ? r.value : JSON.stringify(r.value)}`;
    target.className = "result " + (r.ok ? "ok" : "err");
  }

  appendLog(s.log || []);
  handlePrompt(s.prompt);
}

function examplePattern(pattern) {
  const d = new Date(), p2 = n => String(n).padStart(2, "0");
  const vals = { label: "MY_DISC", n: "1", date: `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}`,
    time: `${p2(d.getHours())}${p2(d.getMinutes())}${p2(d.getSeconds())}` };
  return (pattern || "{label}").replace(/\{(\w+)\}/g, (m, k) => vals[k] ?? m);
}

function fmtSize(n) {
  for (const u of ["B", "KB", "MB", "GB"]) {
    if (n < 1024 || u === "GB") return u === "B" ? `${n} B` : `${n.toFixed(1)} ${u}`;
    n /= 1024;
  }
}

let historyKey = null;
function renderCopy(b) {
  const isCopy = b.kind === "copy";
  $("#cp-processed").textContent = isCopy ? b.processed : 0;
  $("#cp-accepted").textContent = isCopy ? b.accepted : 0;
  $("#cp-rejected").textContent = isCopy ? b.rejected : 0;
  $("#cp-current").textContent = isCopy && b.running ? (b.current || "loading…") : "—";

  const c = isCopy && b.running ? b.copy : null;
  $("#copy-now").hidden = !c;
  if (c) {
    $("#copy-label").textContent = c.label || b.current || "Loading disc…";
    $("#copy-phase").textContent = c.phase || "";
    const pct = c.total ? Math.round(100 * c.done / c.total) : 0;
    $("#copy-bar").style.width = (c.phase === "copying" ? pct : 0) + "%";
    $("#copy-detail").textContent = c.phase === "copying"
      ? `${pct}% · ${fmtSize(c.done)} of ${fmtSize(c.total)}${c.file ? " · " + c.file : ""}`
      : (c.folder || "");
    $("#copy-detail").title = c.folder || "";
  }

  const hist = isCopy ? b.history || [] : [];
  const key = JSON.stringify(hist);
  if (key === historyKey) return;
  historyKey = key;
  $("#copy-history").hidden = !hist.length;
  $("#copy-history tbody").replaceChildren(...hist.map(h => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${h.n}</td><td>${esc(h.label)}</td>` +
      `<td>${h.ok ? `<span class="ok">copied</span><br><span class="note">${h.files} files · ${fmtSize(h.bytes)}</span>`
        : `<span class="err">failed</span><br><span class="err-msg">${esc(h.error || "")}</span>`}</td>` +
      `<td>${esc(h.folder || "—")}</td>`;
    return tr;
  }));
}

function syncSlider(id, value, fmt, outId) {
  const input = $("#" + id);
  if (document.activeElement === input) return;
  input.value = value;
  $("#" + outId).textContent = fmt(value);
}

function renderMachine(s) {
  const sim = s.sim, st = s.state;
  const known = !!(sim || st);
  const trayOut = sim ? sim.tray_out : !!(st && st.tray_out);
  const trayDisk = sim ? sim.tray_disk : (st && st.disk_in_open_tray ? { id: null, good: true } : null);
  const lifted = sim ? sim.lifted_disk : (st && st.disk_lifted ? { id: null, good: true } : null);
  const b = s.batch || {};

  // What the copy run knows about the disc in the drive. The NB21 can't
  // sense a disc inside a closed drive, but the run knows it put one there.
  const c = b.kind === "copy" && b.running ? b.copy : null;
  let discText = "", phaseText = "", inDrive = false;
  if (c && c.phase) {
    discText = c.label || b.current || "";
    if (c.phase === "copying") phaseText = `copying ${c.total ? Math.round(100 * c.done / c.total) : 0}%`;
    else if (c.phase === "unloading") phaseText = c.result ? `unloading → ${c.result} bin` : "unloading";
    else phaseText = c.phase;
    inDrive = !trayOut && c.phase !== "unloading";
  } else if (sim && sim.tray_disk && !sim.tray_out) {
    discText = `Disc #${sim.tray_disk.id}`;
    phaseText = "in the drive";
  }
  $("#drive-disc").textContent = discText.length > 26 ? discText.slice(0, 25) + "…" : discText;
  $("#drive-phase").textContent = phaseText;

  $("#tray-g").style.transform = trayOut ? "translateX(-150px)" : "none";
  setDisk($("#tray-disk"), trayDisk || (inDrive ? { id: null, good: true } : null));
  setDisk($("#picker-disk"), lifted);

  // input stack
  let n = 0, label = "Input";
  if (sim) { n = sim.queue; label = `Input · ${sim.queue} disc${sim.queue === 1 ? "" : "s"}`; }
  else if (st) { n = st.disk_available ? 4 : 0; label = st.disk_available ? "Input · discs waiting" : "Input · empty"; }
  $("#hopper-label").textContent = label;
  drawStack($("#hopper-disks"), Math.min(n, 18), 48, 104, 117, 5);

  // bins: the simulator knows its bins; on real hardware count this run's results
  const runCounts = !sim && b.accepted != null;
  for (const [which, x] of [["accept", 34], ["reject", 222]]) {
    const count = sim ? sim[which + "ed"] : runCounts ? b[which + "ed"] : null;
    drawStack($(`#${which}-disks`), Math.min(count || 0, 9), x + 12, 76, 306, 5);
    const el = $(`#${which}-count`);
    el.setAttribute("x", x + 120);
    el.setAttribute("text-anchor", "end");
    el.setAttribute("class", count == null ? "unknown" : "count");
    el.textContent = count == null ? "—" : count;
    const name = which === "accept" ? "Accept bin" : "Reject bin";
    $(`#${which}-label`).textContent = runCounts ? `${name} · ${b.running ? "this run" : "last run"}` : name;
  }

  let note = "";
  if (!s.connected) note = "Connect to the simulator or a USB NB21 to begin.";
  else if (!sim) note = "Real hardware: the NB21 reports only whether discs are waiting, not how many. " +
    "Bin counts are this run's results, and the disc in the drive is shown from what the copy run is doing.";
  else if (sim.tray_disk && !sim.tray_out) note = `Disc #${sim.tray_disk.id} is in the drive.`;
  else if (sim.lifted_disk) note = `The dropper is holding disc #${sim.lifted_disk.id}. Close the tray, then drop it into a bin.`;
  else if (sim.tray_disk) note = `Disc #${sim.tray_disk.id} is on the open tray.`;
  const d = sim && (sim.tray_disk || sim.lifted_disk);
  if (d && !d.good) note += " It is unreadable (shown in red).";
  $("#machine-note").textContent = known || !s.connected ? note : "Reading state…";
}

function setDisk(el, disk) {
  el.setAttribute("opacity", disk ? 1 : 0);
  el.classList.toggle("bad", !!(disk && disk.id != null && !disk.good));
}

function drawStack(g, n, x, w, bottom, step) {
  if (g.childElementCount === n) return;
  g.replaceChildren();
  for (let i = 0; i < n; i++) {
    const r = document.createElementNS(SVGNS, "rect");
    Object.entries({ x, y: bottom - (i + 1) * step, width: w, height: step - 1, rx: 2, class: "disk" })
      .forEach(([k, v]) => r.setAttribute(k, v));
    g.append(r);
  }
}

function appendLog(entries) {
  if (!entries.length) return;
  const log = $("#log");
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
  const frag = document.createDocumentFragment();
  for (const e of entries) {
    if (e.id <= lastLogId) continue;
    lastLogId = e.id;
    const li = document.createElement("li");
    li.className = "k-" + e.kind;
    const t = new Date(e.t * 1000).toLocaleTimeString([], { hour12: false });
    const kind = { "poll-tx": "tx", "poll-rx": "rx", call: "call", result: "ok" }[e.kind] || e.kind;
    li.innerHTML = `<span class="t">${t}</span><span class="k">${kind}</span>` +
      `<span class="m">${esc(e.text)}${e.ascii && e.ascii.replace(/·/g, "").trim() ? `<span class="a">${esc(e.ascii)}</span>` : ""}</span>`;
    frag.append(li);
  }
  log.append(frag);
  while (log.childElementCount > 1500) log.firstChild.remove();
  if (atBottom) log.scrollTop = log.scrollHeight;
}

function handlePrompt(p) {
  const dlg = $("#prompt");
  if (!p) {
    if (dlg.open) dlg.close();
    shownPromptId = null;
    return;
  }
  if (shownPromptId === p.id) return;
  shownPromptId = p.id;
  $("#prompt-title").textContent = p.title;
  $("#prompt-text").textContent = p.text;
  const input = $("#prompt-input");
  const hasInput = p.input != null;
  input.hidden = !hasInput;
  if (hasInput) input.value = p.input;
  const row = $("#prompt-buttons");
  row.replaceChildren();
  for (const label of p.buttons) {
    const b = document.createElement("button");
    b.textContent = label;
    b.className = label === "Reject" || label.startsWith("Skip") ? "stop" : "primary";
    b.addEventListener("click", () => post("/api/answer",
      hasInput ? { id: p.id, value: label, text: input.value } : { id: p.id, value: label }));
    row.append(b);
  }
  const stop = document.createElement("button");
  stop.textContent = "Stop run";
  stop.addEventListener("click", () => post("/api/stop"));
  row.append(stop);
  dlg.showModal();
  if (hasInput) { input.focus(); input.select(); }
}

function esc(s) {
  return String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

init();
