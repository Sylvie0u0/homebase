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
const loaders = { today: loadToday, memory: loadMemory, tools: loadTools, settings: loadSettings };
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
  applyAccent(STATE.settings.accent);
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
  search_memory: "🔎", remember: "🧠", update_pantry: "🧊", add_to_shopping_list: "🛒" };
function toolCard(name, result) {
  if ((name === "set_alarm" || name === "start_timer") && result?.ok && result.alarm) {
    box.appendChild(alarmCard(ALARMS[result.alarm.id] || result.alarm));
    return;
  }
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
  else if (m.content) bubble(m.role, m.content, m.call_id ? "on-call" : "");
}

let lastMsgId = 0;
async function loadMessages() {
  await loadAlarms().catch(() => {});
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
  const form = $("#model-form");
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
  document.querySelector('[name="reminders"]').checked = s.reminders === "1";
  const f = $("#pro-form");
  f.elements.proactive.checked = s.proactive === "1";
  for (const k of ["proactive_max", "quiet_start", "quiet_end"]) f.elements[k].value = s[k];
  const model = (STATE.model_presets || []).find((m) => m.id === s.chat_model);
  $("#pro-label").textContent = t("pro_label", { name: STATE.assistant_name });
  $("#pro-hint").textContent = t("pro_hint", { model: model ? model.label : s.chat_model.split("/").pop() });
}
// on/off switches save as soon as they're tapped
document.querySelectorAll("[data-autosave]").forEach((box) => box.addEventListener("change", async () => {
  try {
    const s = await api("/api/settings", { method: "PUT", body: { [box.name]: box.checked ? "1" : "0" } });
    paintSummaries(s);
    refreshState();
  } catch (err) { box.checked = !box.checked; alert(err.message); }
}));
$("#pro-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target.elements;
  await saveSettings(e.target, { proactive_max: f.proactive_max.value, quiet_start: f.quiet_start.value,
                                 quiet_end: f.quiet_end.value });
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
    SUM.notif = true; paintSummaries();
  } else {
    st.textContent = t("notif_off"); btn.textContent = t("notif_enable"); btn.dataset.on = "";
    SUM.notif = false; paintSummaries();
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
  renderVoice(s).catch(() => {});
  renderNotif().catch((err) => ($("#notif-status").textContent = err.message));
  for (const form of [$("#settings-form"), $("#model-form")]) {
    for (const [k, v] of Object.entries(s)) if (form.elements[k] && form.elements[k].tagName === "INPUT") form.elements[k].value = v;
  }
  fillPickers(s);
  renderLook(s);
  paintSummaries(s);
  const { last_7_days: rows } = await api("/api/usage");
  SUM.cost7 = rows.reduce((n, r) => n + (r.cost_usd || 0), 0);
  paintSummaries();
  $("#usage").innerHTML = rows.length ? `<table class="usage"><tr><th>${t("usage_job")}</th><th>${t("usage_model")}</th>
      <th>${t("usage_calls")}</th><th>${t("usage_cost")}</th><th>${t("usage_avg")}</th></tr>` +
    rows.map((r) => `<tr><td>${esc(r.purpose)}</td><td>${esc((r.model || "").split("/").pop())}</td><td>${r.calls}</td>
      <td>${r.cost_usd != null ? "$" + r.cost_usd : "—"}</td><td>${r.avg_latency_ms != null ? (r.avg_latency_ms / 1000).toFixed(1) + "s" : "—"}</td></tr>`).join("") + "</table>"
    : `<p class="muted">${t("no_calls")}</p>`;
  renderStats().catch(() => {});
}

async function renderStats() {
  const s = await api("/api/stats?days=30");
  const pct = (x) => (x == null ? "—" : `${Math.round(x * 100)}%`);
  const sec = (ms) => (ms == null ? "—" : `${(ms / 1000).toFixed(1)}s`);
  const usd = (x) => (x == null ? "—" : `$${x < 0.1 ? x.toFixed(4) : x.toFixed(2)}`);
  const m = s.memory, c = s.checkins, f = s.first_token_ms, co = s.cost;
  $("#my-stats").innerHTML = [
    t("st_use", { days: s.active_days, msgs: s.messages }),
    t("st_mem", { rate: pct(m.acceptance_rate), kept: m.accepted, skipped: m.rejected }),
    t("st_pro", { rate: pct(c.reply_rate), sent: c.sent, answered: c.answered, quiet: c.sent_in_quiet_hours }),
    t("st_speed", { median: sec(f.median), p90: sec(f.p90) }),
    t("st_cost", { total: usd(co.total), turn: usd(co.per_turn), month: usd(co.per_month_projected) }),
  ].map((x) => `<li>${esc(x)}</li>`).join("");
}

