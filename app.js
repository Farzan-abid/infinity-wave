const $ = s => document.querySelector(s);
let me = null, busy = false, clinic = {};

async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: "same-origin", headers: { "Content-Type": "application/json" }, ...opts });
  let data = {};
  try { data = await r.json(); } catch (e) {}
  if (!r.ok) throw Object.assign(new Error(data.error || "Request failed"), { status: r.status });
  return data;
}
function toast(t) { const el = $("#toast"); el.textContent = t; el.classList.remove("hidden"); clearTimeout(toast.t); toast.t = setTimeout(() => el.classList.add("hidden"), 3200); }
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
const DN = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"], MN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function fmt(iso) { if (!iso) return ""; const [d, t] = iso.split("T"); const x = new Date(d + "T00:00:00"); return `${DN[x.getDay()]} ${x.getDate()} ${MN[x.getMonth()]} ${t}`; }

function show(view) {
  for (const v of ["login", "patient", "admin"]) $("#" + v + "View").classList.toggle("hidden", v !== view);
  $("#logoutBtn").classList.toggle("hidden", view === "login");
  $("#who").textContent = me ? (me.role === "admin" ? "Reception desk" : me.role === "doctor" ? `${me.name} (doctor)` : me.name) : "";
}
function setClinic(c) { clinic = c; $("#clinicDate").textContent = c.today_label; }

async function boot() {
  const d = await api("/api/me");
  setClinic(d.clinic);
  me = d.user;
  route();
}
function route() {
  if (!me) return show("login");
  if (me.role === "patient") { show("patient"); initPatient(); } else { show("admin"); initAdmin(); }
}

$("#loginForm").addEventListener("submit", async e => {
  e.preventDefault();
  $("#loginErr").classList.add("hidden");
  try {
    const d = await api("/api/login", { method: "POST", body: JSON.stringify({ email: $("#email").value, password: $("#password").value }) });
    me = d.user; setClinic(d.clinic); route();
  } catch (err) { $("#loginErr").textContent = err.message; $("#loginErr").classList.remove("hidden"); }
});
document.querySelectorAll(".quick button").forEach(b => b.onclick = () => { $("#email").value = b.dataset.e; $("#password").value = "Demo123!"; });
$("#logoutBtn").onclick = async () => { await api("/api/logout", { method: "POST" }); me = null; $("#log").innerHTML = ""; show("login"); };

// ---------- patient ----------
let patientReady = false, lastIds = new Set();
async function initPatient() {
  $("#log").innerHTML = ""; $("#chips").innerHTML = "";
  await loadAppts();
  const h = await api("/api/chat/history");
  if (!h.messages.length) {
    addMsg({ role: "assistant", text: "Hi! I'm the ShifaCare booking assistant. Tell me what you need, for example “Book me with the dentist on Wednesday at 4” or “Move my appointment to Friday”. I'll always check the real schedule and ask you to confirm before anything changes.",
      chips: ["Show my appointments", "Move my appointment to Friday, same time", "Which doctors do you have?"] });
  } else h.messages.forEach(m => addMsg(m, true));
  if (!patientReady) {
    patientReady = true;
    $("#chatForm").addEventListener("submit", e => { e.preventDefault(); const t = $("#msg").value.trim(); if (t) { $("#msg").value = ""; send(t); } });
  }
}
function scroll() { const l = $("#log"); l.scrollTop = l.scrollHeight; }
function addMsg(m, fromHistory) {
  const div = document.createElement("div");
  div.className = "msg " + m.role + (m.success ? " success" : "") + (m.error ? " error" : "") + (m.emergency ? " emergency" : "");
  div.textContent = m.text;
  if (m.card) div.appendChild(renderCard(m.card));
  $("#log").appendChild(div);
  $("#chips").innerHTML = "";
  if (m.chips && m.role === "assistant" && (!fromHistory || div === $("#log").lastChild)) renderChips(m.chips);
  scroll();
  return div;
}
function renderChips(chips) {
  const box = $("#chips"); box.innerHTML = "";
  chips.forEach(c => { const b = document.createElement("button"); b.className = "chip"; b.type = "button"; b.textContent = c.label || c; b.onclick = () => send(c.send || c); box.appendChild(b); });
}
function renderCard(c) {
  const el = document.createElement("div"); el.className = "card";
  const title = { reschedule: "Reschedule appointment", book: "Book appointment", cancel: "Cancel appointment" }[c.action];
  let rows = `<div class="row"><span>Doctor</span><span>${esc(c.doctor)}</span></div>`;
  if (c.old) rows += `<div class="row ${c.new ? "old" : ""}"><span>${c.new ? "From" : "When"}</span><span>${esc(fmt(c.old))}</span></div>`;
  if (c.new) rows += `<div class="row"><span>${c.old ? "To" : "When"}</span><b>${esc(fmt(c.new))}</b></div>`;
  el.innerHTML = `<h4>${title}</h4>${rows}`;
  const act = document.createElement("div");
  if (!c.status || c.status === "PENDING") {
    act.className = "actions";
    act.innerHTML = `<button class="btn primary">Confirm</button><button class="btn ghost">Cancel</button>`;
    const [ok, no] = act.querySelectorAll("button");
    ok.onclick = () => decide(c.token, "confirm", el); no.onclick = () => decide(c.token, "cancel", el);
  } else {
    act.className = "done";
    act.textContent = { CONFIRMED: "✓ Confirmed", DECLINED: "Declined, nothing changed", SUPERSEDED: "Replaced by a newer request", FAILED: "Could not be completed" }[c.status] || c.status;
  }
  el.appendChild(act); return el;
}
function lock(on) { busy = on; $("#sendBtn").disabled = on; document.querySelectorAll(".card .btn,.chip").forEach(b => b.disabled = on); }

