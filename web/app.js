// Homebase web app — plain JavaScript, no build step. Text comes from i18n.js via t("key").
"use strict";

const $ = (sel, el = document) => el.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.method || "GET",
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

let STATE = {};
const TZ = () => STATE.settings?.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone;
const LOC = () => t("locale");
const fmtTime = (iso) => new Date(iso).toLocaleTimeString(LOC(), { hour: "numeric", minute: "2-digit", timeZone: TZ() });
const fmtDay = (iso) => new Date(iso).toLocaleDateString(LOC(), { weekday: "short", month: "short", day: "numeric", timeZone: TZ() });
const dayKey = (iso) => new Date(iso).toLocaleDateString("en-CA", { timeZone: TZ() });   // YYYY-MM-DD
// All-day events and todos due "on a day" are calendar dates, not moments: never shift them by time zone.
const fmtDate = (ymd) => new Date(ymd + "T12:00:00Z").toLocaleDateString(LOC(), { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });
const isDayOnly = (iso) => iso.slice(11, 16) === "00:00";
const evDay = (e) => (e.all_day ? e.start_at.slice(0, 10) : dayKey(e.start_at));

// ---------------------------------------------------------------- tabs
const loaders = { today: loadToday, memory: loadMemory, settings: loadSettings };
let currentPage = "chat";
function show(page) {
  currentPage = page;
  document.querySelectorAll(".page").forEach((p) => p.classList.toggle("active", p.id === `page-${page}`));
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.page === page));
  loaders[page]?.();
  if (page === "chat") { $("#chat-badge").hidden = true; scrollDown(); }
}
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => show(b.dataset.page)));

async function refreshState() {
  STATE = await api("/api/state");
  LANG = STATE.settings.language || LANG;
  applyI18n();
  $("#mock-banner").hidden = !STATE.mock;
  $("#assistant-title").textContent = STATE.assistant_name;
  $("#version").textContent = `v${STATE.version}`;
  const n = STATE.pending_memories;
  $("#mem-badge").hidden = !n;
  $("#mem-badge").textContent = n;
  renderThink();
}

// ---------------------------------------------------------------- thinking level (chat page, top left)
function renderThink() {
  const level = STATE.settings?.reasoning || "off";
  $("#think-label").textContent = t("think_" + level);
  $("#think-btn").classList.toggle("on", level !== "off");
  $("#think-title").textContent = t("think_title", { name: STATE.assistant_name });
  document.querySelectorAll("#think-menu [data-level]").forEach((b) => b.classList.toggle("on", b.dataset.level === level));
}
$("#think-btn").addEventListener("click", (e) => { e.stopPropagation(); $("#think-menu").hidden = !$("#think-menu").hidden; });
$("#think-menu").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-level]");
  if (!b) return;
  await api("/api/settings", { method: "PUT", body: { reasoning: b.dataset.level } });
  $("#think-menu").hidden = true;
  await refreshState();
});
document.addEventListener("click", (e) => { if (!e.target.closest("#think-menu")) $("#think-menu").hidden = true; });

// ---------------------------------------------------------------- chat
const box = $("#messages");
const scrollDown = () => (box.scrollTop = box.scrollHeight);
let lastDay = null;

function addDaySep(iso) {
  const k = dayKey(iso);
  if (k === lastDay) return;
  lastDay = k;
  const el = document.createElement("div");
  el.className = "day-sep";
  el.textContent = k === dayKey(new Date().toISOString()) ? t("today") : fmtDay(iso);
  box.appendChild(el);
}

function photoBubble(src, text) {
  const el = document.createElement("div");
  el.className = "msg user";
  el.innerHTML = `<img class="msg-img" src="${esc(src)}" alt="">` + (text ? `<span>${esc(text)}</span>` : "");
  box.appendChild(el);
  return el;
}

function bubble(role, text, cls = "") {
  const el = document.createElement("div");
  el.className = `msg ${role} ${cls}`;
  el.textContent = text;
  if (role === "assistant" && text) formatBubble(el);
  box.appendChild(el);
  return el;
}
// Models like **bold**; show it as bold instead of stars (escaped first, so no HTML gets in).
function formatBubble(el) {
  el.innerHTML = esc(el.textContent).replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>");
}

const TOOL_ICON = { add_event: "📅", update_event: "📅", delete_event: "🗑️", add_todo: "☑️", complete_todo: "✅",
  search_memory: "🔎", remember: "🧠" };
function toolCard(name, result) {
  const el = document.createElement("div");
  el.className = "tool" + (result?.ok ? "" : " fail");
  el.innerHTML = `<span>${TOOL_ICON[name] || "🔧"}</span><span>${esc(result?.message || name)}</span>`;
  box.appendChild(el);
}

function errorBubble(message, retryText) {
  const el = bubble("error", "", "error");
  el.textContent = friendlyError(message);
  if (retryText) {
    const b = document.createElement("button");
    b.textContent = t("retry");
    b.onclick = () => { el.remove(); send(retryText.text ?? retryText, false, retryText.image); };
    el.appendChild(b);
  }
}
function friendlyError(m) {
  const s = String(m || "");
  if (/budget|credit/i.test(s)) return t("err_budget");
  if (/too many|rate/i.test(s)) return t("err_rate");
  if (/provider is having/i.test(s)) return t("err_provider");
  if (/reach/i.test(s)) return t("err_network");
  if (/key/i.test(s)) return t("err_key");
  return t("err_generic", { msg: s });
}