// switching language takes effect right away
$("#lang-pick").addEventListener("change", async (e) => {
  await api("/api/settings", { method: "PUT", body: { language: e.target.value } });
  await refreshState();
  loadSettings();
  loadMessages();
});

async function saveSettings(form, body) {
  const msg = form.querySelector(".saved-msg");
  try {
    const s = await api("/api/settings", { method: "PUT", body: body || Object.fromEntries(new FormData(form).entries()) });
    msg.textContent = t("saved");
    paintSummaries(s);
  } catch (err) { msg.textContent = err.message; }
  setTimeout(() => (msg.textContent = ""), 1600);
  await refreshState();
}
for (const id of ["#settings-form", "#model-form"]) {
  $(id).addEventListener("submit", (e) => { e.preventDefault(); saveSettings(e.target); });
}

// ---- the section list: one open at a time, each row shows where things stand
const SUM = { s: null, notif: null, cost7: null, voice: null };
document.querySelectorAll("details.sec").forEach((d) => d.addEventListener("toggle", () => {
  if (d.open) document.querySelectorAll("details.sec[open]").forEach((o) => { if (o !== d) o.open = false; });
}));
function paintSummaries(s) {
  if (s) SUM.s = s;
  s = SUM.s;
  if (!s) return;
  const on = (v) => t(v ? "on" : "off");
  const tz = (STATE.timezones || []).find((z) => z.id === s.timezone);
  $("#sec-me-title").textContent = t("sec_me", { name: s.assistant_name || "Homi" });
  $("#st-me").textContent = [STATE.languages?.[s.language] || s.language, tz ? (LANG === "zh" ? tz.label_zh : tz.label_en).split(" —")[0] : s.timezone]
    .filter(Boolean).join(" · ");
  $("#st-remind").textContent = on(s.reminders === "1") + (SUM.notif == null ? "" : " · " + t(SUM.notif ? "notif_short_on" : "notif_short_off"));
  $("#st-pro").textContent = s.proactive === "1" ? `${t("on")} · ${t("per_day", { n: s.proactive_max })}` : t("off");
  const g = STATE.calendars?.google?.configured, a = STATE.calendars?.apple?.configured;
  $("#st-cal").textContent = `Google ${g ? "✓" : "—"} · Apple ${a ? "✓" : "—"}`;
  if (SUM.voice) $("#st-voice").textContent = SUM.voice;
  $("#st-look").innerHTML = `<i class="st-dot" style="background:${esc(accentHex(s.accent))}"></i>` +
    esc(ACCENTS[s.accent] ? t("ac_" + s.accent) : t("ac_custom"));
  const m = (STATE.model_presets || []).find((p) => p.id === s.chat_model);
  $("#st-model").textContent = m ? m.label.replace(/^Claude /, "") : (s.chat_model || "").split("/").pop();
  if (SUM.cost7 != null) $("#st-usage").textContent = t("cost_7d", { cost: SUM.cost7 === 0 ? "$0" : `$${SUM.cost7 < 0.1 ? SUM.cost7.toFixed(3) : SUM.cost7.toFixed(2)}` });
}

// ---------------------------------------------------------------- voice call
// Listen → (Whisper on the computer | the browser's own recognition | typing) → spoken reply, sentence by sentence.
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
let C = null;                                   // the call in progress
const callEl = $("#call");

function callState(key) { if (C) { C.state = key; $("#call-state").textContent = t(`call_${key}`); callEl.dataset.state = key; } }
function callLine(who, text) {
  const el = document.createElement("div");
  el.className = `call-line ${who}`;
  el.textContent = text;
  $("#call-log").appendChild(el);
  $("#call-log").scrollTop = 1e9;
  return el;
}
async function readSSE(res, onEvent) {
  const reader = res.body.getReader(), decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const line = buf.slice(0, i).trim();
      buf = buf.slice(i + 2);
      if (line.startsWith("data:")) onEvent(JSON.parse(line.slice(5)));
    }
  }
}

