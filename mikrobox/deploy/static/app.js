"use strict";
{
const $ = id => document.getElementById(id);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const isRaw = b => b instanceof Blob || b instanceof ArrayBuffer;

async function api(path, opts = {}) {
  const o = {...opts, headers: {...(opts.headers || {})}};
  if (o.body && !isRaw(o.body)) { o.body = JSON.stringify(o.body); o.headers["content-type"] = "application/json"; }
  const r = await fetch(path, o);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) {
    const d = typeof data === "string" ? data : data.detail;
    throw new Error(typeof d === "string" ? d : Array.isArray(d) ? d.map(x => x.msg).join("; ") : JSON.stringify(d));
  }
  return data;
}

const S = {platforms: [], templates: [], devices: [], job: null, logIndex: null, logOffset: 0, tpl: null, editDev: null};
const label = id => (S.platforms.find(p => p.id === id) || {}).label || id || "";
const radio = name => document.querySelector(`input[name=${name}]:checked`)?.value;
const parseVars = t => Object.fromEntries(t.split("\n").map(l => l.trim()).filter(l => l.includes("=")).map(l => [l.slice(0, l.indexOf("=")).trim(), l.slice(l.indexOf("=") + 1)]));
const varsText = o => Object.entries(o || {}).map(([k, v]) => k + "=" + v).join("\n");
const describe = t => t.transport === "ssh" ? `ssh ${t.host}:${t.port}` : t.transport === "serial" ? `serial ${t.serial_port}` : `mac ${t.mac}`;
const status = s => `<span class="st ${esc(s)}"><i></i>${esc(s)}</span>`;
const when = iso => iso ? new Date(iso).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"}) : "";
function arm(btn, text, fn) {  // two-click confirm for destructive buttons
  if (btn.dataset.armed === "1") { btn.dataset.armed = ""; btn.classList.remove("armed"); btn.textContent = btn.dataset.label; fn(); return; }
  btn.dataset.label = btn.textContent; btn.dataset.armed = "1"; btn.classList.add("armed"); btn.textContent = text;
  setTimeout(() => { if (btn.dataset.armed === "1") { btn.dataset.armed = ""; btn.classList.remove("armed"); btn.textContent = btn.dataset.label; } }, 4000);
}
document.querySelectorAll("[data-close]").forEach(b => b.onclick = () => b.closest("dialog").close());

/* navigation */
const screens = ["jobs", "new-job", "devices", "templates", "hardware"];
function show() {
  const h = location.hash.slice(1); const cur = screens.includes(h) ? h : "jobs";
  screens.forEach(n => $("s-" + n).classList.toggle("on", n === cur));
  document.querySelectorAll("#nav a").forEach(a => a.classList.toggle("on", a.getAttribute("href") === "#" + cur));
  ({devices: loadDevices, templates: loadTemplates, jobs: loadJobs, hardware: loadPorts}[cur] || (() => {}))();
}
addEventListener("hashchange", show);
setInterval(() => $("clock").textContent = new Date().toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}), 1000);

/* selects */
function fillPlatforms(sel, blank) { sel.innerHTML = (blank ? `<option value="">${esc(blank)}</option>` : "") + S.platforms.map(p => `<option value="${esc(p.id)}">${esc(p.label)}</option>`).join(""); }
function fillTemplateSelect() {
  const plat = $("f-platform").value, cur = $("f-template").value;
  const list = S.templates.filter(t => !t.platform || t.platform === plat);
  $("f-template").innerHTML = list.length ? list.map(t => `<option value="${esc(t.name)}">${esc(t.name)}${t.clone_of ? " (edited copy of " + esc(t.clone_of) + ")" : ""}</option>`).join("") : '<option value="">No templates for this type</option>';
  if (list.some(t => t.name === cur)) $("f-template").value = cur;
  const t = S.templates.find(x => x.name === $("f-template").value);
  $("tpl-hint").textContent = t ? (t.placeholders.length ? "Needs values for: " + t.placeholders.join(", ") : "No values needed") : "";
  const dcur = $("d-template").value;
  $("d-template").innerHTML = '<option value="">none</option>' + S.templates.map(t => `<option value="${esc(t.name)}">${esc(t.name)}</option>`).join("");
  $("d-template").value = dcur;
}