function noticeRow(text) {
  const el = document.createElement("div");
  el.className = "notice";
  el.textContent = text;
  box.appendChild(el);
}
function renderMsg(m) {
  addDaySep(m.created_at);
  if (m.role === "tool") toolCard(m.tool_name, m.tool_data?.result);
  else if (m.role === "notice") noticeRow(m.content);
  else if (m.error) errorBubble(m.error.split(": ").slice(1).join(": "));
  else if (m.image) photoBubble(`/uploads/${m.image}`, m.content);
  else if (m.content) bubble(m.role, m.content);
}

let lastMsgId = 0;
async function loadMessages() {
  const { messages } = await api("/api/messages?limit=80");
  box.innerHTML = "";
  lastDay = null;
  lastMsgId = messages.length ? messages[messages.length - 1].id : 0;
  if (!messages.length) {
    box.innerHTML = `<div class="empty-chat">${t("empty_chat", { name: esc(STATE.assistant_name) })}</div>`;
    return;
  }
  messages.forEach(renderMsg);
  scrollDown();
}
async function syncLastId() {
  const { messages } = await api("/api/messages?limit=1");
  lastMsgId = messages.length ? messages[0].id : 0;
}
// Check-ins and reminders arrive while the app is open: look for new messages now and then.
async function pollNew() {
  if (sending || document.visibilityState !== "visible") return;
  const { messages } = await api(`/api/messages?after=${lastMsgId}`).catch(() => ({ messages: [] }));
  if (!messages.length || sending) return;
  box.querySelector(".empty-chat")?.remove();
  messages.forEach(renderMsg);
  lastMsgId = messages[messages.length - 1].id;
  if (currentPage === "chat") scrollDown(); else $("#chat-badge").hidden = false;
}
setInterval(pollNew, 30000);
document.addEventListener("visibilitychange", pollNew);
navigator.serviceWorker?.addEventListener("message", (e) => { if (e.data?.type === "refresh") pollNew(); });

let sending = false;
async function send(text, echo = true, image = null) {
  if (sending || (!text.trim() && !image)) return;
  sending = true;
  $("#send").disabled = true;
  box.querySelector(".empty-chat")?.remove();
  if (echo) { addDaySep(new Date().toISOString()); image ? photoBubble(image, text) : bubble("user", text); }
  let current = bubble("assistant", "", "typing");
  scrollDown();
  try {
    const res = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, image }) });
    if (!res.ok || !res.body) throw new Error((await res.json().catch(() => ({}))).error || res.statusText);
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {           // one SSE event per blank-line-separated block
        const line = buf.slice(0, i).trim();
        buf = buf.slice(i + 2);
        if (!line.startsWith("data:")) continue;
        const ev = JSON.parse(line.slice(5));
        if (ev.type === "delta") { current.textContent += ev.text; scrollDown(); }
        else if (ev.type === "tool") {
          if (!current.textContent) current.remove(); else formatBubble(current);
          current.classList.remove("typing");
          toolCard(ev.name, ev.result);
          current = bubble("assistant", "", "typing");
          scrollDown();
        }
        else if (ev.type === "error") { current.remove(); current = null; errorBubble(ev.message, { text, image }); }
        else if (ev.type === "done") {
          const ms = ev.info?.first_token_ms;
          $("#chat-sub").textContent = ms != null ? t("first_word", { s: (ms / 1000).toFixed(1) }) : "";
        }
      }
    }
  } catch (e) {
    current?.remove();
    current = null;
    errorBubble(e.message, { text, image });
  } finally {
    if (current) { current.classList.remove("typing"); if (!current.textContent) current.remove(); else formatBubble(current); }
    sending = false;
    $("#send").disabled = false;
    scrollDown();
    syncLastId().catch(() => {});
    refreshState();
  }
}

let pendingPhoto = null;
function clearPhoto() { pendingPhoto = null; $("#photo-preview").hidden = true; $("#photo-input").value = ""; }
async function shrinkPhoto(file, maxSide = 1600) {
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise((ok, bad) => { const i = new Image(); i.onload = () => ok(i); i.onerror = bad; i.src = url; });
    const k = Math.min(1, maxSide / Math.max(img.naturalWidth, img.naturalHeight));
    const c = document.createElement("canvas");
    c.width = Math.round(img.naturalWidth * k); c.height = Math.round(img.naturalHeight * k);
    c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
    return c.toDataURL("image/jpeg", 0.85);
  } finally { URL.revokeObjectURL(url); }
}
$("#photo-input").addEventListener("change", async (e) => {
  const f = e.target.files?.[0];
  if (!f) return;
  try {
    pendingPhoto = await shrinkPhoto(f);
    $("#photo-preview img").src = pendingPhoto;
    $("#photo-preview").hidden = false;
    $("#input").focus();
  } catch { clearPhoto(); alert(t("photo_failed")); }
});
$("#photo-clear").addEventListener("click", clearPhoto);

const input = $("#input");
const isField = (el) => el && (el.tagName === "TEXTAREA" || el.tagName === "SELECT" ||
  (el.tagName === "INPUT" && !["checkbox", "radio", "button", "submit"].includes(el.type)));