$("#call-btn").addEventListener("click", startCall);
async function startCall() {
  if (C) return;
  // Unlock audio on iPhone: it only plays sound that starts from a tap, so prime both outputs now.
  const player = new Audio();
  player.playsInline = true;
  player.src = URL.createObjectURL(toWav([new Float32Array(1600)], 16000));      // 0.1 s of silence
  player.play().catch(() => {});
  if (window.speechSynthesis) speechSynthesis.speak(Object.assign(new SpeechSynthesisUtterance(" "), { volume: 0 }));

  const st = await api("/api/call");
  const micOK = !!(navigator.mediaDevices?.getUserMedia && window.isSecureContext);
  const mode = st.stt && micOK ? "whisper" : SR ? "browser" : "type";
  callEl.hidden = false;
  document.body.classList.add("in-call");
  $("#call-log").innerHTML = "";
  $("#call-name").textContent = STATE.assistant_name;
  $("#call-avatar").textContent = (STATE.assistant_name || "H").slice(0, 1).toUpperCase();
  $("#call-mode").textContent = t(`call_in_${mode}`) + (st.tts === "elevenlabs" ? " · ElevenLabs" : "");
  $("#call-type").hidden = mode !== "type";
  $("#call-mute").hidden = mode === "type";
  C = { mode, player, queue: [], speaking: false, busy: false, muted: false, heard: -1, current: null,
        silence: st.silence || 1.2, started: Date.now(), ended: false };
  callState("connecting");
  C.timer = setInterval(() => {
    const s = Math.floor((Date.now() - C.started) / 1000);
    $("#call-timer").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }, 1000);
  try {
    const r = await api("/api/call/start", { method: "POST" });
    C.id = r.id;
    if (mode === "whisper") await startMic();
    if (mode === "browser") setupRecognition();
    enqueue(r.hello);
  } catch (err) {
    callLine("err", err.message);
    callState("error");
  }
}

// ---- speaking
function enqueue(item) {
  item.line = callLine("them", item.text);
  if (item.audio) item.blob = fetch(item.audio).then((r) => (r.ok ? r.blob() : null)).catch(() => null);   // start fetching now
  C.queue.push(item);
  if (!C.speaking) playNext();
}
async function playNext() {
  if (!C || C.ended) return;
  const item = C.queue.shift();
  if (!item) { C.speaking = false; if (!C.busy) listen(); return; }
  C.speaking = true;
  C.current = item;
  callState("speaking");
  item.line.classList.add("now");
  const done = () => { item.line.classList.remove("now"); if (C && C.current === item) { C.heard = item.seq; C.current = null; playNext(); } };
  const blob = item.blob ? await item.blob : null;
  if (!C || C.current !== item) return;                  // hushed while fetching
  if (blob) {
    C.player.src = URL.createObjectURL(blob);
    C.player.onended = done;
    C.player.onerror = () => speak(item.text, done);
    C.player.play().catch(() => speak(item.text, done));
  } else speak(item.text, done);
}
function speak(text, done) {
  if (!window.speechSynthesis) { setTimeout(done, 300); return; }
  const zh = /[\u4e00-\u9fff]/.test(text);
  const u = new SpeechSynthesisUtterance(text);
  u.lang = zh ? "zh-CN" : "en-US";
  u.rate = 1.02;
  let finished = false;
  const fin = () => { if (!finished) { finished = true; done(); } };
  u.onend = fin; u.onerror = fin;
  speechSynthesis.speak(u);
  // Some browsers never fire "end". After a generous estimate, move on once the phone has gone quiet.
  const est = 1500 + (zh ? text.length * 280 : text.split(/\s+/).length * 450);
  const check = () => { if (finished) return; if (speechSynthesis.speaking) setTimeout(check, 300); else fin(); };
  setTimeout(check, est);
}
function stopSpeaking() {
  C.queue = [];
  C.current = null;
  C.player.pause();
  C.player.onended = null;
  window.speechSynthesis?.cancel();
  C.speaking = false;
  $("#call-log").querySelectorAll(".now").forEach((el) => el.classList.remove("now"));
}
$("#call-hush").addEventListener("click", () => {
  if (!C?.id) return;
  const heardNow = C.current ? C.current.seq : C.heard;    // what they've started to hear counts as heard
  stopSpeaking();
  fetch(`/api/call/${C.id}/hush`, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ heard: heardNow }) });
  if (!C.busy) listen();
});