/* templates */
async function loadTemplates() {
  S.templates = await api("/api/templates");
  $("tpls").innerHTML = S.templates.length ? S.templates.map(t => `<tr data-n="${esc(t.name)}" class="${S.tpl && S.tpl.name === t.name ? "sel" : ""}" style="cursor:pointer"><td class="mono">${esc(t.name)}${t.clone_of ? ' <span class="muted">(copy)</span>' : ""}</td><td>${esc(label(t.platform))}</td><td>${t.placeholders.length}</td></tr>`).join("") : '<tr><td colspan="3" class="muted">No templates yet. Create one or import Oxidized backups.</td></tr>';
  fillTemplateSelect();
}
$("tpls").addEventListener("click", e => { const tr = e.target.closest("tr[data-n]"); if (tr) openTemplate(tr.dataset.n, false); });
async function openTemplate(name, editable) {
  const t = await api("/api/templates/" + encodeURIComponent(name));
  S.tpl = t;
  $("tpl-name").textContent = t.name;
  $("tpl-origin").textContent = t.clone_of ? `Edited copy of ${t.clone_of}. The original is unchanged.` : t.source ? `Imported from ${t.source}` : "";
  $("tpl-text").value = t.text;
  $("tpl-fields").textContent = t.placeholders.length ? "Fields: " + t.placeholders.join(", ") : "No fields";
  $("tpl-platform").value = t.platform || ""; $("tpl-err").textContent = "";
  ["btn-tplchange", "btn-tpldel"].forEach(i => $(i).disabled = false);
  setEditable(editable || !!t.clone_of);
  loadTemplates();
}
function setEditable(on) {
  $("tpl-text").readOnly = !on; $("tpl-platform").disabled = !on;
  $("btn-tplsave").classList.toggle("hidden", !on); $("btn-tplchange").classList.toggle("hidden", on);
}
$("btn-tplchange").onclick = async () => {
  if (!S.tpl) return;
  try { const c = await api(`/api/templates/${encodeURIComponent(S.tpl.name)}/clone`, {method: "POST"}); await openTemplate(c.name, true); $("tpl-text").focus(); }
  catch (e) { $("tpl-err").textContent = e.message; }
};
$("btn-tplsave").onclick = async () => {
  if (!S.tpl) return;
  try {
    await api("/api/templates/" + encodeURIComponent(S.tpl.name), {method: "PUT", body: {text: $("tpl-text").value, platform: $("tpl-platform").value || null}});
    await openTemplate(S.tpl.name, true); $("tpl-err").innerHTML = '<span class="okmsg">Saved</span>';
  } catch (e) { $("tpl-err").textContent = e.message; }
};
$("btn-tpldel").onclick = e => arm(e.currentTarget, "Click again to delete", async () => {
  await api("/api/templates/" + encodeURIComponent(S.tpl.name), {method: "DELETE"});
  S.tpl = null; $("tpl-text").value = ""; $("tpl-name").textContent = "No template selected"; $("tpl-origin").textContent = ""; $("tpl-fields").textContent = "";
  ["btn-tplchange", "btn-tpldel"].forEach(i => $(i).disabled = true); loadTemplates();
});
$("btn-newtpl").onclick = async () => {
  let n = 1; while (S.templates.some(t => t.name === "new-template" + n)) n++;
  await api("/api/templates/new-template" + n, {method: "PUT", body: {text: "hostname {{name}}\n", platform: null}});
  await openTemplate("new-template" + n, true);
};