document.addEventListener("focusin", (e) => { if (isField(e.target)) document.body.classList.add("typing"); });
document.addEventListener("focusout", () => setTimeout(() => {
  if (!isField(document.activeElement)) document.body.classList.remove("typing");
}, 100));
input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = input.scrollHeight + "px"; });
input.addEventListener("keydown", (e) => {
  const touch = matchMedia("(pointer: coarse)").matches;   // on phones Enter makes a new line
  if (e.key === "Enter" && !e.shiftKey && !touch && !e.isComposing) { e.preventDefault(); $("#composer").requestSubmit(); }
});
$("#composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = input.value;
  if (!text.trim() && !pendingPhoto) return;
  const image = pendingPhoto;
  input.value = "";
  input.style.height = "auto";
  clearPhoto();
  send(text, true, image);
});

// ---------------------------------------------------------------- calendar (month grid, like a wall calendar)
const pad2 = (n) => String(n).padStart(2, "0");
const ymdLocal = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
const todayKey = () => dayKey(new Date().toISOString());
const cal = { y: 0, m: 0, sel: null, data: null, sheet: null, kind: "event" };
(() => { const k = todayKey(); cal.y = +k.slice(0, 4); cal.m = +k.slice(5, 7); })();
const todoDay = (td) => (isDayOnly(td.due_at) ? td.due_at.slice(0, 10) : dayKey(td.due_at));
// every calendar day an event covers (a 7-day break shows on all 7 days)
function evDays(e) {
  const first = evDay(e);
  if (!e.all_day) return [first];
  const out = [], last = e.end_at.slice(0, 10);           // all-day end is exclusive
  for (let d = new Date(first + "T12:00:00Z"); ; d.setUTCDate(d.getUTCDate() + 1)) {
    const k = d.toISOString().slice(0, 10);
    if (out.length && k >= last) break;
    out.push(k);
    if (out.length > 62) break;
  }
  return out;
}

function chipColor(title) {                 // Google classes: a fixed colour per course name
  let h = 1;
  for (const ch of title) h = (h * 5 + ch.charCodeAt(0)) >>> 0;
  return "c" + (h % 6);
}
function chipHtml(x) {
  if (x.todo) return `<span class="gchip todo${x.done ? " done" : ""}">○ ${esc(x.title)}</span>`;
  const cls = x.all_day ? "allday" : x.source === "google" ? chipColor(x.title) : "own";
  return `<span class="gchip ${cls}">${esc(x.title)}</span>`;
}
function gridMax() {                        // how many chips fit in one cell at this screen height
  const cell = $("#cal-days .gcell:not(.other)");
  return Math.max(1, Math.floor(((cell ? cell.clientHeight : 100) - 26) / 17));
}

async function loadToday() {
  const { y, m } = cal;
  const first = new Date(y, m - 1, 1), n = new Date(y, m, 0).getDate();
  const lead = first.getDay(), rows = Math.ceil((lead + n) / 7);
  const gridStart = new Date(y, m - 1, 1 - lead);
  const now = new Date();
  const yearTxt = y !== now.getFullYear() ? (LANG === "zh" ? ` ${y}` : ` ${y}`) : "";
  $("#cal-title").textContent = (LANG === "zh" ? `${m} 月` : first.toLocaleDateString(LOC(), { month: "long" })) + yearTxt;
  $("#cal-week").innerHTML = [...Array(7)].map((_, i) =>
    `<span>${new Date(2026, 10, 1 + i).toLocaleDateString(LOC(), { weekday: "narrow" })}</span>`).join("");   // Nov 1 2026 is a Sunday

  const data = await api(`/api/schedule?start=${ymdLocal(gridStart)}&days=${rows * 7}`);
  cal.data = data;
  const byDay = {};
  for (const e of data.events) for (const k of evDays(e)) (byDay[k] ||= []).push(e);
  for (const td of data.range_todos) (byDay[todoDay(td)] ||= []).push({ ...td, todo: true });

  const tk = todayKey();
  let html = "";
  for (let i = 0; i < rows * 7; i++) {
    const d = new Date(gridStart); d.setDate(gridStart.getDate() + i);
    const key = ymdLocal(d), other = d.getMonth() !== m - 1;
    html += `<button type="button" class="gcell${other ? " other" : ""}${key === tk ? " today" : ""}${key === cal.sel ? " sel" : ""}" data-d="${key}">` +
      `<span class="d">${d.getDate()}</span><span class="chips-box"></span></button>`;
  }
  const grid = $("#cal-days");
  grid.style.gridTemplateRows = `repeat(${rows}, 1fr)`;
  grid.innerHTML = html;
  const max = gridMax();
  grid.querySelectorAll(".gcell").forEach((c) => {
    const items = byDay[c.dataset.d] || [];
    const show = items.length > max ? items.slice(0, max - 1) : items;
    c.querySelector(".chips-box").innerHTML = show.map(chipHtml).join("") +
      (items.length > show.length ? `<span class="gmore">+${items.length - show.length}</span>` : "");
  });

  const open = data.todos;
  $("#cal-todo-cnt").textContent = open.length;
  const nx = open[0];
  $("#cal-todo-next").textContent = nx ? nx.title + (nx.due_at ? ` · ${+todoDay(nx).slice(5, 7)}/${+todoDay(nx).slice(8)}` : "") : t("all_done");
  if (cal.sheet && !cal.editing) renderSheet();
}