async function send(text) {
  if (busy) return;
  lock(true);
  addMsg({ role: "user", text });
  const prog = document.createElement("div"); prog.className = "progress";
  prog.innerHTML = `<div class="step"><span class="spin"></span><span>Reading your message...</span></div>`;
  $("#log").appendChild(prog); scroll();
  const step = (t) => {
    const last = prog.lastElementChild; last.classList.add("done"); last.querySelector(".spin")?.remove();
    const d = document.createElement("div"); d.className = "step"; d.innerHTML = `<span class="spin"></span><span>${esc(t)}</span>`; prog.appendChild(d); scroll();
  };
  try {
    const r = await fetch("/api/chat", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: text }) });
    if (r.status === 401) { me = null; show("login"); toast("Session expired, please log in again."); return; }
    if (!r.ok || !r.body) throw new Error("server");
    const reader = r.body.getReader(), dec = new TextDecoder(); let buf = "", got = false;
    for (;;) {
      const { value, done } = await reader.read(); if (done) break;
      buf += dec.decode(value, { stream: true });
      let i; while ((i = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, i).trim(); buf = buf.slice(i + 1); if (!line) continue;
        const ev = JSON.parse(line);
        if (ev.type === "progress") step(ev.text);
        else if (ev.type === "reply") { got = true; prog.remove(); addMsg(ev.message); }
      }
    }
    if (!got) throw new Error("no reply");
  } catch (e) {
    prog.remove();
    addMsg({ role: "assistant", error: true, text: "I couldn't reach the server just now. Nothing was changed. Please check your connection and try again." });
  } finally { lock(false); await loadAppts(true); $("#msg").focus(); }
}
async function decide(token, decision, cardEl) {
  if (busy) return; lock(true);
  cardEl.querySelector(".actions")?.replaceChildren(Object.assign(document.createElement("span"), { className: "done", textContent: decision === "confirm" ? "Saving your change..." : "Cancelling..." }));
  try {
    const d = await api("/api/chat/decision", { method: "POST", body: JSON.stringify({ token, decision }) });
    document.querySelectorAll(".card .actions").forEach(a => a.remove());
    cardEl.querySelector(".done")?.remove();
    const st = document.createElement("div"); st.className = "done"; st.textContent = decision === "confirm" ? (d.message.success ? "✓ Confirmed" : "Could not be completed") : "Declined, nothing changed"; cardEl.appendChild(st);
    addMsg({ role: "user", text: decision === "confirm" ? "✔ Confirm" : "✖ Cancel" });
    addMsg(d.message);
  } catch (e) { addMsg({ role: "assistant", error: true, text: e.message || "Something went wrong, nothing was changed." }); }
  finally { lock(false); await loadAppts(true); }
}