/* oxidized import */
$("btn-import").onclick = () => { $("imp-out").classList.add("hidden"); $("imp-err").textContent = ""; $("dlg-import").showModal(); };
$("impform").addEventListener("submit", async e => {
  e.preventDefault(); $("imp-err").textContent = ""; $("btn-impgo").disabled = true;
  try {
    const f = $("i-file").files[0]; let r;
    const opts = {default_platform: $("i-default").value || null, prefix: $("i-prefix").value, templatize_hostname: $("i-host").checked, overwrite: $("i-over").checked};
    if (f) {
      const q = new URLSearchParams({prefix: opts.prefix, templatize_hostname: opts.templatize_hostname, overwrite: opts.overwrite});
      if (opts.default_platform) q.set("default_platform", opts.default_platform);
      r = await api("/api/import/oxidized/upload?" + q, {method: "POST", body: await f.arrayBuffer(), headers: {"content-type": "application/octet-stream"}});
    } else {
      if (!$("i-source").value.trim()) throw new Error("Give a folder, a git URL or a file.");
      r = await api("/api/import/oxidized", {method: "POST", body: {source: $("i-source").value.trim(), ...opts}});
    }
    $("imp-out").textContent = r.imported.map(x => `imported ${x.template}  (${label(x.platform)})` + x.warnings.map(w => "\n    note: " + w).join(""))
      .concat(r.skipped.map(x => `skipped  ${x.file}: ${x.reason}`)).join("\n") + `\n\n${r.imported.length} imported, ${r.skipped.length} skipped`;
    $("imp-out").classList.remove("hidden"); loadTemplates();
  } catch (err) { $("imp-err").textContent = err.message; } finally { $("btn-impgo").disabled = false; }
});

/* devices */
const selected = () => [...document.querySelectorAll(".dsel:checked")].map(x => x.value);
function devButtons() {
  const n = selected().length;
  $("btn-dev-edit").disabled = $("btn-dev-console").disabled = n !== 1;
  ["btn-dev-deploy", "btn-dev-backup", "btn-dev-backupreset", "btn-dev-reset", "btn-dev-del"].forEach(i => $(i).disabled = n === 0);
}
async function loadDevices() {
  S.devices = await api("/api/devices");
  $("dev-sub").textContent = `${S.devices.length} device${S.devices.length === 1 ? "" : "s"}`;
  $("devs").innerHTML = S.devices.length ? S.devices.map(d => `<tr><td><input type="checkbox" class="dsel" value="${esc(d.name)}"></td><td><b>${esc(d.name)}</b></td><td>${esc(label(d.platform))}</td><td>${esc(d.model)}</td><td class="mono">${esc(describe(d.target))}</td><td class="mono">${esc(d.template || "")}</td><td>${d.last_status ? `<span class="${d.last_status.startsWith("failed") ? "st failed" : ""}">${esc(d.last_status)}</span> <span class="muted">${esc(when(d.last_deployed))}</span>` : '<span class="muted">never</span>'}</td></tr>`).join("") : '<tr><td colspan="7" class="muted">No devices yet. Add one, register a discovered MikroTik, or run a bulk job.</td></tr>';
  $("dev-all").checked = false; devButtons();
}
$("devs").addEventListener("change", devButtons);
$("devs").addEventListener("click", e => { if (e.target.closest("input")) return; const tr = e.target.closest("tr"); const cb = tr?.querySelector(".dsel"); if (cb) { cb.checked = !cb.checked; devButtons(); } });
$("devs").addEventListener("dblclick", e => { const cb = e.target.closest("tr")?.querySelector(".dsel"); if (cb) openDevice(S.devices.find(d => d.name === cb.value)); });
$("dev-all").onchange = e => { document.querySelectorAll(".dsel").forEach(c => c.checked = e.target.checked); devButtons(); };
function openDevice(d, prefill) {
  S.editDev = d ? d.name : null; $("devdlg-err").textContent = "";
  $("dev-dlg-title").textContent = d ? "Edit device: " + d.name : "Add device";
  const t = d ? d.target : {transport: prefill?.mac ? "mac" : "serial"};
  $("d-name").value = d?.name || prefill?.name || "";
  $("d-platform").value = d?.platform || (prefill?.mac ? "routeros" : $("f-platform").value);
  $("d-model").value = d?.model || prefill?.board || "";
  $("d-transport").value = t.transport;
  $("d-addr").value = t.transport === "ssh" ? `${t.host}:${t.port}` : t.transport === "serial" ? (t.serial_port || prefill?.port || "") : (t.mac || prefill?.mac || "");
  $("d-baud").value = t.baud || 115200; $("d-user").value = d?.credentials.username || "admin";
  ["d-pass", "d-newpass", "d-enable"].forEach(i => $(i).value = "");
  $("d-template").value = d?.template || ""; $("d-vars").value = varsText(d?.vars);
  $("dlg-dev").showModal();
}
$("btn-adddev").onclick = () => openDevice(null);
$("btn-dev-edit").onclick = () => openDevice(S.devices.find(d => d.name === selected()[0]));
$("btn-dev-console").onclick = () => openConsole(selected()[0]);
$("devform").addEventListener("submit", async e => {
  e.preventDefault();
  const tr = $("d-transport").value, addr = $("d-addr").value.trim(), target = {transport: tr};
  if (tr === "ssh") { const [h, p] = addr.split(":"); target.host = h; target.port = +(p || 22); }
  else if (tr === "serial") { target.serial_port = addr; target.baud = +$("d-baud").value; }
  else target.mac = addr;
  const body = {name: $("d-name").value.trim(), platform: $("d-platform").value, model: $("d-model").value, target,
    credentials: {username: $("d-user").value, password: $("d-pass").value, new_password: $("d-newpass").value || null, enable_password: $("d-enable").value || null},
    template: $("d-template").value || null, vars: parseVars($("d-vars").value)};
  try {
    if (S.editDev) await api("/api/devices/" + encodeURIComponent(S.editDev), {method: "PUT", body});
    else await api("/api/devices", {method: "POST", body});
    $("dlg-dev").close(); loadDevices();
  } catch (err) { $("devdlg-err").textContent = err.message; }
});
async function runSelected(action, extra = {}) {
  try { const job = await api("/api/jobs", {method: "POST", body: {devices: selected(), action, mode: "parallel", ...extra}}); location.hash = "jobs"; followJob(job.id); }
  catch (e) { $("dev-err").textContent = e.message; }
}
$("btn-dev-deploy").onclick = () => runSelected("deploy");
$("btn-dev-backup").onclick = () => runSelected("backup", {backup: {reset_after: false}});
$("btn-dev-backupreset").onclick = e => arm(e.currentTarget, `Click again: back up then wipe ${selected().length}`, () => runSelected("backup", {backup: {reset_after: true}, reset: {}}));
$("btn-dev-reset").onclick = e => arm(e.currentTarget, `Click again to wipe ${selected().length}`, () => runSelected("reset"));
$("btn-dev-del").onclick = e => arm(e.currentTarget, "Click again to remove", async () => {
  for (const n of selected()) await api("/api/devices/" + encodeURIComponent(n), {method: "DELETE"});
  loadDevices();
});