function eventRow(e) {
  const time = e.all_day ? t("all_day") : fmtTime(e.start_at);
  const tag = e.source === "google" ? `<span class="tag">${t("tag_google")}</span>`
    : e.recurring ? `<span class="tag">${t("tag_repeats")}</span>` : "";
  const del = e.source === "google" || e.recurring ? ""
    : `<button class="icon-btn" data-del-event="${e.id}" aria-label="${t("delete")}">✕</button>`;
  return `<li class="tappable" data-edit-event="${e.id}" data-start="${esc(e.start_at)}"><span class="time">${time}</span>` +
    `<span class="grow">${esc(e.title)}</span>${tag}${del}</li>`;
}
function todoRow(td) {
  const when = td.due_at ? (isDayOnly(td.due_at) ? fmtDate(td.due_at.slice(0, 10)) : `${fmtDay(td.due_at)} ${fmtTime(td.due_at)}`) : "";
  const check = td.done ? `<button class="check done" data-undo="${td.id}"></button>`
    : `<button class="check" data-todo="${td.id}" aria-label="${t("mark_done")}"></button>`;
  return `<li class="tappable ${td.done ? "is-done" : ""}" data-edit-todo="${td.id}">${check}<span class="grow">${esc(td.title)}` +
    `${when && cal.sheet === "todos" ? ` <span class="muted small">· ${when}</span>` : ""}</span>` +
    `<button class="icon-btn" data-del-todo="${td.id}" aria-label="${t("delete")}">✕</button></li>`;
}

function renderSheet() {
  const data = cal.data;
  cal.editing = null;
  $("#sheet-add").hidden = false;
  if (cal.sheet === "todos") {
    $("#sheet-title").textContent = t("open_todos");
    const done = data.done_today.length ? `<h3 class="sheet-h">${t("done_today_h")}</h3><ul class="list">${data.done_today.map((x) => todoRow({ ...x, done: 1 })).join("")}</ul>` : "";
    $("#sheet-body").innerHTML = (data.todos.length ? `<ul class="list">${data.todos.map(todoRow).join("")}</ul>`
      : `<p class="muted">${t("all_clear")}</p>`) + done;
  } else {
    const d = cal.sel;
    $("#sheet-title").textContent = fmtDate(d);
    const evs = data.events.filter((e) => evDays(e).includes(d));
    const tds = data.range_todos.filter((x) => todoDay(x) === d);
    $("#sheet-body").innerHTML = evs.length || tds.length
      ? `<ul class="list">${evs.map(eventRow).join("")}${tds.map(todoRow).join("")}</ul>`
      : `<p class="muted">${t("day_empty")}</p>`;
  }
}

// ---- editing an event / todo inside the sheet
const hhmm = (iso) => new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: TZ() });
function repeatOf(rule) {
  if (!rule) return "";
  if (/^FREQ=DAILY$/.test(rule)) return "FREQ=DAILY";
  if (/^FREQ=WEEKLY$/.test(rule)) return "FREQ=WEEKLY";
  return "keep";                                   // e.g. a class: Mon/Wed until Dec 18 — leave it as it is
}
function editEventView(ev) {
  cal.editing = { kind: "event", id: ev.id };
  $("#sheet-add").hidden = true;
  if (ev.source === "google") {
    const when = ev.all_day ? t("all_day") : `${fmtTime(ev.start_at)} – ${fmtTime(ev.end_at)}`;
    $("#sheet-body").innerHTML = `<div class="edit-box"><h3>${esc(ev.title)}</h3><p>${when}</p>
      <p class="muted small">${t("google_readonly")}</p><button class="ghost" data-edit-back type="button">${t("back")}</button></div>`;
    return;
  }
  const s = ev.series_start || ev.start_at, e = ev.series_end || ev.end_at;
  const date = ev.all_day ? s.slice(0, 10) : dayKey(s);
  const rep = repeatOf(ev.rrule);
  $("#sheet-body").innerHTML = `<form class="edit-box stack-form" id="edit-form" autocomplete="off">
    <input name="title" value="${esc(ev.title)}" required>
    <label><span>${t(ev.rrule ? "first_day" : "date")}</span><input name="date" type="date" value="${date}" required></label>
    <div class="row"><label><span>${t("start")}</span><input name="start" type="time" value="${ev.all_day ? "" : hhmm(s)}"></label>
      <label><span>${t("end")}</span><input name="end" type="time" value="${ev.all_day ? "" : hhmm(e)}"></label></div>
    <select name="repeat">
      ${rep === "keep" ? `<option value="keep" selected>${t("keep_repeat")}</option>` : ""}
      <option value="" ${rep === "" ? "selected" : ""}>${t("no_repeat")}</option>
      <option value="FREQ=DAILY" ${rep === "FREQ=DAILY" ? "selected" : ""}>${t("every_day")}</option>
      <option value="FREQ=WEEKLY" ${rep === "FREQ=WEEKLY" ? "selected" : ""}>${t("every_week")}</option></select>
    <p class="muted small">${t(ev.rrule ? "edit_series_hint" : "edit_time_hint")}</p>
    <div class="row"><button type="submit">${t("save")}</button><button class="ghost" data-edit-back type="button">${t("cancel")}</button>
      <button class="ghost danger" data-edit-del type="button">${t("delete")}</button></div></form>`;
}
function editTodoView(td) {
  cal.editing = { kind: "todo", id: td.id };
  $("#sheet-add").hidden = true;
  const day = td.due_at ? todoDay(td) : "", time = td.due_at && !isDayOnly(td.due_at) ? hhmm(td.due_at) : "";
  $("#sheet-body").innerHTML = `<form class="edit-box stack-form" id="edit-form" autocomplete="off">
    <input name="title" value="${esc(td.title)}" required>
    <div class="row"><label><span>${t("due_date")}</span><input name="date" type="date" value="${day}"></label>
      <label><span>${t("due_time")}</span><input name="start" type="time" value="${time}"></label></div>
    <p class="muted small">${t("edit_todo_hint")}</p>
    <div class="row"><button type="submit">${t("save")}</button><button class="ghost" data-edit-back type="button">${t("cancel")}</button>
      <button class="ghost danger" data-edit-del type="button">${t("delete")}</button></div></form>`;
}
function findItem(kind, id, start) {
  const d = cal.data;
  if (kind === "event") return d.events.find((e) => e.id === id && (!start || e.start_at === start)) || d.events.find((e) => e.id === id);
  return [...d.todos, ...d.range_todos, ...d.done_today].find((x) => x.id === id);
}
$("#sheet-body").addEventListener("click", async (e) => {
  if (e.target.closest("[data-edit-back]")) { renderSheet(); return; }
  if (e.target.closest("[data-edit-del]")) {
    const { kind, id } = cal.editing;
    const ev = kind === "event" ? findItem("event", id) : null;
    if (!confirm(t(ev?.rrule ? "confirm_delete_series" : kind === "event" ? "confirm_delete_event" : "confirm_delete_todo"))) return;
    await api(`/api/${kind}s/${id}`, { method: "DELETE" });
    await loadToday(); renderSheet();
    return;
  }
  if (e.target.closest("button, input, select, form")) return;
  const li = e.target.closest("[data-edit-event], [data-edit-todo]");
  if (!li) return;
  if (li.dataset.editEvent) editEventView(findItem("event", +li.dataset.editEvent, li.dataset.start));
  else editTodoView(findItem("todo", +li.dataset.editTodo));
});
$("#sheet-body").addEventListener("submit", async (e) => {
  if (e.target.id !== "edit-form") return;
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target).entries());
  const { kind, id } = cal.editing;
  let body;
  if (kind === "event") {
    body = { title: f.title, start: f.start ? `${f.date}T${f.start}` : f.date };
    if (f.start && f.end) body.end = `${f.date}T${f.end}`;
    if (f.repeat !== "keep") body.rrule = f.repeat;
  } else {
    body = { title: f.title, due: f.date ? (f.start ? `${f.date}T${f.start}` : f.date) : "" };
  }
  try {
    await api(`/api/${kind}s/${id}`, { method: "PUT", body });
    await loadToday(); renderSheet();
  } catch (err) { alert(err.message); }
});