// ---- a turn
async function sendTurn(body, isAudio) {
  if (!C || C.ended) return;
  C.busy = true;
  callState("thinking");
  try {
    const res = await fetch(`/api/call/${C.id}/${isAudio ? "hear" : "say"}`, isAudio
      ? { method: "POST", headers: { "Content-Type": "audio/wav" }, body }
      : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: body }) });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || res.statusText);
    if ((res.headers.get("content-type") || "").includes("application/json")) {   // only silence / noise
      C.busy = false; listen(); return;
    }
    if (!isAudio) callLine("me", body);
    await readSSE(res, (ev) => {
      if (!C || C.ended) return;
      if (ev.type === "heard" && isAudio) callLine("me", ev.text);
      else if (ev.type === "say") enqueue(ev);
      else if (ev.type === "tool") callLine("tool", `${TOOL_ICON[ev.name] || "🔧"} ${ev.result?.message || ev.name}`);
      else if (ev.type === "error") callLine("err", ev.message);
    });
  } catch (err) {
    callLine("err", err.message);
  }
  if (!C) return;
  C.busy = false;
  if (!C.speaking) listen();
}

function listen() {
  if (!C || C.ended || C.busy || C.speaking) return;
  callState(C.muted ? "muted" : C.mode === "type" ? "typing" : "listening");
  if (C.mode === "browser" && !C.muted) { try { C.rec.start(); } catch { /* already listening */ } }
}

// ---- microphone → WAV for Whisper on the computer
async function startMic() {
  C.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  const ctx = new (window.AudioContext || window.webkitAudioContext)();
  const src = ctx.createMediaStreamSource(C.stream);
  const proc = ctx.createScriptProcessor(4096, 1, 1);
  const frameSec = 4096 / ctx.sampleRate;
  let floor = 0.01, talking = false, loudFrames = 0, quietSec = 0, chunks = [], pre = [];
  proc.onaudioprocess = (e) => {
    if (!C || C.ended) return;
    const data = new Float32Array(e.inputBuffer.getChannelData(0));
    let sum = 0;
    for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
    const rms = Math.sqrt(sum / data.length);
    const listening = C.state === "listening";
    if (!listening) { talking = false; chunks = []; pre = []; loudFrames = 0; return; }   // not while it talks
    const thr = Math.max(0.015, floor * 3);
    if (!talking) {
      floor = 0.95 * floor + 0.05 * Math.min(rms, 0.05);   // learn the room's noise level
      pre.push(data); if (pre.length > 4) pre.shift();     // keep the start of the first word
      loudFrames = rms > thr ? loudFrames + 1 : 0;
      if (loudFrames >= 2) { talking = true; chunks = pre.slice(); quietSec = 0; }
      return;
    }
    chunks.push(data);
    quietSec = rms > thr ? 0 : quietSec + frameSec;
    const total = chunks.length * frameSec;
    if (quietSec >= C.silence || total > 25) {
      talking = false; loudFrames = 0; pre = [];
      const wav = toWav(chunks, ctx.sampleRate);
      chunks = [];
      sendTurn(wav, true);
    }
  };
  src.connect(proc);
  proc.connect(ctx.destination);
  C.audio = { ctx, src, proc };
}
function toWav(chunks, rate) {
  const len = chunks.reduce((n, c) => n + c.length, 0), all = new Float32Array(len);
  let o = 0;
  for (const c of chunks) { all.set(c, o); o += c.length; }
  const step = rate / 16000, n = Math.floor(len / step), pcm = new Int16Array(n);
  for (let i = 0; i < n; i++) { const v = Math.max(-1, Math.min(1, all[Math.floor(i * step)])); pcm[i] = v * 32767; }
  const buf = new ArrayBuffer(44 + pcm.length * 2), v = new DataView(buf);
  const str = (p, s) => [...s].forEach((ch, i) => v.setUint8(p + i, ch.charCodeAt(0)));
  str(0, "RIFF"); v.setUint32(4, 36 + pcm.length * 2, true); str(8, "WAVE"); str(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, 16000, true);
  v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, "data");
  v.setUint32(40, pcm.length * 2, true);
  new Int16Array(buf, 44).set(pcm);
  return new Blob([buf], { type: "audio/wav" });
}

// ---- the browser's own speech recognition (no Whisper installed)
function setupRecognition() {
  C.rec = new SR();
  C.rec.lang = STATE.language === "zh" ? "zh-CN" : "en-US";
  C.rec.interimResults = false;
  C.rec.continuous = false;
  C.rec.onresult = (e) => { const text = e.results[0][0].transcript.trim(); if (text) sendTurn(text, false); };
  C.rec.onend = () => setTimeout(() => { if (C && C.state === "listening" && !C.busy && !C.speaking) listen(); }, 250);
}