/* ports and discovery */
async function loadPorts() {
  const ports = await api("/api/ports");
  $("ports").innerHTML = ports.length ? ports.map(p => `<tr><td class="mono">${esc(p)}</td><td style="text-align:right"><button data-port="${esc(p)}">Add as device</button></td></tr>`).join("") : '<tr><td colspan="2" class="muted">No USB-serial adapters found.</td></tr>';
}
$("btn-ports").onclick = loadPorts;
$("ports").addEventListener("click", e => { const b = e.target.closest("button[data-port]"); if (b) openDevice(null, {port: b.dataset.port}); });
$("btn-discover").onclick = async () => {
  const b = $("btn-discover"); b.disabled = true; b.textContent = "Listening...";
  try {
    const found = await api("/api/discover?seconds=5", {method: "POST"});
    $("disc").innerHTML = found.length ? found.map(n => `<tr><td class="mono">${esc(n.mac)}</td><td>${esc(n.identity)}</td><td>${esc(n.board)}</td><td class="mono">${esc(n.version)}</td><td class="mono">${esc(n.ipv4)}</td><td style="text-align:right"><button data-mac="${esc(n.mac)}" data-board="${esc(n.board)}" data-id="${esc(n.identity)}">Add as device</button></td></tr>`).join("") : '<tr><td colspan="6" class="muted">Nothing answered. Check the cable and that this box is on the same network segment.</td></tr>';
  } catch (e) { $("disc").innerHTML = `<tr><td colspan="6" class="st failed">${esc(e.message)}</td></tr>`; }
  finally { b.disabled = false; b.textContent = "Discover (5 s)"; }
};
$("disc").addEventListener("click", e => {
  const b = e.target.closest("button[data-mac]");
  if (b) openDevice(null, {mac: b.dataset.mac, board: b.dataset.board, name: (b.dataset.id || "mikrotik").replace(/[^A-Za-z0-9._-]/g, "-") + "-" + b.dataset.mac.slice(-5).replace(":", "")});
});