function setKind(kind) {
  cal.kind = kind;
  $("#add-kind").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.kind === kind));
  $("#add-repeat").hidden = kind !== "event";
  $("#add-hint").textContent = t(kind === "event" ? "add_event_hint" : "add_todo_hint");
}
function openSheet(kind, day) {
  cal.sheet = kind;
  if (kind === "day") {
    cal.sel = day;
    document.querySelectorAll(".gcell.sel").forEach((x) => x.classList.remove("sel"));
    $(`.gcell[data-d="${day}"]`)?.classList.add("sel");
  }
  $("#add-date").value = kind === "day" ? day : "";
  $("#add-time").value = ""; $("#add-title").value = ""; $("#add-repeat").value = "";
  setKind(kind === "todos" ? "todo" : "event");
  renderSheet();
  $("#cal-sheet").hidden = false;
}
function closeSheet() {
  document.activeElement?.blur();
  cal.sheet = null;
  $("#cal-sheet").hidden = true;
  document.querySelectorAll(".gcell.sel").forEach((x) => x.classList.remove("sel"));
}

$("#cal-days").addEventListener("click", (e) => {
  const c = e.target.closest(".gcell");
  if (c) openSheet("day", c.dataset.d);
});
$("#cal-sheet").addEventListener("click", (e) => { if (e.target.closest("[data-close]")) closeSheet(); });
$("#cal-todo-card").addEventListener("click", () => openSheet("todos"));
$("#cal-fab").addEventListener("click", () => {
  const tk = todayKey(), inMonth = +tk.slice(0, 4) === cal.y && +tk.slice(5, 7) === cal.m;
  openSheet("day", inMonth ? tk : `${cal.y}-${pad2(cal.m)}-01`);
  setTimeout(() => $("#add-title").focus(), 200);
});
$("#cal-today").addEventListener("click", () => { const k = todayKey(); cal.y = +k.slice(0, 4); cal.m = +k.slice(5, 7); loadToday(); });
$("#cal-prev").addEventListener("click", () => { cal.m--; if (cal.m < 1) { cal.m = 12; cal.y--; } loadToday(); });
$("#cal-next").addEventListener("click", () => { cal.m++; if (cal.m > 12) { cal.m = 1; cal.y++; } loadToday(); });
$("#add-kind").addEventListener("click", (e) => { const b = e.target.closest("[data-kind]"); if (b) setKind(b.dataset.kind); });
// swipe the sheet down to close it
(() => {
  const sheet = $("#cal-sheet .daysheet");
  let y0 = null;
  sheet.addEventListener("touchstart", (e) => { y0 = sheet.scrollTop <= 0 ? e.touches[0].clientY : null; }, { passive: true });
  sheet.addEventListener("touchmove", (e) => {
    if (y0 === null) return;
    const dy = e.touches[0].clientY - y0;
    if (dy > 0) sheet.style.transform = `translateY(${dy}px)`;
  }, { passive: true });
  sheet.addEventListener("touchend", (e) => {
    if (y0 === null) return;
    const dy = e.changedTouches[0].clientY - y0;
    sheet.style.transform = ""; y0 = null;
    if (dy > 90) closeSheet();
  });
})();
window.addEventListener("resize", () => { if (currentPage === "today" && !document.body.classList.contains("typing")) loadToday(); });