// ---- buttons
$("#call-mute").addEventListener("click", () => {
  if (!C) return;
  C.muted = !C.muted;
  $("#call-mute").classList.toggle("on", C.muted);
  $("#call-mute span").textContent = C.muted ? "🔇" : "🎙️";
  if (C.muted) { try { C.rec?.abort(); } catch { /* */ } }
  if (!C.busy && !C.speaking) listen();
});
$("#call-kbd").addEventListener("click", () => {
  $("#call-type").hidden = !$("#call-type").hidden;
  if (!$("#call-type").hidden) $("#call-text").focus();
});
$("#call-type").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = $("#call-text").value.trim();
  if (!text || !C) return;
  $("#call-text").value = "";
  if (C.speaking) $("#call-hush").click();
  sendTurn(text, false);
});
$("#call-hang").addEventListener("click", endCall);
async function endCall() {
  if (!C) return;
  const c = C;
  c.ended = true;
  stopSpeaking();
  clearInterval(c.timer);
  try { c.rec?.abort(); } catch { /* */ }
  c.stream?.getTracks().forEach((tr) => tr.stop());
  c.audio?.ctx.close();
  C = null;
  callEl.hidden = true;
  document.body.classList.remove("in-call");
  if (c.id) await fetch(`/api/call/${c.id}/end`, { method: "POST", keepalive: true }).catch(() => {});
  await loadMessages();
}
window.addEventListener("pagehide", () => { if (C?.id) navigator.sendBeacon(`/api/call/${C.id}/end`); });

// ---- Settings → voice calls
async function renderVoice(s) {
  const st = await api("/api/call");
  const f = $("#voice-form");
  for (const k of ["tts_provider", "elevenlabs_key", "tts_voice", "tts_model", "tts_stability", "tts_similarity", "call_silence"]) {
    if (f.elements[k]) f.elements[k].value = s[k] ?? "";
  }
  $("#eleven-fields").hidden = f.elements.tts_provider.value !== "elevenlabs";
  const ear = st.stt ? t("voice_stt_local", { model: st.stt_model }) : SR ? t("voice_stt_browser") : t("voice_stt_none");
  const mouth = st.tts === "elevenlabs" ? t("voice_tts_eleven", { n: st.tts_month_chars }) : t("voice_tts_browser");
  SUM.voice = `${st.stt ? "Whisper" : SR ? t("stt_short_browser") : "—"} · ${st.tts === "elevenlabs" ? "ElevenLabs" : t("tts_short_browser")}`;
  paintSummaries();
  $("#voice-status").innerHTML = `${esc(ear)}<br>${esc(mouth)}` +
    (window.isSecureContext ? "" : `<br><span class="muted">${esc(t("voice_need_https"))}</span>`);
}
$("#voice-form").elements.tts_provider.addEventListener("change", (e) => { $("#eleven-fields").hidden = e.target.value !== "elevenlabs"; });
$("#voice-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target).entries());
  try {
    const s = await api("/api/settings", { method: "PUT", body });
    $("#voice-saved").textContent = t("saved");
    renderVoice(s);
  } catch (err) { $("#voice-saved").textContent = err.message; }
  setTimeout(() => ($("#voice-saved").textContent = ""), 2000);
});
$("#voice-test").addEventListener("click", async () => {
  const f = $("#voice-form");
  if (f.elements.tts_provider.value !== "elevenlabs") { speak(t("voice_sample"), () => {}); return; }
  const res = await fetch("/api/tts/test", { method: "POST" });
  if (!res.ok) { $("#voice-saved").textContent = (await res.json().catch(() => ({}))).error || res.statusText; return; }
  new Audio(URL.createObjectURL(await res.blob())).play();
});

// ---------------------------------------------------------------- appearance: theme colour
// One base colour → the light and dark shades the stylesheet uses. "sage" is the stylesheet's own green.
const ACCENTS = { sage: "#3f6f5e", teal: "#2b7a78", ocean: "#2f6aa3", indigo: "#5457b0", plum: "#85508a",
  rose: "#b04f68", amber: "#a26a1c", graphite: "#4b5563" };