/* new bulk job */
function onAction() {
  const v = radio("action");
  document.querySelectorAll(".deploy-only").forEach(x => x.classList.toggle("hidden", v !== "deploy"));
  document.querySelectorAll(".backup-only").forEach(x => x.classList.toggle("hidden", v !== "backup"));
  document.querySelectorAll(".reset-only").forEach(x => x.classList.toggle("hidden", !(v === "reset" || (v === "backup" && $("f-resetafter").checked))));
  updateStart();
}
$("f-resetafter").onchange = onAction;
document.querySelectorAll("input[name=action]").forEach(r => r.onchange = onAction);
document.querySelectorAll("input[name=tr]").forEach(r => r.onchange = () => { $("f-chips").innerHTML = ""; $("f-targets").value = ""; targetHint(); preview(); });
function targetHint() { const t = radio("tr"); $("tgt-hint").textContent = t === "serial" ? "Scan lists USB-serial ports" : t === "mac" ? "Scan finds MikroTiks by MAC" : "host or host:port, one per line"; $("btn-scan").classList.toggle("hidden", t === "ssh"); }
function macAllowed() {
  const p = S.platforms.find(x => x.id === $("f-platform").value); const ok = !!(p && p.mac_telnet);
  const r = document.querySelector("input[name=tr][value=mac]"); r.disabled = !ok; $("mac-opt").style.opacity = ok ? 1 : .45; $("mac-opt").title = ok ? "" : "MikroTik only";
  if (!ok && r.checked) { document.querySelector("input[name=tr][value=serial]").checked = true; targetHint(); }
}
$("f-platform").addEventListener("change", () => { macAllowed(); fillTemplateSelect(); });
$("f-template").addEventListener("change", fillTemplateSelect);
$("btn-scan").onclick = async () => {
  const t = radio("tr"), b = $("btn-scan"); b.disabled = true;
  try {
    let items = [];
    if (t === "serial") items = (await api("/api/ports")).map(p => [p, ""]);
    else { b.textContent = "Listening..."; items = (await api("/api/discover?seconds=5", {method: "POST"})).map(n => [n.mac, n.board]); }
    $("f-chips").innerHTML = items.length ? items.map(([v, x]) => `<span class="chip" data-v="${esc(v)}">${esc(v)}${x ? " · " + esc(x) : ""}</span>`).join("") : '<span class="muted">None found</span>';
  } catch (e) { $("job-err").textContent = e.message; } finally { b.disabled = false; b.textContent = "Scan"; }
};
$("f-chips").addEventListener("click", e => {
  const c = e.target.closest(".chip[data-v]"); if (!c) return; c.classList.toggle("on");
  const chipVals = [...$("f-chips").querySelectorAll(".chip")].map(x => x.dataset.v);
  const on = [...$("f-chips").querySelectorAll(".chip.on")].map(x => x.dataset.v);
  const typed = targets().filter(v => !chipVals.includes(v));
  $("f-targets").value = [...on, ...typed].join("\n"); preview();
});
["f-count", "f-name", "f-targets"].forEach(i => $(i).addEventListener("input", preview));
function fmtName(p, n) { if (!p.includes("{n")) return p + "-" + n; return p.replace(/\{n(?::0?(\d+))?\}/g, (m, w) => w ? String(n).padStart(+w, "0") : String(n)); }
const targets = () => $("f-targets").value.split("\n").map(s => s.trim()).filter(Boolean);
const count = () => Math.max(1, Math.min(256, +$("f-count").value || 1));
function preview() {
  const t = targets();
  $("prev").innerHTML = Array.from({length: count()}, (_, i) => `<tr><td>${i + 1}</td><td>${esc(fmtName($("f-name").value, i + 1))}</td><td class="mono">${t.length ? esc(t[i % t.length]) : '<span class="muted">no target</span>'}</td></tr>`).join("");
  updateStart();
}
function updateStart() {
  const a = radio("action"), verb = a === "reset" ? "Reset " : a === "backup" ? ($("f-resetafter").checked ? "Back up and reset " : "Back up ") : "Deploy ";
  $("btn-start").textContent = verb + count() + " device" + (count() === 1 ? "" : "s");
}
$("btn-change").onclick = async () => {
  const n = $("f-template").value; if (!n) return;
  try { const c = await api(`/api/templates/${encodeURIComponent(n)}/clone`, {method: "POST"}); await loadTemplates(); $("f-template").value = c.name; fillTemplateSelect(); location.hash = "templates"; await openTemplate(c.name, true); }
  catch (e) { $("job-err").textContent = e.message; }
};
async function submitJob(dry) {
  $("job-err").textContent = ""; const mode = radio("mode"), action = radio("action");
  const body = {action, platform: $("f-platform").value, model: $("f-model").value, count: count(), name_pattern: $("f-name").value,
    template: action === "deploy" ? $("f-template").value || null : null, vars: parseVars($("f-vars").value), transport: radio("tr"), targets: targets(),
    credentials: {username: $("f-user").value, password: $("f-pass").value, new_password: $("f-newpass").value || null, enable_password: $("f-enable").value || null},
    mode: mode === "parallel" ? "parallel" : "sequential", pause_between: mode === "wait", continue_on_error: $("f-continue").checked, dry_run: dry,
    reset: action !== "deploy" ? {keep_defaults: $("f-keepdef").checked, keep_users: $("f-keepusers").checked} : null,
    backup: action === "backup" ? {reset_after: $("f-resetafter").checked, templatize_hostname: $("f-templatize").checked} : null};
  try { const job = await api("/api/jobs/bulk", {method: "POST", body}); location.hash = "jobs"; followJob(job.id); }
  catch (e) { $("job-err").textContent = e.message; }
}
$("jobform").addEventListener("submit", e => { e.preventDefault(); submitJob(false); });
$("btn-dry").onclick = () => submitJob(true);