$("#sheet-add").addEventListener("submit", async (e) => {
  e.preventDefault();
  const title = $("#add-title").value.trim(), date = $("#add-date").value, time = $("#add-time").value;
  if (!title) return;
  try {
    if (cal.kind === "event") {
      if (!date) { $("#add-date").focus(); return; }
      await api("/api/events", { method: "POST", body: { title, start: time ? `${date}T${time}` : date,
        rrule: $("#add-repeat").value || null } });
    } else {
      await api("/api/todos", { method: "POST", body: { title, due: date ? (time ? `${date}T${time}` : date) : null } });
    }
    $("#add-title").value = "";
    loadToday();
  } catch (err) { alert(err.message); }
});

document.addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.todo) { await api(`/api/todos/${b.dataset.todo}`, { method: "PUT", body: { done: true } }); loadToday(); }
  if (b.dataset.undo) { await api(`/api/todos/${b.dataset.undo}`, { method: "PUT", body: { done: false } }); loadToday(); }
  if (b.dataset.delTodo) { await api(`/api/todos/${b.dataset.delTodo}`, { method: "DELETE" }); loadToday(); }
  if (b.dataset.delEvent && confirm(t("confirm_delete_event"))) { await api(`/api/events/${b.dataset.delEvent}`, { method: "DELETE" }); loadToday(); }
});

// ---------------------------------------------------------------- memory
async function loadMemory() {
  const data = await api("/api/memory");
  const p = data.pending;
  $("#mem-sub").textContent = t("n_remembered", { n: data.memories.length });
  $("#pending").innerHTML = p.length ? p.map(candCard).join("") : `<p class="muted small">${t("nothing_waiting")}</p>`;
  const row = (m) => `<li data-mem="${m.id}">
      <span class="mem-text">${esc(m.content)}</span>
      <span class="tag">${t("cat_" + m.category)}</span>
      <button class="icon-btn" data-mem-edit="${m.id}" aria-label="${t("edit")}">✎</button>
      <button class="icon-btn" data-mem-del="${m.id}" aria-label="${t("forget")}">✕</button></li>`;
  const always = data.memories.filter((m) => m.kind === "always");
  const recall = data.memories.filter((m) => m.kind === "recall");
  $("#mem-always").innerHTML = always.map(row).join("") || `<li class="empty">${t("nothing_yet")}</li>`;
  $("#mem-recall").innerHTML = recall.map(row).join("") || `<li class="empty">${t("nothing_yet")}</li>`;
  const s = data.stats;
  $("#mem-stats").textContent = t("mem_stats", { a: s.accepted, b: s.accepted + s.rejected,
    p: s.acceptance_rate != null ? ` (${Math.round(s.acceptance_rate * 100)}%)` : "", e: s.embedder });
  refreshState();
}

function candCard(c) {
  const target = c.target ? `<div class="meta">${t("updates", { x: esc(c.target.content) })}</div>` : "";
  return `<div class="cand" data-cand="${c.id}">
    ${target}<textarea rows="${c.content.length > 44 ? 2 : 1}">${esc(c.content)}</textarea>
    <div class="meta">${esc(c.reason || "")}</div>
    <div class="actions">
      <span class="seg" data-kind="${c.kind}">
        <button type="button" class="${c.kind === "recall" ? "on" : ""}" data-k="recall">${t("when_relevant")}</button>
        <button type="button" class="${c.kind === "always" ? "on" : ""}" data-k="always">${t("always")}</button></span>
    </div>
    <div class="actions buttons">
      <button class="drop" data-reject="${c.id}">${t("skip")}</button>
      <button class="keep" data-accept="${c.id}">${t("keep")}</button>
    </div></div>`;
}

$("#page-memory").addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.k) {
    const seg = b.parentElement;
    seg.dataset.kind = b.dataset.k;
    seg.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
    return;
  }
  const card = b.closest(".cand");
  if (b.dataset.accept || b.dataset.reject) {
    const accept = !!b.dataset.accept;
    const edits = accept ? { content: $("textarea", card).value, kind: $(".seg", card).dataset.kind } : null;
    await api(`/api/memory/candidates/${card.dataset.cand}`, { method: "POST", body: { accept, edits } });
    loadMemory();
  }
  if (b.dataset.memDel && confirm(t("forget_confirm"))) { await api(`/api/memory/${b.dataset.memDel}`, { method: "DELETE" }); loadMemory(); }
  if (b.dataset.memEdit) {
    const span = $(".mem-text", b.closest("li"));
    if (span.isContentEditable) {
      await api(`/api/memory/${b.dataset.memEdit}`, { method: "PUT", body: { content: span.textContent } });
      loadMemory();
    } else {
      span.contentEditable = "true"; span.focus(); b.textContent = "✓";
    }
  }
  if (b.id === "summarize-btn") {
    b.disabled = true; b.textContent = t("organizing");
    try {
      const r = await api("/api/memory/summarize", { method: "POST" });
      b.textContent = r.ran ? t("n_new", { n: r.proposed }) : (r.reason === "review queue is full" ? t("queue_full") : t("nothing_new"));
    } catch (err) { b.textContent = t("failed"); }
    setTimeout(() => { b.disabled = false; b.textContent = t("organize_now"); }, 2000);
    loadMemory();
  }
});