const accentHex = (v) => ACCENTS[v] || (/^#[0-9a-f]{6}$/i.test(v || "") ? v : ACCENTS.sage);
function hexToHsl(hex) {
  const n = parseInt(hex.slice(1), 16), r = (n >> 16 & 255) / 255, g = (n >> 8 & 255) / 255, b = (n & 255) / 255;
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2, d = mx - mn;
  let h = 0, s = 0;
  if (d) {
    s = d / (1 - Math.abs(2 * l - 1));
    h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
    h = (h * 60 + 360) % 360;
  }
  return [h, s * 100, l * 100];
}
function hslToRgb(h, s, l) {
  s /= 100; l /= 100;
  const k = (n) => (n + h / 30) % 12, a = s * Math.min(l, 1 - l);
  const f = (n) => Math.round(255 * (l - a * Math.max(-1, Math.min(k(n) - 3, 9 - k(n), 1))));
  return [f(0), f(8), f(4)];
}
function accentCss(hex) {
  const [h, s, l] = hexToHsl(hex);
  const hsl = (S, L) => `hsl(${h.toFixed(0)}, ${S.toFixed(0)}%, ${L.toFixed(0)}%)`;
  const base = hsl(s, Math.min(l, 45));                      // dark enough for white text on it
  const glow = hslToRgb(h, Math.min(s, 40), 62).join(", ");
  return `:root { --accent: ${base}; --accent-ink: #fff; --accent-soft: ${hsl(Math.min(s, 45), 92)}; --bubble-me: ${base};
    --accent-base: ${base}; --accent-glow: ${glow}; }
  @media (prefers-color-scheme: dark) { :root { --accent: ${hsl(Math.min(s, 40), 62)}; --accent-ink: ${hsl(Math.min(s, 40), 10)};
    --accent-soft: ${hsl(Math.min(s * .55, 20), 20)}; --bubble-me: ${hsl(Math.min(s, 35), 42)}; } }`;
}
function applyAccent(v) {
  const css = !v || v === "sage" ? "" : accentCss(accentHex(v));
  let st = $("#accent-css");
  if (!st) { st = document.createElement("style"); st.id = "accent-css"; document.head.appendChild(st); }
  st.textContent = css;
  try { css ? localStorage.setItem("hb-accent-css", css) : localStorage.removeItem("hb-accent-css"); } catch { /* */ }
}
function renderLook(s) {
  const cur = s.accent || "sage";
  $("#swatches").innerHTML = Object.entries(ACCENTS).map(([k, hex]) =>
    `<button type="button" class="swatch${k === cur ? " on" : ""}" data-v="${k}"><i style="background:${hex}"></i>${esc(t("ac_" + k))}</button>`).join("");
  $("#own-colour").value = accentHex(cur);
}
async function saveAccent(v) {
  applyAccent(v);
  try {
    const s = await api("/api/settings", { method: "PUT", body: { accent: v } });
    STATE.settings.accent = s.accent;
    renderLook(s);
    paintSummaries(s);
  } catch (err) { alert(err.message); applyAccent(STATE.settings.accent); }
}
$("#swatches").addEventListener("click", (e) => { const b = e.target.closest("[data-v]"); if (b) saveAccent(b.dataset.v); });
$("#own-colour").addEventListener("input", (e) => applyAccent(e.target.value));     // preview while choosing
$("#own-colour").addEventListener("change", (e) => saveAccent(e.target.value));

// ---------------------------------------------------------------- Tools: alarms & timers
// A web page can't set the phone's alarm clock: a card opens an iPhone Shortcut that does (homebase/alarms.py).
let ALARMS = {};
async function loadAlarms() {
  const { alarms } = await api("/api/alarms");
  ALARMS = Object.fromEntries(alarms.map((a) => [a.id, a]));
  return alarms;
}
function alarmText(a) {
  const what = a.kind === "timer" ? `⏱ ${t("alarm_min", { n: a.minutes })}` : `⏰ ${a.at}`;
  return what + (a.label ? ` · ${a.label}` : "");
}
function alarmCard(a) {
  const el = document.createElement("div");
  el.className = "alarm-card" + (a.set_at ? " is-set" : "");
  el.dataset.alarm = a.id;
  el.innerHTML = `<span class="alarm-what">${esc(alarmText(a))}</span>
    <button type="button">${esc(t(a.set_at ? "alarm_is_set" : "alarm_set_btn"))}</button>`;
  el.querySelector("button").addEventListener("click", () => runAlarm(a));
  return el;
}
async function runAlarm(a) {
  try {
    const r = await api(`/api/alarms/${a.id}`, { method: "POST" });
    ALARMS[a.id] = r.alarm;
    document.querySelectorAll(`.alarm-card[data-alarm="${a.id}"]`).forEach((el) => el.replaceWith(alarmCard(r.alarm)));
    paintAlarmState(r.alarms);
  } catch { /* still try the shortcut */ }
  location.href = a.url;
}
function paintAlarmState(list) {
  const today = new Date().toDateString();
  const n = list.filter((a) => new Date(a.created_at).toDateString() === today).length;
  $("#st-alarms").textContent = n ? t("st_alarms", { n }) : "";
}
async function renderAlarms() {
  const list = await loadAlarms();
  const box2 = $("#alarm-list");
  box2.innerHTML = list.length ? "" : `<p class="muted small">${t("alarms_none")}</p>`;
  list.forEach((a) => box2.appendChild(alarmCard(a)));
  paintAlarmState(list);
  const s = STATE.settings;
  $("#alarm-steps").innerHTML = t("alarm_steps", { alarm: esc(s.alarm_shortcut), timer: esc(s.timer_shortcut) });
  const f = $("#shortcut-form");
  f.elements.alarm_shortcut.value = s.alarm_shortcut;
  f.elements.timer_shortcut.value = s.timer_shortcut;
}
{
  const form = $("#alarm-add");
  let kind = "alarm";
  $("#alarm-kind").addEventListener("click", (e) => {
    const b = e.target.closest("[data-v]");
    if (!b) return;
    kind = b.dataset.v;
    $("#alarm-kind").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
    form.elements.at.hidden = kind !== "alarm";
    form.elements.minutes.hidden = kind !== "timer";
  });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = form.elements;
    try {
      await api("/api/alarms", { method: "POST", body: { kind, at: f.at.value, minutes: Number(f.minutes.value), label: f.label.value } });
      f.label.value = "";
      renderAlarms();
    } catch (err) { alert(err.message); }
  });
  $("#shortcut-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await saveSettings(e.target);
    renderAlarms();
  });
}