/* jobs */
async function loadJobs() {
  const jobs = await api("/api/jobs");
  $("joblist").innerHTML = jobs.length ? jobs.slice(0, 50).map(j => `<tr data-id="${j.id}" class="${S.job && S.job.id === j.id ? "sel" : ""}" style="cursor:pointer"><td>${j.id}</td><td>${esc(when(j.created))}</td><td>${{deploy: "Deploy", reset: "Factory reset", backup: j.backup && j.backup.reset_after ? "Backup + reset" : "Backup"}[j.action]}${j.dry_run ? " (dry run)" : ""}</td><td>${j.items.length}</td><td>${j.mode === "parallel" ? "All at once" : "One at a time"}</td><td>${status(j.status)}</td></tr>`).join("") : '<tr><td colspan="6" class="muted">No jobs yet. Start one from New bulk job or the device list.</td></tr>';
  if (!S.job && jobs.length) followJob(jobs[0].id);
}
$("joblist").addEventListener("click", e => { const tr = e.target.closest("tr[data-id]"); if (tr) followJob(+tr.dataset.id); });
let timer = null;
function followJob(id) { S.job = {id}; S.logIndex = null; S.logOffset = 0; $("log").textContent = ""; clearInterval(timer); tick(); timer = setInterval(tick, 1000); }
async function tick() {
  if (!S.job) return; let j;
  try { j = await api("/api/jobs/" + S.job.id); } catch (e) { return; }
  S.job = j;
  const n = st => j.items.filter(i => i.status === st).length;
  $("job-pane").classList.remove("hidden"); $("log-pane").classList.remove("hidden");
  const what = {deploy: "deploy", reset: "factory reset", backup: j.backup && j.backup.reset_after ? "backup + factory reset" : "backup"}[j.action];
  $("job-title").textContent = `Job ${j.id}: ${what}${j.dry_run ? " (dry run)" : ""}`;
  $("job-sub").textContent = `${n("ok")} ok, ${n("running")} running, ${n("failed")} failed of ${j.items.length}`;
  const live = ["running", "waiting"].includes(j.status);
  $("job-actions").innerHTML = (live ? '<button class="danger" id="btn-cancel">Cancel job</button>' : "") + (!live && (n("failed") || n("skipped")) ? '<button class="pri" id="btn-retry">Retry failed</button>' : "");
  if ($("btn-cancel")) $("btn-cancel").onclick = () => api(`/api/jobs/${j.id}/cancel`, {method: "POST"});
  if ($("btn-retry")) $("btn-retry").onclick = async () => { const nj = await api(`/api/jobs/${j.id}/retry`, {method: "POST"}); followJob(nj.id); loadJobs(); };
  const waiting = j.items.find(i => i.status === "waiting");
  $("job-wait").classList.toggle("hidden", !(j.status === "waiting" && waiting));
  if (waiting) $("job-wait-text").textContent = `Plug in ${waiting.device} on ${describe(waiting.target)}, then continue.`;
  $("items").innerHTML = j.items.map(i => `<tr data-i="${i.index}" class="${S.logIndex === i.index ? "sel" : ""}" style="cursor:pointer"><td>${i.index}</td><td><b>${esc(i.device)}</b></td><td class="mono">${esc(describe(i.target))}</td><td class="mono">${esc(i.template || "")}</td><td>${status(i.status)}</td><td class="muted">${i.error ? esc(i.error.slice(0, 120)) : i.result ? "saved as " + esc(i.result) : ""}</td><td style="text-align:right">${i.status === "ok" || i.status === "failed" ? `<button data-console="${esc(i.device)}">Console</button>` : ""}</td></tr>`).join("");
  if (S.logIndex === null) { const pick = j.items.find(i => i.status === "running") || j.items.find(i => i.status === "failed") || j.items[0]; if (pick) setLog(pick.index); }
  await pullLog();
  if (!live) { clearInterval(timer); timer = null; loadJobs(); }
}
function setLog(i) { S.logIndex = i; S.logOffset = 0; $("log").textContent = ""; const it = S.job.items.find(x => x.index === i); $("log-title").textContent = "Log: " + (it ? it.device : ""); document.querySelectorAll("#items tr").forEach(r => r.classList.toggle("sel", +r.dataset.i === i)); }
$("items").addEventListener("click", e => {
  const c = e.target.closest("button[data-console]"); if (c) { openConsole(c.dataset.console); return; }
  const tr = e.target.closest("tr[data-i]"); if (tr) { setLog(+tr.dataset.i); pullLog(); }
});
async function pullLog() {
  if (S.logIndex === null || !S.job) return;
  const t = await api(`/api/jobs/${S.job.id}/log/${S.logIndex}?offset=${S.logOffset}`);
  if (t) { S.logOffset += new TextEncoder().encode(t).length; const el = $("log"); const bottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 30; el.textContent += t; if (bottom) el.scrollTop = el.scrollHeight; }
}
$("btn-resume").onclick = () => S.job && api(`/api/jobs/${S.job.id}/resume`, {method: "POST"}).then(tick);