$("#mem-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const content = $("#mem-content").value.trim();
  if (!content) return;
  await api("/api/memory", { method: "POST", body: { content, kind: $("#mem-kind").value } });
  $("#mem-content").value = "";
  loadMemory();
});

// ---------------------------------------------------------------- settings
function fillPickers(s) {
  const form = $("#settings-form");
  // language
  $("#lang-pick").innerHTML = Object.entries(STATE.languages || { en: "English" })
    .map(([code, name]) => `<option value="${code}">${esc(name)}</option>`).join("");
  $("#lang-pick").value = s.language || LANG;
  // time zone: "EST — Eastern (New York)"; the stored value is the IANA id
  const zones = STATE.timezones || [];
  const label = (z) => (LANG === "zh" ? z.label_zh : z.label_en);
  let opts = zones.map((z) => `<option value="${esc(z.id)}">${esc(label(z))}</option>`);
  if (s.timezone && !zones.some((z) => z.id === s.timezone)) {
    opts.unshift(`<option value="${esc(s.timezone)}">${esc(t("tz_device", { tz: s.timezone }))}</option>`);
  }
  $("#tz-pick").innerHTML = opts.join("");
  $("#tz-pick").value = s.timezone;
  // models
  const presets = STATE.model_presets || [];
  document.querySelectorAll(".model-pick").forEach((sel) => {
    const inp = form.elements[sel.dataset.for];
    const price = (p) => I18N[LANG]?.["price_" + p.id] || p.price;
    sel.innerHTML = presets.map((p) => `<option value="${esc(p.id)}">${esc(p.label)} — ${esc(price(p))}</option>`).join("") +
      `<option value="__other">${t("other_model")}</option>`;
    const known = presets.some((p) => p.id === inp.value);
    sel.value = known ? inp.value : "__other";
    inp.hidden = known;
    sel.onchange = () => {
      inp.hidden = sel.value !== "__other";
      if (sel.value !== "__other") inp.value = sel.value; else { inp.value = ""; inp.focus(); }
    };
  });
  $("#model-note").textContent = t("price_note", { notes: presets.map((p) => t("note_" + p.id)).join(" ") + " " });
}

function renderCalCard(s) {
  const g = STATE.calendars?.google || {}, ap = STATE.calendars?.apple || {};
  $("#g-state").textContent = g.configured ? `· ${t("connected")}` : `· ${t("not_connected")}`;
  $("#a-state").textContent = ap.configured ? `· ${t("connected")}` : `· ${t("not_connected")}`;
  $("#cal-status").textContent = t("cal_status", { g: g.configured ? g.status : t("not_connected"),
                                                   a: ap.configured ? ap.status : t("not_connected") });
  const f = $("#cal-form");
  for (const k of ["google_ics_urls", "icloud_user", "icloud_app_password"]) f.elements[k].value = s[k] || "";
}
$("#cal-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target).entries());
  try {
    const s = await api("/api/settings", { method: "PUT", body });
    await api("/api/calendars/sync", { method: "POST" }).catch(() => {});
    await refreshState();
    renderCalCard(s);
  } catch (err) { alert(err.message); }
});
async function showSubscribe(rotate = false) {
  const where = `host=${encodeURIComponent(location.host)}&https=${location.protocol === "https:" ? 1 : 0}`;
  const r = await api(`/api/calendar/subscribe?${where}`, { method: rotate ? "POST" : "GET" });
  $("#sub-qr").innerHTML = r.qr_svg;            // generated by our own server, not user content
  $("#sub-link").href = r.webcal;
  $("#sub-box").hidden = false;
  $("#sub-btn").hidden = true;
}
$("#sub-btn").addEventListener("click", () => showSubscribe());
$("#sub-rotate").addEventListener("click", () => { if (confirm(t("sub_rotate_confirm"))) showSubscribe(true); });

$("#sync-btn").addEventListener("click", async (e) => {
  const b = e.currentTarget;
  b.disabled = true; b.textContent = t("syncing");
  try { await api("/api/calendars/sync", { method: "POST" }); } finally {
    b.disabled = false; b.textContent = t("sync_now");
    await refreshState(); loadSettings();
  }
});

// ---- check-ins, reminders, notifications
function fillPro(s) {
  const f = $("#pro-form");
  f.elements.reminders.checked = s.reminders === "1";
  f.elements.proactive.checked = s.proactive === "1";
  for (const k of ["proactive_max", "quiet_start", "quiet_end"]) f.elements[k].value = s[k];
  const model = (STATE.model_presets || []).find((m) => m.id === s.chat_model);
  $("#pro-label").textContent = t("pro_label", { name: STATE.assistant_name });
  $("#pro-hint").textContent = t("pro_hint", { model: model ? model.label : s.chat_model.split("/").pop() });
}
$("#pro-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target.elements;
  try {
    await api("/api/settings", { method: "PUT", body: { reminders: f.reminders.checked ? "1" : "0",
      proactive: f.proactive.checked ? "1" : "0", proactive_max: f.proactive_max.value,
      quiet_start: f.quiet_start.value, quiet_end: f.quiet_end.value } });
    $("#pro-saved").textContent = t("saved");
  } catch (err) { $("#pro-saved").textContent = err.message; }
  setTimeout(() => ($("#pro-saved").textContent = ""), 1800);
  refreshState();
});