// ---------------------------------------------------------------- Tools: the fridge
let FRIDGE = null;
const fmtQty = (q) => (Number.isInteger(q) ? String(q) : String(+q.toFixed(2)));
async function fridgeCall(path, body) {
  try {
    FRIDGE = await api(path, body === undefined ? {} : { method: "POST", body });
    renderFridge();
  } catch (err) { alert(err.message); }
}
function renderFridge() {
  const f = FRIDGE;
  if (!f) return;
  const have = f.items.filter((i) => i.qty > 0), out = f.items.filter((i) => i.qty <= 0);
  const openBuy = f.shopping.filter((s) => !s.done);
  $("#st-fridge").textContent = t("st_fridge", { n: have.length, b: openBuy.length });
  // what's in the fridge, by group
  const groups = f.cats.map((c) => [c, have.filter((i) => i.cat === c)]).filter(([, l]) => l.length);
  $("#fridge-have").innerHTML = groups.length ? groups.map(([c, l]) => `<div class="fr-group"><div class="fr-cat">${esc(t("cat_" + c))}</div>` +
    l.map((i) => `<div class="fr-row" data-id="${i.id}" data-name="${esc(i.name)}">
      <button type="button" class="fr-name" data-act="cat">${esc(i.name)}</button>
      <span class="fr-qty"><button type="button" data-act="minus" aria-label="−1">−</button>
        <input type="number" min="0" step="any" inputmode="decimal" value="${fmtQty(i.qty)}" aria-label="${esc(i.name)}">
        <button type="button" data-act="plus" aria-label="+1">+</button></span>
      <span class="fr-unit">${esc(i.unit)}</span></div>`).join("") + "</div>").join("")
    : `<p class="muted small">${t("fridge_empty")}</p>`;
  // ran out
  $("#fridge-out-box").hidden = !out.length;
  $("#fridge-out-title").textContent = t("fridge_out", { n: out.length });
  $("#fridge-out").innerHTML = out.map((i) => `<div class="fr-row out" data-id="${i.id}" data-name="${esc(i.name)}">
      <span class="fr-name">${esc(i.name)}</span>
      <button type="button" class="ghost small" data-act="buy">${t("need_buy")}</button>
      <button type="button" class="ghost small" data-act="plus">+1</button>
      <button type="button" class="ghost small" data-act="del" aria-label="×">×</button></div>`).join("");
  // quick add: the usual things that aren't in the fridge right now
  const haveNames = new Set(have.map((i) => i.name.toLowerCase()));
  $("#fridge-quick").innerHTML = f.presets.filter((p) => !haveNames.has(p.name.toLowerCase()))
    .map((p) => `<button type="button" class="chip" data-name="${esc(p.name)}">${esc(p.name)}</button>`).join("");
  // shopping list
  $("#shop-list").innerHTML = f.shopping.length ? f.shopping.map((s) => `<li class="${s.done ? "done" : ""}" data-id="${s.id}">
      <button type="button" class="check${s.done ? " done" : ""}" data-act="${s.done ? "undo" : "done"}" aria-label="✓"></button>
      <span>${esc(s.name)}${s.qty ? ` <span class="muted">${fmtQty(s.qty)}${s.unit ? " " + esc(s.unit) : ""}</span>` : ""}</span>
      <button type="button" class="x" data-act="delete" aria-label="×">×</button></li>`).join("")
    : `<li class="muted small">${t("shop_empty")}</li>`;
  $("#shop-todo").disabled = !openBuy.length;
}
$("#fridge-have").addEventListener("click", (e) => {
  const b = e.target.closest("[data-act]"), row = e.target.closest(".fr-row");
  if (!b || !row) return;
  const name = row.dataset.name;
  if (b.dataset.act === "plus") fridgeCall("/api/fridge", { name, delta: 1 });
  if (b.dataset.act === "minus") fridgeCall("/api/fridge", { name, delta: -1 });
  if (b.dataset.act === "cat") {                           // tap a name → pick its group
    const sel = document.createElement("select");
    sel.innerHTML = FRIDGE.cats.map((c) => `<option value="${c}">${esc(t("cat_" + c))}</option>`).join("");
    sel.value = FRIDGE.items.find((i) => String(i.id) === row.dataset.id)?.cat || "other";
    sel.className = "fr-cat-pick";
    b.replaceWith(sel);
    sel.focus();
    sel.addEventListener("change", () => fridgeCall("/api/fridge", { name, cat: sel.value }));
    sel.addEventListener("blur", () => setTimeout(renderFridge, 150));
  }
});
$("#fridge-have").addEventListener("change", (e) => {
  const row = e.target.closest(".fr-row");
  if (row && e.target.matches("input")) fridgeCall("/api/fridge", { name: row.dataset.name, qty: Number(e.target.value) || 0 });
});
$("#fridge-out").addEventListener("click", (e) => {
  const b = e.target.closest("[data-act]"), row = e.target.closest(".fr-row");
  if (!b || !row) return;
  if (b.dataset.act === "plus") fridgeCall("/api/fridge", { name: row.dataset.name, delta: 1 });
  if (b.dataset.act === "buy") fridgeCall("/api/fridge/shop", { name: row.dataset.name });
  if (b.dataset.act === "del") api(`/api/fridge/${row.dataset.id}`, { method: "DELETE" }).then((f) => { FRIDGE = f; renderFridge(); });
});
$("#fridge-quick").addEventListener("click", (e) => {
  const b = e.target.closest("[data-name]");
  if (b) fridgeCall("/api/fridge", { name: b.dataset.name, delta: 1 });
});
$("#fridge-add").addEventListener("submit", (e) => {
  e.preventDefault();
  const f = e.target.elements;
  fridgeCall("/api/fridge", { name: f.name.value, delta: Number(f.qty.value) || 1, unit: f.unit.value || undefined })
    .then(() => { f.name.value = ""; f.unit.value = ""; f.qty.value = 1; });
});
$("#shop-add").addEventListener("submit", (e) => {
  e.preventDefault();
  fridgeCall("/api/fridge/shop", { name: e.target.elements.name.value }).then(() => (e.target.elements.name.value = ""));
});
$("#shop-list").addEventListener("click", (e) => {
  const b = e.target.closest("[data-act]"), li = e.target.closest("li[data-id]");
  if (b && li) fridgeCall(`/api/fridge/shop/${li.dataset.id}`, { action: b.dataset.act });
});
$("#shop-todo").addEventListener("click", async () => {
  try {
    const r = await api("/api/fridge/shop/todo", { method: "POST" });
    FRIDGE = r;
    $("#shop-msg").textContent = t("shop_copied");
    setTimeout(() => ($("#shop-msg").textContent = ""), 2000);
  } catch (err) { $("#shop-msg").textContent = err.message; }
});

async function loadTools() {
  const s = await api("/api/settings");
  renderCalCard(s);
  fillPro(s);
  paintSummaries(s);
  renderNotif().catch((err) => ($("#notif-status").textContent = err.message));
  fridgeCall("/api/fridge");
  renderAlarms().catch(() => {});
}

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