async function loadAppts(flash) {
  const d = await api("/api/appointments");
  const box = $("#myAppts"); const prev = lastIds;
  const up = d.appointments.filter(a => a.status === "BOOKED"), ca = d.appointments.filter(a => a.status === "CANCELLED");
  const key = a => a.id + "|" + a.start + "|" + a.status;
  lastIds = new Set(d.appointments.map(key));
  const item = a => `<div class="appt ${flash && !prev.has(key(a)) ? "flash" : ""}"><b>${esc(a.day)}, ${esc(a.time)}</b>
      <div class="sub">${esc(a.doctor)} · ${esc(a.speciality)}${a.reason ? " · " + esc(a.reason) : ""}</div>
      <span class="tag ${a.status === "CANCELLED" ? "cancelled" : ""}">${a.status}</span>
      ${a.status === "BOOKED" ? `<div class="btns"><button data-t="Move my ${esc(a.doctor)} appointment to ">Reschedule</button><button data-t="Cancel my appointment with ${esc(a.doctor)} on ${esc(a.day)}">Cancel</button></div>` : ""}</div>`;
  box.innerHTML = up.length || ca.length ? up.map(item).join("") + ca.map(item).join("") : `<div class="appt muted">No appointments yet.</div>`;
  box.querySelectorAll("button[data-t]").forEach(b => b.onclick = () => {
    const t = b.dataset.t; if (t.endsWith("to ")) { $("#msg").value = t; $("#msg").focus(); } else send(t);
  });
}

// ---------- reception / doctor ----------
let adminReady = false;
async function initAdmin() {
  const isAdmin = me.role === "admin";
  $("#resetBtn").classList.toggle("hidden", !isAdmin);
  $("#fDoctor").classList.toggle("hidden", !isAdmin);
  $("#adminTitle").textContent = isAdmin ? "All appointments" : "My appointments (read-only)";
  if (!adminReady) {
    adminReady = true;
    ["#fDoctor", "#fDate", "#fStatus"].forEach(s => $(s).addEventListener("change", loadAdmin));
    $("#fClear").onclick = () => { $("#fDoctor").value = ""; $("#fDate").value = ""; $("#fStatus").value = ""; loadAdmin(); };
    $("#resetBtn").onclick = async () => {
      if (!confirm("Delete ALL appointments and chats and restore the 3 seeded appointments?")) return;
      try { const d = await api("/api/admin/reset", { method: "POST" }); toast(d.message); loadAdmin(); } catch (e) { toast(e.message); }
    };
    setInterval(() => { if (me && me.role !== "patient" && !document.hidden) loadAdmin(true); }, 6000);
  }
  loadAdmin();
}
async function loadAdmin(quiet) {
  const q = new URLSearchParams();
  if ($("#fDoctor").value) q.set("doctor", $("#fDoctor").value);
  if ($("#fDate").value) q.set("date", $("#fDate").value);
  if ($("#fStatus").value) q.set("status", $("#fStatus").value);
  let d; try { d = await api("/api/appointments?" + q); } catch (e) { if (!quiet) toast(e.message); return; }
  const sel = $("#fDoctor");
  if (sel.options.length === 1 && d.doctors) d.doctors.forEach(x => sel.add(new Option(x.name, x.id)));
  const tb = $("#adminTable tbody");
  tb.innerHTML = d.appointments.map(a => `<tr class="${a.status === "CANCELLED" ? "cancelled" : ""}"><td>${a.id}</td><td>${esc(a.patient)}</td><td>${esc(a.doctor)}</td>
    <td>${esc(a.day)}</td><td>${esc(a.time)}</td><td><span class="tag ${a.status === "CANCELLED" ? "cancelled" : ""}">${a.status}</span></td>
    <td>${a.history.map(h => `<div class="h">${esc(h.text)}</div>`).join("")}</td></tr>`).join("");
  $("#adminEmpty").classList.toggle("hidden", d.appointments.length > 0);
  $("#recent").innerHTML = (d.recent_changes || []).map(c => `<li>${esc(c.text)}</li>`).join("") || "<li class='muted'>No changes yet</li>";
}

boot();