const b64ToBytes = (b64) => Uint8Array.from(atob(b64.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((b64.length + 3) % 4)), (c) => c.charCodeAt(0));
let pushKey = null;
async function swReg() {
  if (!("serviceWorker" in navigator) || !window.isSecureContext) return null;
  return navigator.serviceWorker.register("/sw.js");
}
async function renderNotif() {
  const st = $("#notif-status"), btn = $("#notif-btn"), test = $("#notif-test");
  btn.hidden = true; test.hidden = true;
  const standalone = matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent);
  if (!window.isSecureContext) { st.textContent = t("notif_need_https"); return; }
  if (!("PushManager" in window) || !("Notification" in window)) {
    st.textContent = t(ios && !standalone ? "notif_need_home" : "notif_unsupported"); return;
  }
  const info = await api("/api/push");
  if (!info.available) { st.textContent = t("notif_no_lib"); return; }
  pushKey = info.public_key;
  const reg = await swReg();
  const sub = await reg.pushManager.getSubscription();
  if (Notification.permission === "denied") { st.textContent = t("notif_denied"); return; }
  btn.hidden = false;
  if (sub && Notification.permission === "granted") {
    st.textContent = t("notif_on", { n: info.devices }); btn.textContent = t("notif_disable"); btn.dataset.on = "1"; test.hidden = false;
  } else {
    st.textContent = t("notif_off"); btn.textContent = t("notif_enable"); btn.dataset.on = "";
  }
}
$("#notif-btn").addEventListener("click", async () => {
  const btn = $("#notif-btn");
  try {
    if (btn.dataset.on) {
      const sub = await (await swReg()).pushManager.getSubscription();
      if (sub) { await api("/api/push/unsubscribe", { method: "POST", body: { endpoint: sub.endpoint } }); await sub.unsubscribe(); }
    } else {
      // iPhone only shows the permission prompt straight from a tap, so ask before anything else.
      const perm = await Notification.requestPermission();
      if (perm !== "granted") { renderNotif(); return; }
      const reg = await swReg();
      await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(pushKey) });
      await api("/api/push/subscribe", { method: "POST", body: sub.toJSON() });
    }
  } catch (err) { alert(t("notif_failed") + " " + err.message); }
  renderNotif();
});
$("#notif-test").addEventListener("click", async () => {
  try {
    const r = await api("/api/push/test", { method: "POST" });
    $("#notif-status").textContent = r.sent ? t("notif_test_sent") : t("notif_test_none", { last: r.last || "—" });
  } catch (err) { $("#notif-status").textContent = err.message; }
});

async function loadSettings() {
  const s = await api("/api/settings");
  renderCalCard(s);
  fillPro(s);
  renderNotif().catch((err) => ($("#notif-status").textContent = err.message));
  const form = $("#settings-form");
  for (const [k, v] of Object.entries(s)) if (form.elements[k] && form.elements[k].tagName === "INPUT") form.elements[k].value = v;
  fillPickers(s);
  const { last_7_days: rows } = await api("/api/usage");
  $("#usage").innerHTML = rows.length ? `<table class="usage"><tr><th>${t("usage_job")}</th><th>${t("usage_model")}</th>
      <th>${t("usage_calls")}</th><th>${t("usage_cost")}</th><th>${t("usage_avg")}</th></tr>` +
    rows.map((r) => `<tr><td>${esc(r.purpose)}</td><td>${esc((r.model || "").split("/").pop())}</td><td>${r.calls}</td>
      <td>${r.cost_usd != null ? "$" + r.cost_usd : "—"}</td><td>${r.avg_latency_ms != null ? (r.avg_latency_ms / 1000).toFixed(1) + "s" : "—"}</td></tr>`).join("") + "</table>"
    : `<p class="muted">${t("no_calls")}</p>`;
}

// switching language takes effect right away
$("#lang-pick").addEventListener("change", async (e) => {
  await api("/api/settings", { method: "PUT", body: { language: e.target.value } });
  await refreshState();
  loadSettings();
  loadMessages();
});

$("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target).entries());
  try {
    await api("/api/settings", { method: "PUT", body });
    $("#settings-saved").textContent = t("saved");
  } catch (err) { $("#settings-saved").textContent = err.message; }
  setTimeout(() => ($("#settings-saved").textContent = ""), 1500);
  await refreshState();
});

// ---------------------------------------------------------------- start
swReg()?.catch(() => {});
(async () => {
  await refreshState();
  if (!STATE.settings.language) {
    // First run: pick language and time zone from this device.
    const first = { language: detectLanguage() };
    const deviceTz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (deviceTz) first.timezone = deviceTz;
    await api("/api/settings", { method: "PUT", body: first }).catch(() =>
      api("/api/settings", { method: "PUT", body: { language: first.language } }));
    await refreshState();
  }
  await loadMessages();
})();