/* console window */
let term = null, fit = null, ws = null;
function openConsole(name) {
  $("term-title").textContent = "Console: " + name; $("term-state").textContent = "connecting...";
  $("dlg-term").showModal();
  if (!term) {
    term = new Terminal({fontSize: 13, cursorBlink: true, scrollback: 5000, fontFamily: "ui-monospace,Menlo,Consolas,monospace"});
    fit = new FitAddon.FitAddon(); term.loadAddon(fit); term.open($("term"));
    term.onData(d => ws && ws.readyState === 1 && ws.send(new TextEncoder().encode(d)));
    term.onResize(({cols, rows}) => ws && ws.readyState === 1 && ws.send(JSON.stringify({resize: [cols, rows]})));
    addEventListener("resize", () => $("dlg-term").open && fit.fit());
  }
  term.reset(); setTimeout(() => { fit.fit(); term.focus(); }, 30);
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/api/devices/${encodeURIComponent(name)}/console`);
  ws.binaryType = "arraybuffer";
  ws.onopen = () => { $("term-state").textContent = "connected"; ws.send(JSON.stringify({resize: [term.cols, term.rows]})); };
  ws.onmessage = e => typeof e.data === "string" ? term.write(e.data) : term.write(new Uint8Array(e.data));
  ws.onclose = e => { $("term-state").textContent = "closed"; term.write(`\r\n\x1b[33m[session closed${e.reason ? ": " + e.reason : ""}]\x1b[0m\r\n`); };
}
function closeConsole() { if (ws) { ws.close(); ws = null; } $("dlg-term").close(); }
$("term-close").onclick = closeConsole;
$("dlg-term").addEventListener("cancel", e => { e.preventDefault(); });  // Esc goes to the device, not the dialog

/* boot */
(async () => {
  S.platforms = await api("/api/platforms");
  fillPlatforms($("f-platform")); fillPlatforms($("d-platform")); fillPlatforms($("tpl-platform"), "any type"); fillPlatforms($("i-default"), "skip those backups");
  $("hostname").textContent = location.host;
  await loadTemplates(); macAllowed(); targetHint(); preview(); show();
})();
}
