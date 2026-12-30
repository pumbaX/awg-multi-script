"use strict";
// AWG Toolza — Mini App. Всё идёт через API бота (webapp.py, panel.py) с
// подписью Telegram в каждом запросе: страница ничего не хранит, а без
// Telegram сервер ей ничего не отдаст.
// Та же страница — веб-панель (служба awg-web): вход по логину и паролю,
// сессия в cookie, адрес с секретным путём; сервер кладёт window.AWG_WEB.

// Старый движок встроенного браузера — Edge 18 (EdgeHTML) в Telegram Desktop
// для Windows без WebView2: того, чего в нём нет, а панели нужно, — здесь.
// Синтаксис панели — тоже по его силам: без новинок ES2019+ (оператор
// нулевого слияния, catch без переменной, разворот объекта в литерале);
// цвета hsl() — через запятые: hsl(156 80% 58%) он не понимает (пустые кружки).
if (!Array.prototype.flat) {
  Object.defineProperty(Array.prototype, "flat", { configurable: true, writable: true, value: function flat(depth = 1) {
    return depth > 0 ? this.reduce((a, x) => a.concat(Array.isArray(x) ? x.flat(depth - 1) : x), []) : this.slice();
  } });
}
[Element, Document, DocumentFragment].forEach((C) => {
  if (!C.prototype.replaceChildren) C.prototype.replaceChildren = function replaceChildren(...nodes) {
    while (this.lastChild) this.removeChild(this.lastChild);
    this.append(...nodes);
  };
});
if (!Object.fromEntries) Object.fromEntries = (pairs) => { const o = {}; for (const [k, v] of pairs) o[k] = v; return o; };
if (!String.prototype.trimStart) String.prototype.trimStart = function trimStart() { return this.replace(/^\s+/, ""); };
if (window.Blob && !Blob.prototype.text) Blob.prototype.text = function text() { return new Response(this).text(); };
// gap у flex там тоже не работает (у grid — работает): иконки слипались с
// подписями. Зазоры flex-контейнеров — отступами у их детей.
const FLEX_GAP = (() => {
  const d = document.createElement("div");
  d.style.cssText = "display:flex;flex-direction:column;row-gap:1px;position:absolute;visibility:hidden";
  d.append(document.createElement("div"), document.createElement("div"));
  document.body.append(d);
  const ok = d.scrollHeight === 1;
  d.remove();
  return ok && !window.AWG_FORCE_NOGAP;
})();
function gapFix(el) {
  if (!el || el.nodeType !== 1) return;
  const cs = getComputedStyle(el);
  if (!/flex/.test(cs.display)) return;
  const cg = parseFloat(cs.columnGap || cs.gridColumnGap) || 0, rg = parseFloat(cs.rowGap || cs.gridRowGap) || 0;
  if (!cg && !rg) return;
  // Ряд с переносом — отступ справа у всех, кроме последнего: слева он сдвигал
  // перенесённый на новую строку элемент от края
  const col = /column/.test(cs.flexDirection), wrap = !col && cs.flexWrap !== "nowrap";
  const side = col ? "marginTop" : wrap ? "marginRight" : "marginLeft", g = col ? rg : cg;
  const kids = [...el.children].filter((k) => { const ks = getComputedStyle(k);
    return ks.display !== "none" && ks.position !== "absolute" && ks.position !== "fixed"; });
  kids.forEach((k, i) => {
    const ks = getComputedStyle(k), want = g && (wrap ? i < kids.length - 1 : i > 0);
    // Свой отступ (margin-left: auto и т. п.) не трогаем — только нулевой или поставленный здесь
    if (want && (k.dataset.gapm === side || ks[side] === "0px")) { k.style[side] = g + "px"; k.dataset.gapm = side; }
    else if (!want && k.dataset.gapm) { k.style[k.dataset.gapm] = ""; delete k.dataset.gapm; }
    if (wrap && rg && (k.dataset.gapb || ks.marginBottom === "0px")) { k.style.marginBottom = rg + "px"; k.dataset.gapb = "1"; }
  });
}
if (!FLEX_GAP) {
  const run = (n) => { if (n.nodeType !== 1) return; gapFix(n); n.querySelectorAll("*").forEach(gapFix); };
  new MutationObserver((ms) => ms.forEach((m) => { gapFix(m.target); m.addedNodes.forEach(run); }))
    .observe(document.body, { childList: true, subtree: true });
}

const WEB = window.AWG_WEB || null;
const tg = !WEB && window.Telegram && window.Telegram.WebApp;
const BASE = WEB ? WEB.base : "/";
const url = (p) => BASE + String(p).replace(/^\//, "");
const root = document.getElementById("app");
// Веб-панель на широком экране (ПК): таблицы, колонки, окна по центру
const DESK_MQ = window.matchMedia ? matchMedia("(min-width: 1000px)") : null;
const desk = () => !!WEB && !!DESK_MQ && DESK_MQ.matches;
const S = { me: null, version: "", channel: "", update: "", status: null, clients: null, sort: null, view: null, filter: "all", q: "",
  select: null, live: null, listShown: false, listRedraw: null };

// ── Связь с ботом ─────────────────────────────────────────
// bg — фоновый опрос (живая скорость): сессию веб-панели он не продлевает,
// иначе открытый обзор держал бы вход вместо «12 часов без действий»
// ms — сколько ждать ответа: /api/call — таймаут awg2 и ещё 15 с, удаление
// и другие записи — как у awg2 (до 180 с), остальное — минута. Не ответил —
// понятная ошибка, а не вечная «Загрузка…»
// Ждём чуть дольше сервера: по умолчанию он ждёт awg2 до 180 с, отправка в чат — до 300 с
const postWait = (path, body) => (path === "/api/call" ? ((+body.timeout || 120) + 15) * 1000
  : path === "/api/client/del" ? 615e3 : path === "/api/send" ? 315e3 : 195e3);
// Часовой пояс браузера — с каждым /api/me: бот поздравит с Новым годом в 00:01 по времени человека
const ME_BODY = (() => { try { return { tz: Intl.DateTimeFormat().resolvedOptions().timeZone || "" }; } catch (_) { return {}; } })();
// ── Замер скорости (Диагностика → Скорость панели) ─────────
// Каждый запрос: сколько ждали всего и сколько из этого думал awg2 (заголовок
// Server-Timing от бота); каждый экран: сколько до содержимого и до конца.
// Только в памяти страницы, без имён клиентов и адресов
const PERF = { req: [], nav: [], cur: null, each: null };
const perfLabel = (path, body) => (path === "/api/call" && Array.isArray(body.args) ? body.args.slice(0, 2).join(" ") : path.replace(/^\/api\//, ""));
function perfNote(path, body, ms, st) {
  if (/^\/api\/(job\/status|perf)/.test(path)) return;          // опросы задач и сам замер — не в счёт
  const awg = [];
  let bot = 0;
  for (const part of String(st || "").split(",")) {
    const m = /^\s*([\w-]+);dur=([\d.]+)(?:;desc="([^"]*)")?/.exec(part);
    if (!m) continue;
    if (m[1] === "bot") bot = +m[2]; else awg.push([m[3] || m[1], +m[2]]);
  }
  const rec = { what: perfLabel(path, body), ms: Math.round(ms), bot: Math.round(bot), awg };
  PERF.req.unshift(rec); PERF.req.length = Math.min(PERF.req.length, 40);
  if (PERF.cur) { PERF.cur.calls++; PERF.cur.awg = Math.max(PERF.cur.awg, ...awg.map((a) => a[1]), 0); }
}
const CUT_REPLY = "Ответ сервера оборван — действие могло завершиться, проверь результат";
async function post(path, body = {}, bg = false, ms = 0) {
  const t0 = performance.now();
  const headers = WEB ? { "Content-Type": "application/json" }
    : { "Content-Type": "application/json", Authorization: "tma " + (tg ? tg.initData : "") };
  if (bg) headers["X-Awg-Bg"] = "1";
  const wait = ms || postWait(path, body);
  const ac = window.AbortController ? new AbortController() : null;
  const timer = ac ? setTimeout(() => ac.abort(), wait) : 0;
  let r, d, cut = false;
  try {
    r = await fetch(url(path), {
      method: "POST",
      credentials: "same-origin",
      headers,
      body: JSON.stringify(body),
      signal: ac ? ac.signal : undefined,
    });
    // Ответ 200, а тело оборвалось — это не «готово»: итог неизвестен
    d = await r.json().catch(() => { cut = r.ok; return {}; });
    try { perfNote(path, body, performance.now() - t0, r.headers.get("Server-Timing")); } catch (_) { /* замер не мешает работе */ }
  } catch (e) {
    // «Failed to fetch» / «Load failed» — это обрыв связи, так и пишем
    throw new Error(ac && ac.signal.aborted ? `Сервер не ответил за ${Math.round(wait / 1000)} с — действие могло завершиться на сервере`
      : "Нет связи с сервером");
  } finally { clearTimeout(timer); }
  if (ac && ac.signal.aborted) throw new Error(`Сервер не ответил за ${Math.round(wait / 1000)} с — действие могло завершиться на сервере`);
  if (cut) throw new Error(CUT_REPLY);
  if (WEB && r.status === 401 && d.login) { showLogin(); const e = new Error("Нужен вход"); e.login = true; throw e; }
  if (!r.ok || d.ok === false) {
    const e = new Error(d.error || `HTTP ${r.status}`);
    e.log = d.log || "";
    e.rc = d.rc;
    throw e;
  }
  return d;
}
const call = async (...args) => (await post("/api/call", { args })).data;

// Файл: в Mini App — в чат с ботом, в веб-панели — скачиванием
async function download(body) {
  const r = await fetch(url("/api/download"), { method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
    .catch(() => { throw new Error("Нет связи с сервером"); });
  if (!r.ok || (r.headers.get("Content-Type") || "").startsWith("application/json")) {
    const d = await r.json().catch(() => ({}));
    if (r.status === 401 && d.login) { showLogin(); const e = new Error("Нужен вход"); e.login = true; throw e; }
    const e = new Error(d.error || `HTTP ${r.status}`);
    e.log = d.log || "";
    throw e;
  }
  const name = (/filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") || "") || [])[1] || "file";
  const a = h("a", { href: URL.createObjectURL(await r.blob()), download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  return name;
}
async function deliver(body, chatNote) {
  if (WEB) { const name = await download(body); haptic(); toast("⬇️ Скачано: " + name, 3000); return; }
  await post("/api/send", body); haptic(); toast(chatNote, 3000);
}
// Подпись кнопки: в Mini App — «в чат», в веб-панели — «скачать»
const TO = (chat, file) => (WEB ? file : chat);

// ── Мелочи ────────────────────────────────────────────────
function h(tag, props, ...kids) {
  // Кнопка «📦 Установить» получает линейную иконку вместо эмодзи
  if (tag === "button" && typeof kids[0] === "string") kids[0] = withIcon(kids[0]);
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}
const plural = (n, one, few, many) => {
  const a = Math.abs(n) % 100, b = a % 10;
  return b === 1 && a !== 11 ? one : b >= 2 && b <= 4 && (a < 12 || a > 14) ? few : many;
};
function fmtBytes(n) {
  n = Number(n || 0);
  for (const u of ["Б", "КБ", "МБ", "ГБ"]) {
    if (u === "Б" ? n < 1024 : n < 1023.95) return u === "Б" ? `${n} ${u}` : `${n.toFixed(1)} ${u}`;
    n /= 1024;
  }
  return `${n.toFixed(1)} ТБ`;
}
function fmtDur(s) {
  s = Math.max(0, Math.floor(s || 0));
  if (s < 60) return `${s}с`;
  if (s < 3600) return `${Math.floor(s / 60)}м`;
  if (s < 86400) return `${Math.floor(s / 3600)}ч ${Math.floor(s % 3600 / 60)}м`;
  return `${Math.floor(s / 86400)}д ${Math.floor(s % 86400 / 3600)}ч`;
}
const fmtTime = (ts) => new Date(ts * 1000).toLocaleString("ru-RU",
  { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });
function fmtExpire(ts) {
  if (!ts) return "бессрочно";
  const left = ts - Date.now() / 1000;
  return `${fmtTime(ts)} (${left > 0 ? "через " + fmtDur(left) : "истёк"})`;
}
const haptic = (t = "success") => tg && tg.HapticFeedback && tg.HapticFeedback.notificationOccurred(t);
const kv = (k, v) => h("div", { class: "kv" }, h("span", {}, k), h("span", {}, v));

// Трафик по дням (awg2 api traffic daily): столбик — приём и отдача за день.
// Касание или наведение — подпись дня над графиком; без выбора — последний день.
const SVG_NS = "http://www.w3.org/2000/svg";
function svg(tag, attrs, ...kids) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  el.append(...kids);
  return el;
}
const fmtDay = (d) => `${d.slice(8)}.${d.slice(5, 7)}`;

// Периоды графиков трафика (awg2 хранит DAYS_KEEP дней). 3 и 6 месяцев — ровно
// 13 и 26 недель: точка там — неделя, в один день из 180 пальцем не попасть
const TRAF_DAYS = [[7, "7 дн."], [14, "14 дн."], [30, "30 дн."], [91, "3 мес."], [182, "6 мес."]];
const trafDays = (key, def) => { const n = Number(pref(key, def)); return TRAF_DAYS.some(([d]) => d === n) ? n : def; };
const trafPills = (cur, pick) => h("div", { class: "kpills", role: "group", "aria-label": "Период" }, TRAF_DAYS.map(([n, label]) =>
  h("button", { class: n === cur ? "on" : null, "aria-pressed": String(n === cur), "data-days": n, onclick: () => pick(n) }, label)));
const sinceRow = (day) => h("div", { class: "muted small", "data-name": "since", style: "margin-top:8px" }, "Данные с " + fmtDay(day));
const loadingRow = () => h("div", { class: "muted small", style: "padding:20px 0;text-align:center" }, "Загружаю…");

// Ответ awg2 по дням → точки графика: до месяца — дни, дальше — недели;
// последняя неделя кончается сегодня
function trafPoints(d) {
  const days = d.days || [], step = days.length > 31 ? 7 : 1, out = [];
  const sum = (a, b, e) => (a || []).slice(b, e).reduce((x, y) => x + (y || 0), 0);
  for (let e = days.length; e > 0; e -= step) {
    const b = Math.max(0, e - step);
    out.unshift({ label: fmtDay(days[b]) + (e - b > 1 ? "–" + fmtDay(days[e - 1]) : ""), rx: sum(d.rx, b, e), tx: sum(d.tx, b, e) });
  }
  return out;
}

// Трафик линией (awg2 api traffic daily): приём и отдача вместе.
// Касание или наведение — точка и подпись; без выбора — последняя.
function lineChart(d, { H = 80 } = {}) {
  // На ПК график растянут по ширине (своя высота): линии без утолщения, точка — HTML поверх
  const days = d.days || [], pt = trafPoints(d), n = pt.length, W = desk() ? 900 : 300, P = 4;
  const tot = pt.map((x) => x.rx + x.tx);
  const max = Math.max(1, ...tot);
  const X = (i) => (n > 1 ? P + i * (W - 2 * P) / (n - 1) : W / 2), Y = (v) => H - 1 - (H - 8) * v / max;
  const box = h("div", { class: "chart line", role: "img",
    "aria-label": `Трафик за ${days.length} дн.: всего ${fmtBytes(tot.reduce((a, b) => a + b, 0))}` });
  const cap = h("div", { class: "cap" });
  const plot = svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none" });
  const pts = tot.map((v, i) => `${X(i).toFixed(1)},${Y(v).toFixed(1)}`);
  if (n) {
    plot.append(svg("path", { class: "area", d: `M${pts.join("L")}L${X(n - 1)},${H}L${X(0)},${H}Z` }),
      svg("path", { class: "ln", d: "M" + pts.join("L") }));
  }
  plot.append(svg("line", { class: "base", x1: 0, x2: W, y1: H - 0.5, y2: H - 0.5 }));
  const cross = svg("line", { class: "cross", y1: 0, y2: H }), dot = h("i", { class: "pt" });
  plot.append(cross);
  const show = (i, sel) => {
    cap.textContent = `${pt[i].label} · ` + (tot[i] ? `${fmtBytes(tot[i])} (↓ ${fmtBytes(pt[i].rx)} · ↑ ${fmtBytes(pt[i].tx)})` : "нет трафика");
    cross.setAttribute("x1", X(i)); cross.setAttribute("x2", X(i));
    dot.style.left = `${X(i) * 100 / W}%`; dot.style.top = `${Y(tot[i]) * 100 / H}%`;
    box.classList.toggle("sel", sel);
  };
  pt.forEach((_, i) => {
    const w = n > 1 ? (W - 2 * P) / (n - 1) : W;
    const hit = svg("rect", { class: "hit", x: X(i) - w / 2, y: 0, width: w, height: H });
    hit.addEventListener("pointerenter", () => show(i, true));
    hit.addEventListener("click", () => show(i, true));
    plot.append(hit);
  });
  plot.addEventListener("pointerleave", () => { if (n) show(n - 1, false); });
  if (n) show(n - 1, false);
  box.append(cap, h("div", { class: "plotw" }, plot, n ? dot : null), h("div", { class: "ax" }, h("span", {}, n ? fmtDay(days[0]) : ""),
    h("span", {}, `макс ${fmtBytes(max)}` + (n < days.length ? " за неделю" : "")), h("span", {}, "сегодня")));
  // Учёт (или сам клиент) моложе периода — пустое начало графика не «без трафика»
  if (d.since && n && d.since > days[0]) box.append(sinceRow(d.since));
  return box;
}

// Мини-линия для свёрнутой карточки
function sparkline(values) {
  const n = values.length, max = Math.max(1, ...values), W = 64, H = 18;
  const pts = values.map((v, i) => `${(n > 1 ? i * W / (n - 1) : W / 2).toFixed(1)},${(H - 1 - (H - 3) * v / max).toFixed(1)}`);
  const el = svg("svg", { class: "spark", viewBox: `0 0 ${W} ${H}`, "aria-hidden": "true" });
  if (n) el.append(svg("path", { d: "M" + pts.join("L") }));
  return el;
}

// Полоска «израсходовано из лимита»
const meter = (used, limit) => {
  const pct = Math.min(100, Math.round(used * 100 / Math.max(limit, 1)));
  return h("div", { class: "meter" + (pct >= 100 ? " bad" : pct >= 90 ? " warn" : "") }, h("i", { style: `width:${pct}%` }));
};
const PERIOD = { month: "за месяц", total: "всего" };
const limitText = (c) => `${fmtBytes(c.used)} из ${fmtBytes(c.limit)} ${PERIOD[c.period] || ""}`;
// Скорость клиента: своя или замедление по лимиту (действует меньшая); пусто — без ограничения
const speedNow = (c) => (c.slowed && c.limit_slow && !(c.speed && c.speed < c.limit_slow) ? c.limit_slow : c.speed || 0);
const speedText = (c) => (!speedNow(c) ? "" : speedNow(c) === c.speed ? `${c.speed} Мбит/с` : `🐢 ${c.limit_slow} Мбит/с — лимит исчерпан`);
// Повреждённые метки (bad_meta из awg2): срок и лимит — клиент заблокирован, скорость и режим лимита не действуют
const badMeta = (c, k) => Array.isArray(c.bad_meta) && c.bad_meta.includes(k);
const BAD_META = { expires: "срок", limit: "лимит", limit_slow: "режим лимита", speed: "скорость" };
const badMetaText = (c) => (Array.isArray(c.bad_meta) && c.bad_meta.length
  ? "повреждена метка: " + c.bad_meta.map((k) => BAD_META[k] || k).join(", ") : "");
const SPEEDS = [5, 10, 20, 50, 100];
const SLOW_MODES = [["block", "🚫 Блокировать"], ["1", "🐢 1 Мбит/с"], ["2", "🐢 2 Мбит/с"], ["5", "🐢 5 Мбит/с"]];

// ── Вид: иконки, тема, шапка, общие детали ────────────────
function icon(name) {
  const t = document.createElement("template");
  t.innerHTML = `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name] || ""}</svg>`;
  return t.content.firstChild;
}
// Эмодзи в начале подписи → линейная иконка того же смысла (icons.js)
const EMOJI_ICON = {
  "🔄": "refresh-cw", "🔀": "shuffle", "🌍": "globe", "📍": "map-pin", "🧩": "cpu", "📦": "package", "🛠": "wrench",
  "♻": "rotate-ccw", "⚠": "triangle-alert", "✨": "sparkles", "🗑": "trash-2", "📜": "file-text", "▶": "play",
  "⏹": "square", "👥": "users", "🔑": "key", "📥": "download", "🔎": "search", "🔍": "search", "⚖": "scale",
  "🩺": "stethoscope", "➕": "plus", "➖": "minus", "🧹": "eraser", "💾": "save", "📤": "upload", "🤖": "bot",
  "⬆": "circle-arrow-up", "⬇": "arrow-down", "📋": "list", "🔁": "repeat", "🧱": "layers", "⏪": "undo-2",
  "✏": "pencil", "📄": "file-text", "✉": "send", "🎲": "dices", "🎭": "drama", "⏳": "hourglass", "📝": "notebook-pen",
  "🔢": "hash", "🌐": "network", "🚨": "siren", "🎯": "crosshair", "📎": "paperclip", "🔔": "bell", "🔕": "bell-off",
  "📅": "calendar-clock", "♾": "infinity", "🚪": "door-open", "☁": "cloud", "🛰": "satellite", "🧦": "waypoints",
  "🔐": "lock-keyhole", "🧪": "flask-conical", "🖥": "server", "🛡": "shield", "📁": "folder", "🗜": "file-archive",
  "◀": "arrow-left", "✅": "circle-check", "❌": "circle-x", "✖": "x", "🔃": "arrow-down-up", "📂": "folder",
  "👮": "user", "🎨": "palette", "📶": "gauge", "🚀": "zap", "🐢": "timer", "🚫": "circle-x", "📊": "chart-column", "📈": "chart-column", "🕒": "clock", "🎛": "sliders-horizontal", "↩": "undo-2", "💬": "message-square-text", "📱": "smartphone", "🔗": "share-2", "🙋": "user-plus", "🧯": "eraser",
  "🐳": "arrow-left-right", "🚚": "arrow-left-right",
  "🧭": "compass", "🇷🇺": "flag", "📡": "radio", "⭐": "star", "🔭": "activity", "👤": "user", "✈": "send", "🔓": "lock-open",
  "🔒": "lock", "🪂": "life-buoy", "🎄": "sparkles", "🛩": "plane", "⏱": "timer", "↪": "corner-up-right", "⚡": "zap",
};
// \p{…} старый движок не знает (вся панель падала на этой строке) — там
// эмодзи узнаётся по суррогатной паре или блоку символов
const EMOJI_RE = (() => {
  // Флаг (🇷🇺) — пара региональных букв: тоже значок, а не эмодзи в строке меню
  try { return new RegExp("^(\\p{Regional_Indicator}{2}|\\p{Extended_Pictographic})\\uFE0F?\\s*", "u"); } catch (_) {
    return /^(\uD83C[\uDDE6-\uDDFF]\uD83C[\uDDE6-\uDDFF]|[\uD83C-\uDBFF][\uDC00-\uDFFF]|[\u00A9\u00AE\u203C\u2049\u2122\u2139\u2190-\u2BFF\u3030\u303D\u3297\u3299])\uFE0F?\s*/;
  }
})();
function withIcon(label) {
  const m = EMOJI_RE.exec(label);
  const name = m && EMOJI_ICON[m[1]];
  return name ? [icon(name), label.slice(m[0].length)] : label;
}
const plainTitle = (text) => (typeof text === "string" ? text.replace(EMOJI_RE, "") : text);
// Заголовок экрана — без эмодзи, как в AWG Manager; extra — пометки справа
const title = (text, ...extra) => h("h1", {}, plainTitle(text), extra);
const pill = (text, cls = "") => h("span", { class: "pill " + cls }, text);
const tag = (text, cls = "", ic = null) => h("span", { class: "tag " + cls }, ic ? icon(ic) : null, text);
// Сводка 2×2: [число, ПОДПИСЬ, пояснение, onclick]
const statGrid = (cells) => h("div", { class: "sgrid" }, cells.filter(Boolean).map(([big, label, sub, onclick]) =>
  h("div", { class: "cell" + (onclick ? " tap" : ""), onclick },
    h("b", { class: String(big).length > 9 ? "long" : null }, big), h("div", { class: "lb" }, label),
    sub ? h("div", { class: "sb" }, sub) : null)));
// Карточка объекта: рамка и точка по состоянию (on | bad | warn), чипы, строки, действия
function ecard({ state = "", cls = "", name, right, meta, lines, note, acts, onopen, attrs = {} }) {
  return h("div", Object.assign({ class: `ecard ${state} ${cls}` }, attrs),
    h("div", { class: "head", onclick: onopen }, h("div", { class: "dot " + state }), h("div", { class: "name" }, name), right),
    meta && meta.length ? h("div", { class: "meta", onclick: onopen }, meta) : null,
    (lines || []).filter(Boolean).map((l) => h("div", { class: "line", onclick: onopen }, l)),
    note ? h("div", { class: "note" }, note) : null,
    acts && acts.length ? h("div", { class: "acts" }, acts) : null);
}
const act = (ic, label, onclick, cls) => h("button", { class: cls || null,
  onclick: (ev) => { ev.stopPropagation(); onclick(ev.currentTarget); } }, icon(ic), label);
const tabsBar = (items, cur, pick) => h("div", { class: "tabs" }, items.map(([k, label, n]) =>
  h("button", { class: k === cur ? "on" : null, onclick: () => pick(k) }, label, n != null ? h("span", { class: "n" }, n) : null)));
const segText = (items, cur, pick) => h("div", { class: "seg" }, items.map(([k, label]) =>
  h("button", { class: k === cur ? "on" : null, onclick: () => pick(k) }, label)));
const segBar = (items, cur, pick) => h("div", { class: "seg" }, items.map(([k, ic, label]) =>
  h("button", { class: k === cur ? "on" : null, "aria-label": label, title: label, onclick: () => pick(k) }, icon(ic))));
// Мелкие настройки вида — только в этом браузере
const pref = (k, def) => { try { return localStorage.getItem("awg-" + k) || def; } catch (_) { return def; } };
const setPref = (k, v) => { try { localStorage.setItem("awg-" + k, v); } catch (_) { /* приватный режим */ } };

// ── Вид: тема, акцент, фон, скругление, масштаб — панель «Тема» ──
// Хранится в этом браузере; «Авто» — как тема Telegram (в Mini App) или системы
// skin — стиль: «Классика» (toolza, по умолчанию: нижняя панель разделов) или «Карточки»
// (cards: шрифт Plex, меню в шапке, клиенты карточками). Экран туннелей — общий для обоих
// ny — тумблер «Новогоднее настроение»: null — само (29.12–8.01), { on, until } — выбор до конца ближайшего сезона
// upd — анимация экрана «Обновить»: line (логотип, по умолчанию) | ring (кольцо) | wave (капля); confetti — конфетти в конце
// uv — вид анимации сохранён уже при нынешнем значении по умолчанию (логотип)
// zv — масштаб сохранён уже при нынешнем значении по умолчанию (75)
// fd, fl — яркость флага страны на фоне «Обзора» в тёмной и светлой теме, %; 0 — без флага
const LOOK_DEF = { mode: "auto", hue: null, sat: 80, bgHue: null, tint: 22, rb: 16, zoom: 75, zv: 1, fd: 30, fl: 60, grid: false, tab: "logo", skin: "toolza",
  ny: null, upd: "line", uv: 1, confetti: true };
const UPD_ANIMS = [["line", "Логотип"], ["ring", "Кольцо"], ["wave", "Капля"]];
const SKIN_RB = { cards: 20, toolza: 16 };
const ZOOM_MIN = 75, ZOOM_MAX = 130;
function loadLook() {
  let v = null;
  try { v = JSON.parse(pref("look", "") || "null"); } catch (_) { v = null; }
  // Прежний «Вид панели»: тема и размер переезжают сюда
  if (!v || typeof v !== "object") v = { mode: pref("theme", "") || "auto", zoom: Number(pref("scale", "100")) || 100 };
  // Прежние 100 % — значение по умолчанию, сохранённое вместе с темой: один раз сменить на новое
  if (!v.zv && Number(v.zoom) === 100) v.zoom = LOOK_DEF.zoom;
  // Кольцо сохранялось вместе с любой настройкой, пока было видом по умолчанию
  if (!v.uv && v.upd === "ring") v.upd = LOOK_DEF.upd;
  const L = Object.assign({}, LOOK_DEF, v);
  L.zoom = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, Number(L.zoom) || LOOK_DEF.zoom));
  L.zv = 1;
  ["fd", "fl"].forEach((k) => { L[k] = Number.isFinite(Number(L[k])) ? Math.min(100, Math.max(0, Number(L[k]))) : LOOK_DEF[k]; });
  if (!["auto", "dark", "light"].includes(L.mode)) L.mode = "auto";
  if (!["logo", "flag"].includes(L.tab)) L.tab = "logo";
  if (!SKIN_RB[L.skin]) L.skin = LOOK_DEF.skin;
  if (!UPD_ANIMS.some(([k]) => k === L.upd)) L.upd = LOOK_DEF.upd;
  L.confetti = L.confetti !== false;
  if (!L.ny || typeof L.ny !== "object" || !(+L.ny.until > Date.now())) L.ny = null;
  // Скругление не выбирали (или осталось прежним по умолчанию) — своё у стиля
  if (v.rb == null || (v.skin == null && v.rb === SKIN_RB.toolza)) L.rb = SKIN_RB[L.skin];
  return L;
}
let LOOK = loadLook();
// На телефоне — до 100 %: крупнее панель не помещается. Своё значение ПК (до 130 %) при этом не теряется
const zoomMax = () => (window.matchMedia && matchMedia("(max-width: 720px)").matches ? 100 : ZOOM_MAX);
const zoomNow = () => Math.min(LOOK.zoom, zoomMax());
// Масштаб — css zoom на <html>: отступы и offset* в своих точках, палец — в экранных, а vw/vh и рамку
// элемента движки отдают по-разному. zoomRect — сколько точек рамки в одной своей
const zoomK = () => zoomNow() / 100;
const zoomRect = () => { const e = document.documentElement; return e.getBoundingClientRect().width / e.offsetWidth || 1; };
// На сколько движок ужал vw/vh вместе с масштабом: 1 — не ужал. Стили делят на это (--z)
function zoomView() {
  if (zoomK() === 1) return 1;
  const p = h("div", { style: "position:fixed;left:0;top:0;width:100vw;height:0;visibility:hidden" });
  document.body.append(p);
  const k = p.offsetWidth / document.documentElement.offsetWidth;
  p.remove();
  return Math.abs(k - zoomK()) < Math.abs(k - 1) ? zoomK() : 1;
}
const autoTheme = () => (WEB ? (window.matchMedia && matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark")
  : tg && tg.colorScheme === "light" ? "light" : "dark");
const themeNow = () => (LOOK.mode === "dark" || LOOK.mode === "light" ? LOOK.mode : autoTheme());
const cardsSkin = () => LOOK.skin === "cards";
const clothPct = () => (themeNow() === "dark" ? LOOK.fd : LOOK.fl);
const BG_VARS = ["--bg", "--bg2", "--panel", "--panel2", "--hover", "--line", "--line2"];
const rgbHex = (rgb) => "#" + (rgb.match(/\d+/g) || [0, 0, 0]).slice(0, 3).map((x) => (+x).toString(16).padStart(2, "0")).join("");

// Знак Тулзы — в цвет акцента, как слово «toolza»: у каждого цвета SVG оттенок
// сдвигается от зелёного Toolza (156°) к выбранному, насыщенность — по ползунку,
// яркость остаётся (блики и тени знака на месте). Акцент по умолчанию — исходный файл.
const TZ_HUE = 156, TZ_SAT = 80;
function tzHex(hex, dh, ks) {
  const n = parseInt(hex, 16), r = (n >> 16) / 255, g = ((n >> 8) & 255) / 255, b = (n & 255) / 255;
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2, d = mx - mn;
  let hh = 0, ss = 0;
  if (d) {
    ss = d / (1 - Math.abs(2 * l - 1));
    hh = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
    hh *= 60;
  }
  hh = (hh + dh + 720) % 360; ss = Math.min(1, ss * ks);
  const c = (1 - Math.abs(2 * l - 1)) * ss, x = c * (1 - Math.abs((hh / 60) % 2 - 1)), m = l - c / 2;
  const [r1, g1, b1] = hh < 60 ? [c, x, 0] : hh < 120 ? [x, c, 0] : hh < 180 ? [0, c, x] : hh < 240 ? [0, x, c] : hh < 300 ? [x, 0, c] : [c, 0, x];
  return [r1, g1, b1].map((v) => Math.round((v + m) * 255).toString(16).padStart(2, "0")).join("");
}
function tzIcon(big = false) {
  const src = big ? TZ_ICON_BIG : TZ_ICON;
  if (LOOK.hue == null || (LOOK.hue === TZ_HUE && LOOK.sat === TZ_SAT)) return src;
  const key = `${big ? "b" : "s"}${LOOK.hue}/${LOOK.sat}`, memo = tzIcon.memo || (tzIcon.memo = new Map());
  if (!memo.has(key)) {
    if (memo.size > 8) memo.clear();          // ползунок оттенка: не копить знак на каждый градус
    const dh = LOOK.hue - TZ_HUE, ks = LOOK.sat / TZ_SAT;
    try {
      const text = atob(src.slice(src.indexOf(",") + 1)).replace(/#([0-9a-f]{6})\b/gi, (_, hex) => "#" + tzHex(hex, dh, ks));
      memo.set(key, "data:image/svg+xml;charset=utf-8," + encodeURIComponent(text));
    } catch (_) { memo.set(key, src); }       // не вышло — знак исходного цвета, панель работает
  }
  return memo.get(key);
}
// Акцент сменился: знаки на экране, на схеме и во вкладке браузера — в новый цвет
function tzRefresh() {
  document.querySelectorAll("img.tz").forEach((i) => { i.src = tzIcon(i.classList.contains("big")); });
  document.querySelectorAll("image.tz").forEach((i) => i.setAttribute("href", tzIcon()));
  favRefresh();
}
// Значок вкладки браузера (веб-панель): знак Тулзы или флаг страны сервера с точкой
// состояния awg0 — много вкладок с разными серверами различаются с первого взгляда
function favRefresh() {
  const fav = document.getElementById("favicon");
  if (!fav) return;
  // Без входа (экран входа, сессия кончилась) сведений о сервере нет — и флага страны тоже
  const st = (S.me && S.status) || {}, cc = String(st.country || "").replace(/[^A-Z]/g, "").slice(0, 2);
  const set = (href) => { if (fav.getAttribute("href") !== href) fav.href = href; };
  if (!WEB || LOOK.tab !== "flag" || !cc) { set(tzIcon()); return; }
  const dot = { "": "#22c55e", bad: "#ef4444", off: "#9ca3af" }[srvPulse(st)];
  const body = FLAGS[cc] ? `<svg x="0" y="5" width="32" height="22" viewBox="0 0 30 20" preserveAspectRatio="none">${flagBody(FLAGS[cc])}</svg>`
    : `<rect y="5" width="32" height="22" fill="#4b5563"/><text x="16" y="21" text-anchor="middle" font-family="sans-serif" font-weight="700"
      font-size="12" fill="#fff">${cc}</text>`;
  set("data:image/svg+xml;charset=utf-8," + encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
    <defs><clipPath id="c"><rect y="5" width="32" height="22" rx="4"/></clipPath></defs><g clip-path="url(#c)">${body}</g>
    <rect x=".5" y="5.5" width="31" height="21" rx="3.5" fill="none" stroke="rgba(0,0,0,.25)"/>
    <circle cx="25.5" cy="25" r="5.5" fill="${dot}" stroke="#fff" stroke-width="2"/></svg>`));
}

function applyLook(save = false) {
  const el = document.documentElement, st = el.style, mode = themeNow(), dark = mode === "dark";
  el.dataset.theme = mode;
  el.dataset.skin = LOOK.skin;
  ["--acc", "--acc-ink", "--acc-soft", ...BG_VARS].forEach((p) => st.removeProperty(p));
  if (LOOK.hue != null) {
    const hh = LOOK.hue, sat = LOOK.sat, L = dark ? 58 : 32;
    st.setProperty("--acc", `hsl(${hh}, ${sat}%, ${L}%)`);
    st.setProperty("--acc-ink", dark ? `hsl(${hh}, 60%, 9%)` : `hsl(${hh}, 80%, 97%)`);
    st.setProperty("--acc-soft", `hsla(${hh}, ${sat}%, ${L}%, .13)`);
  }
  if (LOOK.bgHue != null) {
    const Ls = dark ? [4.5, 6, 8.5, 11, 13, 16, 21] : [94, 91, 98.5, 96, 92.5, 86, 80];
    BG_VARS.forEach((p, i) => st.setProperty(p, `hsl(${LOOK.bgHue}, ${dark ? LOOK.tint : LOOK.tint * 0.8}%, ${Ls[i]}%)`));
  }
  st.setProperty("--rb", LOOK.rb + "px");
  st.setProperty("--rc", Math.round(LOOK.rb * 0.62) + "px");
  // Масштаб — всей панели: кнопки и карточки сохраняют пропорции, подписи не переносятся
  st.zoom = zoomK() === 1 ? "" : String(zoomK());
  st.setProperty("--z", String(zoomView()));
  st.setProperty("--zm", String(Math.min(1, zoomK())));
  st.setProperty("--fo", String(clothPct() / 100));
  document.body.classList.toggle("grid-bg", !!LOOK.grid);
  try { tzRefresh(); } catch (_) { /* знак остаётся прежнего цвета */ }
  if (save) setPref("look", JSON.stringify(LOOK));
  try {
    const bg = rgbHex(getComputedStyle(document.body).backgroundColor);
    if (tg && tg.setHeaderColor) tg.setHeaderColor(bg);
    if (tg && tg.setBackgroundColor) tg.setBackgroundColor(bg);
  } catch (_) { /* старый Telegram: цвета шапки не меняются */ }
  window.dispatchEvent(new Event("awg-look"));
}
applyLook();
// Окно перешло границу «телефон — ПК»: у масштаба другой потолок
window.addEventListener("resize", () => { if ((document.documentElement.style.zoom || "1") !== String(zoomK())) applyLook(); });
// Шрифт стиля «Карточки» грузится после первой отрисовки: знак-название в ленте
// меряет буквы — перемерить, когда шрифт пришёл (в старом движке FontFaceSet нет)
if (document.fonts && "onloadingdone" in document.fonts) {
  let fontT = 0;
  document.fonts.onloadingdone = () => { clearTimeout(fontT); fontT = setTimeout(() => { try { drawTop(); } catch (_) { /* ещё не готово */ } }, 50); };
}
// Сменить стиль: скругление по умолчанию — своё у каждого; свои настройки остаются
function setSkin(k) {
  if (!SKIN_RB[k] || LOOK.skin === k) return;
  if (LOOK.rb === SKIN_RB[LOOK.skin]) LOOK.rb = SKIN_RB[k];
  LOOK.skin = k;
  applyLook(true); drawTop(); render();
}

const SWATCH = [["Toolza", 156, 80], ["Лайм", 78, 85], ["Океан", 198, 80], ["Индиго", 232, 75], ["Фиалка", 268, 70],
  ["Роза", 336, 75], ["Закат", 16, 85], ["Янтарь", 40, 92]];
// Кольцо «израсходовано из лимита»
function ringSvg(p, size = 26, w = 4) {
  const r = (size - w) / 2, len = 2 * Math.PI * r, col = p >= 100 ? "var(--red)" : p >= 85 ? "var(--amber)" : "var(--acc)";
  const s = svg("svg", { viewBox: `0 0 ${size} ${size}`, width: size, height: size, "aria-hidden": "true" });
  s.append(svg("circle", { cx: size / 2, cy: size / 2, r, fill: "none", stroke: "var(--line2)", "stroke-width": w }),
    svg("circle", { cx: size / 2, cy: size / 2, r, fill: "none", stroke: col, "stroke-width": w, "stroke-linecap": "round",
      "stroke-dasharray": `${(Math.min(100, Math.max(0, p)) / 100 * len).toFixed(1)} ${len.toFixed(1)}` }));
  return s;
}

// Боковая панель (на телефоне — снизу): тема; карточка клиента — своя, #drawer
const tpanel = h("aside", { class: "drawer", "aria-label": "Тема" });
document.body.append(tpanel);
function lookPanel() {
  closeMore(); closePal();
  const slider = (k, label, min, max, v, unit, cls = "") => {
    const val = h("b", {}, v + unit);
    // Палец листает панель и задевает ползунок — браузер сразу ставит значение под палец. Ждём, куда он
    // пойдёт: вбок или нажали и отпустили — меняем, панель поехала (pointercancel) — возвращаем прежнее
    let hold = null;
    const settle = () => { if (hold) { hold = null; set(); } };
    const inp = h("input", { type: "range", min, max, value: v, class: cls || null, "aria-label": label, oninput: () => { if (!hold) set(); },
      onpointerdown: (ev) => { hold = ev.pointerType === "touch" ? { x: ev.clientX, y: ev.clientY, v: inp.value } : null; },
      onpointermove: (ev) => { if (hold && Math.abs(ev.clientX - hold.x) > Math.max(6, Math.abs(ev.clientY - hold.y))) settle(); },
      onpointerup: settle, onpointercancel: () => { if (hold) { inp.value = hold.v; hold = null; } } });
    const set = () => {
      LOOK[k] = +inp.value;
      if (k === "sat" && LOOK.hue == null) LOOK.hue = 156;
      if (k === "tint" && LOOK.bgHue == null) LOOK.bgHue = 220;
      val.textContent = inp.value + unit;
      if (k === "hue") sw.querySelectorAll(".swt").forEach((b) => b.classList.toggle("on", +b.dataset.h === LOOK.hue));
      applyLook(true);
    };
    return h("label", { class: "sl" }, h("span", {}, label), val, inp);
  };
  let sw = null;
  function draw() {
    // Панель собирается заново после каждого выбора — прокрутка и фокус остаются
    // там, где были, а не прыгают к началу
    const was = tpanel.querySelector(".body"), top = was ? was.scrollTop : 0;
    const act = document.activeElement, key = act && tpanel.contains(act) ? focusKey(act) : null;
    sw = h("div", { class: "swatches" }, SWATCH.map(([n, hh, sat]) => h("button", { class: "swt" + (LOOK.hue === hh ? " on" : ""),
      title: n, "aria-label": n, "data-h": hh, style: `background:hsl(${hh}, ${sat}%, 52%)`,
      onclick: () => { LOOK.hue = hh; LOOK.sat = sat; applyLook(true); draw(); } })));
    tpanel.replaceChildren(
      h("header", {}, h("span", { class: "ci" }, icon("sliders-horizontal")),
        h("div", {}, h("h2", {}, "Тема"), h("div", { class: "muted small" }, "для себя — запоминается на этом устройстве")),
        h("div", { class: "grow" }), h("button", { class: "ibtn", "aria-label": "Закрыть", onclick: closeLook }, icon("x"))),
      h("div", { class: "body" }, h("div", { class: "tbody" },
        h("div", {}, h("div", { class: "eyebrow" }, "стиль"), h("div", { class: "even2", "data-name": "skin" },
          [["cards", "Карточки"], ["toolza", "Классика"]].map(([k, t]) =>
            h("button", { class: "chip" + (LOOK.skin === k ? " on" : ""), onclick: () => { setSkin(k); draw(); } }, t))),
        h("div", { class: "muted small", style: "margin-top:6px" }, "«Карточки» — крупные карточки и меню в шапке; «Классика» — прежний вид")),
        h("div", {}, h("div", { class: "eyebrow" }, "режим"), h("div", { class: "even3" },
          [["dark", "Тёмная"], ["light", "Светлая"], ["auto", WEB ? "Системная" : "Как Telegram"]].map(([k, t]) =>
            h("button", { class: "chip" + (LOOK.mode === k ? " on" : ""), onclick: () => { LOOK.mode = k; applyLook(true); drawTop(); draw(); } }, t)))),
        h("div", { class: "tg", role: "switch", "aria-checked": String(nyOn()), "aria-label": "Новогоднее настроение", "data-name": "newyear",
          onclick: () => { LOOK.ny = { on: !nyOn(), until: nyEnd() }; applyLook(true); drawTop(); draw(); if (curPath() === "/") render(); } },
        h("div", {}, h("b", {}, "🎄 Новогоднее настроение"),
          h("span", {}, "снег на карточках и отсчёт на «Обзоре», в новогоднюю ночь — снегопад и салют; само — с 29 декабря по 8 января")),
        h("i", { class: "switch" + (nyOn() ? " on" : "") })),
        h("div", {}, h("div", { class: "eyebrow" }, "акцент · кнопки, меню, переключатели"), sw),
        slider("hue", "Оттенок акцента", 0, 360, LOOK.hue != null ? LOOK.hue : 156, "°", "hue"),
        slider("sat", "Насыщенность", 20, 100, LOOK.sat, "%"),
        h("div", { class: "eyebrow tsep" }, "фон"),
        slider("bgHue", "Оттенок фона", 0, 360, LOOK.bgHue != null ? LOOK.bgHue : 220, "°", "hue"),
        slider("tint", "Тонировка", 0, 40, LOOK.tint, "%"),
        h("div", { class: "eyebrow tsep" }, "флаг страны на «Обзоре»"),
        clothPreview(),
        slider(themeNow() === "dark" ? "fd" : "fl", "Яркость флага", 0, 100, clothPct(), "%"),
        h("div", { class: "muted small", style: "margin-top:-4px" }, (themeNow() === "dark" ? "для тёмной темы, у светлой своя" : "для светлой темы, у тёмной своя") + "; 0 — без флага"),
        // Заголовок раздела — прямо в сетке, как у «фон» и «форма»: его отрицательный
        // нижний отступ рассчитан на зазор сетки, внутри обёртки кнопки наезжали на него
        WEB ? [h("div", { class: "eyebrow tsep" }, "значок вкладки браузера"), h("div", {}, h("div", { class: "even2", "data-name": "tab-icon" },
          [["logo", "Знак Тулзы"], ["flag", "Флаг страны"]].map(([k, t]) =>
            h("button", { class: "chip" + (LOOK.tab === k ? " on" : ""), onclick: () => { LOOK.tab = k; applyLook(true); favRefresh(); draw(); } }, t))),
        h("div", { class: "muted small", style: "margin-top:6px" }, "много вкладок с разными серверами — флаг страны и точка состояния awg0"))] : null,
        h("div", { class: "eyebrow tsep" }, "форма и размер"),
        slider("rb", "Скругление углов", 0, 24, LOOK.rb, " px"),
        slider("zoom", "Масштаб", ZOOM_MIN, zoomMax(), zoomNow(), "%"),
        h("div", { class: "tg", role: "switch", "aria-checked": String(!!LOOK.grid), "aria-label": "Клетка на фоне",
          onclick: () => { LOOK.grid = !LOOK.grid; applyLook(true); draw(); } },
        h("div", {}, h("b", {}, "Клетка на фоне"), h("span", {}, "тонкая сетка, как на миллиметровке")), h("i", { class: "switch" + (LOOK.grid ? " on" : "") })),
        h("div", { class: "prev" }, h("div", { class: "eyebrow" }, "предпросмотр"),
          h("div", { class: "even2" }, h("button", { class: "btn-primary" }, icon("plus"), "Новый клиент"), h("button", {}, icon("download"), "Экспорт")),
          h("div", { class: "prow" }, h("span", { class: "chip on" }, "В сети ", h("span", { class: "n" }, "4")), pill("онлайн", "ok"),
            pill("92%", "warn"), h("i", { class: "switch on" }), ringSvg(64, 26, 4))),
        // Анимация обновления — своим разделом в конце, под клеткой и предпросмотром цветов
        h("div", { class: "eyebrow tsep" }, "анимация обновления"),
        h("div", {}, h("div", { class: "even3", "data-name": "upd-anim-pick" },
          UPD_ANIMS.map(([k, t]) => h("button", { class: "chip" + (LOOK.upd === k ? " on" : ""), "data-v": k,
            onclick: () => { LOOK.upd = k; applyLook(true); draw(); } }, t))), updPreview(LOOK.upd)),
        h("div", { class: "tg", role: "switch", "aria-checked": String(LOOK.confetti), "aria-label": "Конфетти в конце обновления",
          "data-name": "upd-confetti", onclick: () => { LOOK.confetti = !LOOK.confetti; applyLook(true); draw(); } },
        h("div", {}, h("b", {}, "🎉 Конфетти в конце"), h("span", {}, "обновление прошло — праздник на экране, у любого вида")),
        h("i", { class: "switch" + (LOOK.confetti ? " on" : "") })),
        h("div", { class: "even2" },
          h("button", { onclick: () => { LOOK = Object.assign({}, LOOK_DEF, { mode: LOOK.mode, skin: LOOK.skin, rb: SKIN_RB[LOOK.skin] });
            applyLook(true); drawTop(); draw(); toast("Вид по умолчанию"); } },
            icon("rotate-ccw"), "Сбросить"),
          h("button", { class: "btn-primary", onclick: closeLook }, "Готово")))));
    const body = tpanel.querySelector(".body");
    if (body && top) body.scrollTop = top;
    if (key) { const el = [...tpanel.querySelectorAll("button, [role=switch], input")].find((x) => focusKey(x) === key); if (el) el.focus({ preventScroll: true }); }
  }
  draw();
  tpanel.classList.add("on");
  syncScrim();
  trapOpen(tpanel);
}
// Тот же элемент после перерисовки панели: по подписи для чтения с экрана или тексту
const focusKey = (el) => el.tagName + "|" + (el.getAttribute("aria-label") || el.textContent.trim()).slice(0, 60);
function closeLook() { tpanel.classList.remove("on"); syncScrim(); trapClose(tpanel); }

const SUPPORT_URL = "https://t.me/awgToolza/156/157";
// Меню бота утонуло под конфигами — бот присылает его вниз чата, панель закрывается
function menuToChat() {
  return busy(null, async () => {
    await post("/api/bot/menu");
    haptic();
    if (tg && tg.close) tg.close(); else toast("Меню — внизу чата с ботом");
  });
}
// ── Каркас: шапка, лента слева (веб-панель на ПК), нижняя панель и «Ещё» ──
const NAV = [
  ["/", "house", "Обзор"], ["/clients", "users", "Клиенты"], ["/tunnels", "waypoints", "Туннели"], ["/server", "server", "Сервер"],
  ["/diag", "stethoscope", "Диагностика"], ["/update", "circle-arrow-up", "Обновление"], ["/backup", "archive", "Бэкапы"],
  ["/wgobf", "shield", "Обфускатор"], ["/bot", "bot", "Бот"],
];
const topEl = document.getElementById("top"), railEl = document.getElementById("rail"), tabEl = document.getElementById("tabbar"),
  moreEl = document.getElementById("more"), scrim = document.getElementById("scrim"), drawerEl = document.getElementById("drawer");
const curPath = () => location.hash.slice(1) || "/";
// Срок показываем, как раньше, у незаблокированного (истёкший до прохода таймера —
// «истёк», заметно, если таймер не блокирует), а ещё у заблокированного за трафик
// с будущим сроком: блок держит лимит, срок остаётся в силе
const expLive = (c) => !!c.expires && (!c.blocked || (c.blocked_by === "traffic" && c.expires > Date.now() / 1000));
// Битый %-код в адресе (#/client/%E0%A4) — decodeURIComponent бросает; такой путь считается ненайденным
const badPath = (p) => { try { decodeURIComponent(p); return false; } catch (_) { return true; } };
const isOn = (p) => {
  const c = curPath();
  return p === "/" ? c === "/" : c === p || c.startsWith(p + "/") || (p === "/clients" && /^\/(client\/|add$|bulk$)/.test(c))
    || (p === "/diag" && c.startsWith("/log/"));
};
// Панель открыта по делу: в Telegram — с подписью, в веб-панели — после входа
const inApp = () => (WEB ? !!S.me : !!(tg && tg.initData));
const railOn = () => inApp() && desk();
const hasUpd = () => !!S.update && S.update !== S.version;
// Имя и адрес сервера в шапке можно скрыть (для скриншотов и показа экрана) —
// заодно порт на схеме маршрутов. Лента на ПК — с подписями или узкая, иконками
const srvHidden = () => pref("hide-srv", "") === "1";
const railWide = () => pref("rail", "wide") !== "narrow";
function toggleSrvHidden() { setPref("hide-srv", srvHidden() ? "" : "1"); drawTop(); window.dispatchEvent(new Event("resize")); }
function toggleRail() { setPref("rail", railWide() ? "narrow" : "wide"); drawTop(); window.dispatchEvent(new Event("resize")); }
const logoImg = (cls) => h("img", { class: "tz" + (cls ? " " + cls : ""), src: tzIcon(), alt: "" });

// Знак-название: крупное AWG на всю высоту, справа «toolza» и строка версии.
// Буквы меряются в браузере (canvas, тот же шрифт): верх AWG — по верху «toolza»,
// низ — по низу версии; версия и BETA растянуты ровно по ширине «toolza».
function lockupEl(rail) {
  const cv = lockupEl.c || (lockupEl.c = document.createElement("canvas").getContext("2d"));
  const css = getComputedStyle(document.documentElement);
  const SANS = (css.getPropertyValue("--sans") || "system-ui").trim().replace(/"/g, "'");
  const MONO = (css.getPropertyValue("--mono") || "monospace").trim().replace(/"/g, "'");
  // Меряем в 10 раз крупнее и делим: без округления метрик мелкого кегля
  const m = (txt, font) => { cv.font = font.replace(/([\d.]+)px/, (_, n) => n * 10 + "px"); const r = cv.measureText(txt);
    // Без точных границ букв (старый движок) — по ширине и кеглю
    if (r.actualBoundingBoxAscent == null) { const px = +(/([\d.]+)px/.exec(cv.font) || [0, 100])[1];
      return { l: 0, r: r.width / 10, a: px * 0.72 / 10, d: px * 0.02 / 10 }; }
    return { l: r.actualBoundingBoxLeft / 10, r: r.actualBoundingBoxRight / 10, a: r.actualBoundingBoxAscent / 10, d: r.actualBoundingBoxDescent / 10 }; };
  // На телефоне чуть ниже: рядом поиск и тема
  // В ленте с подписями и на самых узких телефонах — ещё ниже: рядом знак и флаг
  const mq = (q) => !!window.matchMedia && matchMedia(q).matches;
  const tiny = rail || mq("(max-width: 380px)"), small = tiny || mq("(max-width: 720px)");
  const H = tiny ? 24 : small ? 27 : 32, GAP = tiny ? 5 : small ? 6 : 8, f2 = `700 ${tiny ? 8.5 : small ? 9 : 10}px ${MONO}`;
  const ver = S.version || "", up = hasUpd() ? "↑" : "", beta = S.channel === "beta" ? "BETA" : "";
  const mv = m(ver || " ", f2), mu = m(up || " ", f2), mb = m(beta || " ", f2);
  const gU = rail ? 3 : 4, gB = rail ? 6 : 10;
  const need = ver ? mv.l + mv.r + (up ? gU + mu.l + mu.r : 0) + (beta ? gB + mb.l + mb.r : 0) : 0;
  // «toolza» растёт до ширины строки версии, но не выше, чем позволяет зазор над ней:
  // иначе версия прилипает к буквам. Не дотянулась — строка версии чуть шире слова
  const d2 = Math.max(0, mv.d, mb.d), GAPV = small ? 4 : 5, maxA = H - d2 - Math.max(mv.a, mb.a) - GAPV;
  let F1 = tiny ? 14 : small ? 16 : 19, m1 = m("toolza", `800 ${F1}px ${SANS}`);
  while (ver && m1.l + m1.r < need && F1 < 32) {
    const nx = m("toolza", `800 ${F1 + 0.5}px ${SANS}`);
    if (nx.a > maxA) break;
    F1 += 0.5; m1 = nx;
  }
  if (ver) while (m1.a > maxA && F1 > 12) { F1 -= 0.5; m1 = m("toolza", `800 ${F1}px ${SANS}`); }
  const y1 = m1.a, y2 = H - d2;
  const a100 = m("AWG", `800 100px ${SANS}`), FA = H * 100 / (a100.a + a100.d), ma = m("AWG", `800 ${FA}px ${SANS}`);
  const xA = ma.l, L2 = xA + ma.r + GAP, x1 = L2 + m1.l, R1 = Math.max(x1 + m1.r, L2 + need);
  const xv = L2 + mv.l, xu = L2 + mv.l + mv.r + gU + mu.l, xb = R1 - mb.r, W = Math.ceil(R1) + 1;
  // В ленте место рядом со знаком — 144px (лента 220px): длинная строка «версия ↑ BETA»
  // и шрифты пошире (Windows) — знак-название целиком ужимается, а не обрезается краем ленты
  const k = rail && W > 144 ? 144 / W : 1;
  const el = svg("svg", { class: "lockup", viewBox: `0 -1 ${W} ${H + 2}`, width: (W * k).toFixed(1), height: ((H + 2) * k).toFixed(1), role: "img",
    "aria-label": ["AWG toolza", ver, beta.toLowerCase()].filter(Boolean).join(" ") });
  const t = (x, y, font, fill, txt) => { const e = svg("text", { x: x.toFixed(2), y: y.toFixed(2), style: `font:${font};fill:${fill}` });
    e.textContent = txt; el.append(e); };
  t(xA, ma.a, `800 ${FA.toFixed(2)}px ${SANS}`, "var(--text)", "AWG");
  t(x1, ver ? y1 : (H + m1.a - m1.d) / 2, `800 ${F1}px ${SANS}`, "var(--acc)", "toolza");
  if (ver) t(xv, y2, f2, "var(--muted)", ver);
  if (up) t(xu, y2, f2, "var(--acc)", up);
  if (beta) t(xb, y2, f2, "var(--amber)", beta);
  return el;
}

// ── Страна сервера: флаг в шапке ─────────────────────────
// Свои маленькие SVG: Windows и Telegram Desktop не рисуют эмодзи-флаги (там
// вместо флага две буквы). Страны, где чаще всего стоят VPS, и все страны с
// дата-центрами Cloudflare (выбор страны WARP); у остальных — код буквами.
// Гербы и эмблемы — упрощённо: на 22 пикселях их всё равно не разглядеть.
// h — полосы сверху вниз, v — слева направо, x — скандинавский крест (фон,
// крест, крест внутри)
const FLAGS = {
  NL: "h:#AE1C28,#fff,#21468B", DE: "h:#000,#DD0000,#FFCE00", RU: "h:#fff,#0039A6,#D52B1E", LV: "h:#9E3039,#9E3039,#fff,#9E3039,#9E3039",
  LT: "h:#FDB913,#006A44,#C1272D", EE: "h:#0072CE,#000,#fff", AT: "h:#C8102E,#fff,#C8102E", HU: "h:#CE2939,#fff,#477050",
  BG: "h:#fff,#00966E,#D62612", UA: "h:#0057B7,#FFD700", PL: "h:#fff,#DC143C", LU: "h:#EA141D,#fff,#51ADDA",
  AM: "h:#D90012,#0033A0,#F2A800", ES: "h:#AA151B,#F1BF00,#F1BF00,#AA151B", RS: "h:#C6363C,#0C4076,#fff", AZ: "h:#0092BC,#E4002B,#00AF66",
  BY: "h:#C8313E,#C8313E,#4AA657", FR: "v:#002395,#fff,#ED2939", IT: "v:#009246,#fff,#CE2B37", BE: "v:#000,#FDDA24,#EF3340",
  IE: "v:#169B62,#fff,#FF883E", RO: "v:#002B7F,#FCD116,#CE1126", MD: "v:#0046AE,#FFD200,#CC092F",
  FI: "x:#fff,#002F6C", SE: "x:#006AA7,#FECC00", DK: "x:#C8102E,#fff", NO: "x:#BA0C2F,#fff,#00205B", IS: "x:#02529C,#fff,#DC1E35",
  US: () => `<rect width="30" height="20" fill="#fff"/>${[0, 1, 2, 3, 4, 5, 6].map((i) =>
    `<rect y="${(i * 40 / 13).toFixed(2)}" width="30" height="1.54" fill="#B22234"/>`).join("")}<rect width="13" height="10.77" fill="#3C3B6E"/>`,
  GB: () => `<rect width="30" height="20" fill="#012169"/><path d="M0,0 30,20M30,0 0,20" stroke="#fff" stroke-width="4"/>
    <path d="M0,0 30,20M30,0 0,20" stroke="#C8102E" stroke-width="1.4"/><path d="M15,0V20M0,10H30" stroke="#fff" stroke-width="6"/>
    <path d="M15,0V20M0,10H30" stroke="#C8102E" stroke-width="3.4"/>`,
  CH: () => `<rect width="30" height="20" fill="#DA291C"/><rect x="13" y="4" width="4" height="12" fill="#fff"/><rect x="9" y="8" width="12" height="4" fill="#fff"/>`,
  JP: () => `<rect width="30" height="20" fill="#fff"/><circle cx="15" cy="10" r="6" fill="#BC002D"/>`,
  TR: () => `<rect width="30" height="20" fill="#E30A17"/><circle cx="11" cy="10" r="5" fill="#fff"/><circle cx="12.3" cy="10" r="4" fill="#E30A17"/>
    <polygon points="${starPts(17.6, 10, 2.4)}" fill="#fff"/>`,
  KZ: () => `<rect width="30" height="20" fill="#00AFCA"/><circle cx="15" cy="9" r="3.8" fill="#FEC50C"/>`,
  CZ: () => `<rect width="30" height="10" fill="#fff"/><rect y="10" width="30" height="10" fill="#D7141A"/><path d="M0,0 15,10 0,20Z" fill="#11457E"/>`,
  CA: () => `<rect width="30" height="20" fill="#fff"/><rect width="7.5" height="20" fill="#D80621"/><rect x="22.5" width="7.5" height="20" fill="#D80621"/>
    <polygon points="${starPts(15, 10.3, 4)}" fill="#D80621"/>`,
  GE: () => `<rect width="30" height="20" fill="#fff"/><rect x="12.5" width="5" height="20" fill="#FF0000"/><rect y="7.5" width="30" height="5" fill="#FF0000"/>`,
  SG: () => `<rect width="30" height="10" fill="#EF3340"/><rect y="10" width="30" height="10" fill="#fff"/><circle cx="7" cy="5" r="3.2" fill="#fff"/>
    <circle cx="8.4" cy="5" r="3" fill="#EF3340"/>`,
  PT: () => `<rect width="12" height="20" fill="#046A38"/><rect x="12" width="18" height="20" fill="#DA291C"/><circle cx="12" cy="10" r="3.5" fill="#FFE900"/>`,
  IN: () => `${flagBody("h:#FF9933,#fff,#138808")}<circle cx="15" cy="10" r="2.4" fill="none" stroke="#06038D" stroke-width=".8"/>`,
  GR: () => `${flagBody("h:#0D5EAF,#fff,#0D5EAF,#fff,#0D5EAF,#fff,#0D5EAF,#fff,#0D5EAF")}<rect width="11.1" height="11.1" fill="#0D5EAF"/>
    <rect x="4.45" width="2.2" height="11.1" fill="#fff"/><rect y="4.45" width="11.1" height="2.2" fill="#fff"/>`,
  IL: () => `<rect width="30" height="20" fill="#fff"/><rect y="2" width="30" height="3" fill="#0038B8"/><rect y="15" width="30" height="3" fill="#0038B8"/>
    <path d="M15,6.6 18,11.8 12,11.8ZM15,13.4 12,8.2 18,8.2Z" fill="none" stroke="#0038B8" stroke-width=".9"/>`,
  AE: () => `${flagBody("h:#00732F,#fff,#000")}<rect width="8" height="20" fill="#FF0000"/>`,
  ID: "h:#CE1126,#fff", MC: "h:#CE1126,#fff", TH: "h:#A51931,#F4F5F8,#2D2A4A,#2D2A4A,#F4F5F8,#A51931", NG: "v:#008751,#fff,#008751",
  PE: "v:#D91023,#fff,#D91023", CO: "h:#FCD116,#FCD116,#003893,#CE1126", EC: "h:#FFDD00,#FFDD00,#034EA2,#ED1C24",
  BO: "h:#D52B1E,#F9E300,#007934", VE: "h:#FCE300,#00247D,#CF142B", TJ: "h:#CC0000,#CC0000,#fff,#fff,#fff,#006600,#006600",
  KE: "h:#000,#BB0000,#006600",
  SK: () => `${flagBody("h:#fff,#0B4EA2,#EE1C25")}<path d="M6,4.5h7v6.2c0,3.3-3.5,4.8-3.5,4.8S6,14,6,10.7Z" fill="#EE1C25" stroke="#fff" stroke-width=".6"/>
    <path d="M9.5,6v7M7.6,8h3.8M8.1,9.8h2.8" stroke="#fff" stroke-width=".9"/>`,
  SI: () => `${flagBody("h:#fff,#0000FF,#FF0000")}<path d="M5,3.5h5v4.2c0,2.2-2.5,3.3-2.5,3.3S5,9.9,5,7.7Z" fill="#0000FF" stroke="#FF0000" stroke-width=".5"/>`,
  HR: () => `${flagBody("h:#FF0000,#fff,#171796")}${[0, 1, 2, 3, 4].map((r) => [0, 1, 2, 3].map((c) =>
    `<rect x="${12.5 + c * 1.25}" y="${5 + r * 1.25}" width="1.25" height="1.25" fill="${(r + c) % 2 ? "#fff" : "#FF0000"}"/>`).join("")).join("")}`,
  CY: () => `<rect width="30" height="20" fill="#fff"/><path d="M8,8.5 13,7 19,7.2 22.5,6.2 20,9 15,10.3 9.5,10.3Z" fill="#D57800"/>
    <path d="M11,14q4,2 8,0" stroke="#4E5B31" stroke-width="1" fill="none"/>`,
  MT: () => `${flagBody("v:#fff,#CF142B")}<rect x="2" y="2" width="3.5" height="3.5" fill="#999" stroke="#CF142B" stroke-width=".4"/>`,
  MK: () => `<rect width="30" height="20" fill="#D20000"/><path d="M15,10 0,0M15,10 30,0M15,10 0,20M15,10 30,20M15,10 15,0M15,10 15,20M15,10 0,10M15,10 30,10"
    stroke="#FFE600" stroke-width="2.6"/><circle cx="15" cy="10" r="3.4" fill="#FFE600" stroke="#D20000" stroke-width=".7"/>`,
  ME: () => `<rect width="30" height="20" fill="#D4AF37"/><rect x="1.2" y="1.2" width="27.6" height="17.6" fill="#C40308"/><circle cx="15" cy="10" r="3.2" fill="#D4AF37"/>`,
  BA: () => `<rect width="30" height="20" fill="#002395"/><path d="M8.5,0H22V20Z" fill="#FECB00"/>${[0, 1, 2, 3, 4, 5, 6].map((k) => {
    const t = (k + 0.5) / 7; return `<polygon points="${starPts(8.5 + 13.5 * t - 1.6, 20 * t, 1)}" fill="#fff"/>`; }).join("")}`,
  AL: () => `<rect width="30" height="20" fill="#E41E20"/><path d="M15,4l2.5,2.5 3-1.5-1,3 2.5,1-2.5,1.5 1,3-3-1.5L15,16l-2.5-4-3,1.5 1-3-2.5-1.5 2.5-1-1-3 3,1.5Z" fill="#000"/>`,
  XK: () => `<rect width="30" height="20" fill="#244AA5"/><path d="M10,8 14,7 19,8.5 20,11 17,14.5 13,14.5 10.5,12Z" fill="#D0A650"/>${[0, 1, 2, 3, 4, 5].map((k) =>
    `<polygon points="${starPts(9 + 2.4 * k, 4.8 - Math.sin(Math.PI * (k + 0.5) / 6) * 1.6, 0.9)}" fill="#fff"/>`).join("")}`,
  CN: () => `<rect width="30" height="20" fill="#EE1C25"/><polygon points="${starPts(5, 5, 3)}" fill="#FFFF00"/>${[[10, 2], [12, 4], [12, 7], [10, 9]].map(([x, y]) =>
    `<polygon points="${starPts(x, y, 1)}" fill="#FFFF00"/>`).join("")}`,
  HK: () => `<rect width="30" height="20" fill="#DE2910"/><polygon points="${starPts(15, 10, 5)}" fill="#fff"/>`,
  TW: () => `<rect width="30" height="20" fill="#FE0000"/><rect width="15" height="10" fill="#000095"/><circle cx="7.5" cy="5" r="2.6" fill="#fff"/>`,
  KR: () => `<rect width="30" height="20" fill="#fff"/><path d="M10,10a5,5 0 0 1 10,0Z" fill="#CD2E3A"/><path d="M10,10a5,5 0 0 0 10,0Z" fill="#0047A0"/>
    ${[[2.5, 2.5], [23.5, 2.5], [2.5, 14.3], [23.5, 14.3]].map(([x, y]) => [0, 1.1, 2.2].map((d) =>
    `<rect x="${x}" y="${y + d}" width="4" height=".7" fill="#000"/>`).join("")).join("")}`,
  VN: () => `<rect width="30" height="20" fill="#DA251D"/><polygon points="${starPts(15, 10, 5)}" fill="#FFFF00"/>`,
  MY: () => `${Array.from({ length: 14 }, (_, i) => `<rect y="${(i * 20 / 14).toFixed(2)}" width="30" height="${(20 / 14 + 0.1).toFixed(2)}" fill="${i % 2 ? "#fff" : "#CC0001"}"/>`).join("")}
    <rect width="15" height="11.43" fill="#010066"/><circle cx="5.5" cy="5.7" r="3.6" fill="#FC0"/><circle cx="6.5" cy="5.7" r="3" fill="#010066"/>
    <polygon points="${starPts(11, 5.7, 2)}" fill="#FC0"/>`,
  PH: () => `${flagBody("h:#0038A8,#CE1126")}<path d="M0,0 17.3,10 0,20Z" fill="#fff"/><circle cx="5.5" cy="10" r="2.2" fill="#FCD116"/>`,
  AU: () => `<rect width="30" height="20" fill="#012169"/><g transform="scale(.5)">${FLAGS.GB()}</g><polygon points="${starPts(7.5, 15, 2.2)}" fill="#fff"/>
    ${[[22.5, 16.5], [19, 9], [22.5, 3.5], [26, 8]].map(([x, y]) => `<polygon points="${starPts(x, y, 1.1)}" fill="#fff"/>`).join("")}`,
  NZ: () => `<rect width="30" height="20" fill="#012169"/><g transform="scale(.5)">${FLAGS.GB()}</g>
    ${[[22.5, 16.5], [19, 9], [22.5, 3.5], [26, 8]].map(([x, y]) => `<polygon points="${starPts(x, y, 1.2)}" fill="#C8102E" stroke="#fff" stroke-width=".4"/>`).join("")}`,
  BR: () => `<rect width="30" height="20" fill="#009C3B"/><path d="M15,2 27.5,10 15,18 2.5,10Z" fill="#FFDF00"/><circle cx="15" cy="10" r="4.4" fill="#002776"/>
    <path d="M10.8,9.2q4.2-1.2 8.4,1.6" stroke="#fff" stroke-width=".8" fill="none"/>`,
  MX: () => `${flagBody("v:#006847,#fff,#CE1126")}<circle cx="15" cy="10" r="2.2" fill="#8C5A2B"/>`,
  AR: () => `${flagBody("h:#74ACDF,#fff,#74ACDF")}<circle cx="15" cy="10" r="1.8" fill="#F6B40E"/>`,
  CL: () => `<rect width="30" height="20" fill="#fff"/><rect y="10" width="30" height="10" fill="#D52B1E"/><rect width="10" height="10" fill="#0039A6"/>
    <polygon points="${starPts(5, 5, 2.2)}" fill="#fff"/>`,
  ZA: () => `<rect width="30" height="20" fill="#fff"/><rect width="30" height="7.2" fill="#E03C31"/><rect y="12.8" width="30" height="7.2" fill="#001489"/>
    <path d="M0,1.6 12.2,10 0,18.4M12.2,10H30" stroke="#007749" stroke-width="5" fill="none"/><path d="M0,3 10.2,10 0,17Z" fill="#FFB81C"/><path d="M0,4.6 8,10 0,15.4Z" fill="#000"/>`,
  EG: () => `${flagBody("h:#CE1126,#fff,#000")}<circle cx="15" cy="10" r="1.6" fill="#C09300"/>`,
  SA: () => `<rect width="30" height="20" fill="#006C35"/><rect x="7" y="13" width="16" height="1" fill="#fff"/>
    <path d="M8,8h14" stroke="#fff" stroke-width="1.6" stroke-dasharray="1.2 .8"/>`,
  QA: () => `<rect width="30" height="20" fill="#8A1538"/><path d="M0,0${Array.from({ length: 19 }, (_, i) => ` L${i % 2 ? 11.5 : 9},${(i * 20 / 18).toFixed(2)}`).join("")} L0,20Z" fill="#fff"/>`,
  KW: () => `${flagBody("h:#007A3D,#fff,#CE1126")}<path d="M0,0 7,6.67 7,13.33 0,20Z" fill="#000"/>`,
  IR: () => `${flagBody("h:#239F40,#fff,#DA0000")}<circle cx="15" cy="10" r="1.7" fill="none" stroke="#DA0000" stroke-width=".7"/>`,
  PK: () => `<rect width="30" height="20" fill="#01411C"/><rect width="7.5" height="20" fill="#fff"/><circle cx="18.5" cy="10" r="5" fill="#fff"/>
    <circle cx="20" cy="8.7" r="4.4" fill="#01411C"/><polygon points="${starPts(21.6, 7.4, 1.6)}" fill="#fff"/>`,
  BD: () => `<rect width="30" height="20" fill="#006A4E"/><circle cx="13.5" cy="10" r="6" fill="#F42A41"/>`,
  MA: () => `<rect width="30" height="20" fill="#C1272D"/><polygon points="${starPts(15, 10, 4.2)}" fill="none" stroke="#006233" stroke-width=".9"/>`,
  TN: () => `<rect width="30" height="20" fill="#E70013"/><circle cx="15" cy="10" r="5" fill="#fff"/><circle cx="15" cy="10" r="3.7" fill="#E70013"/>
    <circle cx="16" cy="10" r="3" fill="#fff"/><polygon points="${starPts(15.6, 10, 2)}" fill="#E70013"/>`,
  DZ: () => `${flagBody("v:#006233,#fff")}<path d="M17,5.5a5,5 0 1 0 0,9a4,4 0 1 1 0,-9Z" fill="#D21034"/><polygon points="${starPts(17.2, 10, 1.8)}" fill="#D21034"/>`,
  UZ: () => `${flagBody("h:#0099B5,#fff,#1EB53A")}<rect y="6.4" width="30" height=".6" fill="#CE1126"/><rect y="13" width="30" height=".6" fill="#CE1126"/>
    <circle cx="5" cy="3.4" r="2.2" fill="#fff"/><circle cx="5.8" cy="3.4" r="1.9" fill="#0099B5"/>`,
  KG: () => `<rect width="30" height="20" fill="#E8112D"/><circle cx="15" cy="10" r="5" fill="#FFEF00"/><circle cx="15" cy="10" r="3" fill="#E8112D"/>`,
  TM: () => `<rect width="30" height="20" fill="#00843D"/><rect x="5" width="5" height="20" fill="#D22630"/><circle cx="17" cy="4" r="2" fill="#fff"/>
    <circle cx="17.8" cy="4" r="1.7" fill="#00843D"/>`,
  MN: () => `${flagBody("v:#C4272F,#015197,#C4272F")}<rect x="4" y="6" width="2" height="8" fill="#F9CF02"/>`,
  // ── Остальные страны с дата-центрами Cloudflare ──
  CI: "v:#F77F00,#fff,#009E60", MU: "h:#EB2336,#1A206D,#FFD500,#00A551", CR: "h:#002B7F,#fff,#CE1126,#CE1126,#fff,#002B7F",
  RE: "v:#002395,#fff,#ED2939",
  AO: () => `${flagBody("h:#CC092F,#000")}<path d="M17.6,7a4,4 0 1 1-5.4,5.6" stroke="#FFCB00" stroke-width="1.2" fill="none"/><polygon points="${starPts(14.4, 8.4, 1.3)}" fill="#FFCB00"/>`,
  BB: () => `${flagBody("v:#00267F,#FFC726,#00267F")}<path d="M15,5v10M12,6.5q0,3.5 3,3.5q3,0 3-3.5" stroke="#000" stroke-width="1" fill="none"/>`,
  BF: () => `${flagBody("h:#EF2B2D,#009E49")}<polygon points="${starPts(15, 10, 3)}" fill="#FCD116"/>`,
  BH: () => `<rect width="30" height="20" fill="#CE1126"/><path d="M0,0H7.5L10.5,2 7.5,4 10.5,6 7.5,8 10.5,10 7.5,12 10.5,14 7.5,16 10.5,18 7.5,20H0Z" fill="#fff"/>`,
  BN: () => `<rect width="30" height="20" fill="#F7E017"/><path d="M0,3.5 30,14" stroke="#fff" stroke-width="3.4"/><path d="M0,6.8 30,17.3" stroke="#000" stroke-width="3.4"/>
    <circle cx="15" cy="10" r="2.8" fill="none" stroke="#CF1126" stroke-width="1.2"/>`,
  BT: () => `<path d="M0,0H30L0,20Z" fill="#FFD520"/><path d="M30,0V20H0Z" fill="#FF4E12"/><path d="M8.5,13.5q3-6 6.5-3t6.5-3" stroke="#fff" stroke-width="1.6" fill="none"/>`,
  BW: () => `<rect width="30" height="20" fill="#75AADB"/><rect y="7" width="30" height="6" fill="#fff"/><rect y="8.2" width="30" height="3.6" fill="#000"/>`,
  CD: () => `<rect width="30" height="20" fill="#007FFF"/><path d="M0,20 30,0" stroke="#F7D618" stroke-width="7"/><path d="M0,20 30,0" stroke="#CE1021" stroke-width="4.6"/>
    <polygon points="${starPts(6, 5, 3)}" fill="#F7D618"/>`,
  CM: () => `${flagBody("v:#007A5E,#CE1126,#FCD116")}<polygon points="${starPts(15, 10, 2.6)}" fill="#FCD116"/>`,
  DJ: () => `${flagBody("h:#6AB2E7,#12AD2B")}<path d="M0,0 13,10 0,20Z" fill="#fff"/><polygon points="${starPts(4.5, 10, 2)}" fill="#D7141A"/>`,
  DO: () => `<rect width="30" height="20" fill="#fff"/><rect width="13" height="8" fill="#002D62"/><rect x="17" width="13" height="8" fill="#CE1126"/>
    <rect y="12" width="13" height="8" fill="#CE1126"/><rect x="17" y="12" width="13" height="8" fill="#002D62"/>`,
  ET: () => `${flagBody("h:#078930,#FCDD09,#DA121A")}<circle cx="15" cy="10" r="4" fill="#0F47AF"/><polygon points="${starPts(15, 10, 2.7)}" fill="none" stroke="#FCDD09" stroke-width=".6"/>`,
  FJ: () => `<rect width="30" height="20" fill="#68BFE5"/><g transform="scale(.5)">${FLAGS.GB()}</g><rect x="19" y="6" width="6" height="8" rx="1.2" fill="#fff" stroke="#CE1126" stroke-width=".7"/>`,
  GD: () => `<rect width="30" height="20" fill="#CE1126"/><rect x="2.5" y="2.5" width="25" height="15" fill="#007A5E"/><path d="M2.5,2.5H27.5L15,10ZM2.5,17.5H27.5L15,10Z" fill="#FCD116"/>
    <circle cx="15" cy="10" r="2.6" fill="#CE1126"/><polygon points="${starPts(15, 10, 1.8)}" fill="#FCD116"/>`,
  GH: () => `${flagBody("h:#CE1126,#FCD116,#006B3F")}<polygon points="${starPts(15, 10, 2.8)}" fill="#000"/>`,
  GT: () => `${flagBody("v:#4997D0,#fff,#4997D0")}<circle cx="15" cy="10" r="2.6" fill="none" stroke="#6C9F3F" stroke-width="1"/>`,
  GU: () => `<rect width="30" height="20" fill="#C62139"/><rect x="1.2" y="1.2" width="27.6" height="17.6" fill="#00297B"/><ellipse cx="15" cy="10" rx="3.2" ry="5" fill="#6BA4D9" stroke="#C62139" stroke-width=".6"/>`,
  GY: () => `<rect width="30" height="20" fill="#009E49"/><path d="M0,0 30,10 0,20Z" fill="#fff"/><path d="M0,1.2 27.5,10 0,18.8Z" fill="#FCD116"/>
    <path d="M0,0 15,10 0,20Z" fill="#000"/><path d="M0,1.6 13,10 0,18.4Z" fill="#CE1126"/>`,
  HN: () => `${flagBody("h:#0073CF,#fff,#0073CF")}${[[15, 10], [11, 8.4], [11, 11.6], [19, 8.4], [19, 11.6]].map(([x, y]) =>
    `<polygon points="${starPts(x, y, 0.95)}" fill="#0073CF"/>`).join("")}`,
  IQ: () => `${flagBody("h:#CE1126,#fff,#000")}<path d="M10,10h10" stroke="#007A3D" stroke-width="1.4" stroke-dasharray="2 .8"/>`,
  JM: () => `<rect width="30" height="20" fill="#009B3A"/><path d="M0,0 15,10 0,20ZM30,0 15,10 30,20Z" fill="#000"/><path d="M0,0 30,20M30,0 0,20" stroke="#FED100" stroke-width="2.6"/>`,
  JO: () => `${flagBody("h:#000,#fff,#007A3D")}<path d="M0,0 15,10 0,20Z" fill="#CE1126"/><polygon points="${starPts(5, 10, 1.6)}" fill="#fff"/>`,
  KH: () => `${flagBody("h:#032EA1,#E00025,#E00025,#032EA1")}<path d="M10,13.4h10v-1.4h-1.2v-2h-1.4v-1.8h-1.2v-1.8h-1.2v1.8h-1.2v1.8h-1.4v2H10Z" fill="#fff"/>`,
  LA: () => `${flagBody("h:#CE1126,#002868,#002868,#CE1126")}<circle cx="15" cy="10" r="3.2" fill="#fff"/>`,
  LB: () => `${flagBody("h:#ED1C24,#fff,#fff,#ED1C24")}<path d="M15,5.6 19.5,13.4H10.5Z" fill="#00A651"/><rect x="14.4" y="13.4" width="1.2" height="1.2" fill="#00A651"/>`,
  LK: () => `<rect width="30" height="20" fill="#FFBE29"/><rect x="1" y="1" width="3.2" height="18" fill="#00534E"/><rect x="4.2" y="1" width="3.2" height="18" fill="#EB7400"/>
    <rect x="8.4" y="1" width="20.6" height="18" fill="#8D153A"/><path d="M14,14.5q1-6 5-6q3,0 4,3h-2v3Z" fill="#FFBE29"/>`,
  MG: () => `<rect width="30" height="20" fill="#fff"/><rect x="10" width="20" height="10" fill="#FC3D32"/><rect x="10" y="10" width="20" height="10" fill="#007E3A"/>`,
  MO: () => `<rect width="30" height="20" fill="#00785E"/><path d="M11,12.6q4,2.6 8,0q-1-3-4-4.2q-3,1.2-4,4.2Z" fill="#fff"/><polygon points="${starPts(15, 4.4, 1.3)}" fill="#FBD116"/>
    ${[[11.6, 5.6], [18.4, 5.6], [10.2, 7.6], [19.8, 7.6]].map(([x, y]) => `<polygon points="${starPts(x, y, 0.7)}" fill="#FBD116"/>`).join("")}`,
  MV: () => `<rect width="30" height="20" fill="#D21034"/><rect x="7.5" y="5" width="15" height="10" fill="#007E3A"/><circle cx="15.5" cy="10" r="3.2" fill="#fff"/><circle cx="16.7" cy="10" r="2.7" fill="#007E3A"/>`,
  MW: () => `${flagBody("h:#000,#CE1126,#339E35")}<path d="M10.5,6.6a4.5,4.5 0 0 1 9,0Z" fill="#CE1126"/>`,
  MZ: () => `${flagBody("h:#007168,#000,#FCE100")}<rect y="6.2" width="30" height=".9" fill="#fff"/><rect y="12.9" width="30" height=".9" fill="#fff"/>
    <path d="M0,0 12,10 0,20Z" fill="#D21034"/><polygon points="${starPts(4.5, 10, 2)}" fill="#FCE100"/>`,
  NA: () => `<rect width="30" height="20" fill="#009543"/><path d="M0,0H30L0,20Z" fill="#003580"/><path d="M0,20 30,0" stroke="#fff" stroke-width="6"/>
    <path d="M0,20 30,0" stroke="#D21034" stroke-width="4.2"/><circle cx="6" cy="5" r="2.2" fill="#FFCE00"/>`,
  NC: () => `${flagBody("h:#0035AD,#ED4135,#009543")}<circle cx="10" cy="10" r="4.5" fill="#FAE600" stroke="#000" stroke-width=".5"/><rect x="9.4" y="6.6" width="1.2" height="6.8" fill="#000"/>`,
  NP: () => `<path d="M9,1 21,9.5H13.5L21,19H9Z" fill="#DC143C" stroke="#003893" stroke-width="1"/><circle cx="12.3" cy="7" r="1.2" fill="#fff"/><circle cx="12.3" cy="14.6" r="1.4" fill="#fff"/>`,
  OM: () => `${flagBody("h:#fff,#DB161B,#008000")}<rect width="8" height="20" fill="#DB161B"/><path d="M2.5,2.5l3,3M5.5,2.5l-3,3" stroke="#fff" stroke-width=".7"/>`,
  PA: () => `<rect width="30" height="20" fill="#fff"/><rect x="15" width="15" height="10" fill="#DA121A"/><rect y="10" width="15" height="10" fill="#072357"/>
    <polygon points="${starPts(7.5, 5, 2.4)}" fill="#072357"/><polygon points="${starPts(22.5, 15, 2.4)}" fill="#DA121A"/>`,
  PF: () => `${flagBody("h:#CE1126,#fff,#fff,#CE1126")}<circle cx="15" cy="10" r="2.8" fill="#FFCE00"/><rect x="12.2" y="10.6" width="5.6" height="1.6" fill="#0052A5"/>`,
  PR: () => `${flagBody("h:#ED0000,#fff,#ED0000,#fff,#ED0000")}<path d="M0,0 13,10 0,20Z" fill="#0050F0"/><polygon points="${starPts(4.6, 10, 2.2)}" fill="#fff"/>`,
  PS: () => `${flagBody("h:#000,#fff,#007A3D")}<path d="M0,0 13,10 0,20Z" fill="#CE1126"/>`,
  PY: () => `${flagBody("h:#D52B1E,#fff,#0038A8")}<circle cx="15" cy="10" r="2" fill="none" stroke="#0038A8" stroke-width=".6"/>`,
  RW: () => `${flagBody("h:#00A1DE,#00A1DE,#FAD201,#20603D")}<circle cx="24" cy="5" r="2.4" fill="#E5BE01"/>`,
  SN: () => `${flagBody("v:#00853F,#FDEF42,#E31B23")}<polygon points="${starPts(15, 10, 2.6)}" fill="#00853F"/>`,
  SR: () => `<rect width="30" height="20" fill="#B40A2D"/><rect width="30" height="4" fill="#377E3F"/><rect y="16" width="30" height="4" fill="#377E3F"/>
    <rect y="4" width="30" height="2" fill="#fff"/><rect y="14" width="30" height="2" fill="#fff"/><polygon points="${starPts(15, 10, 3)}" fill="#ECC81D"/>`,
  TT: () => `<rect width="30" height="20" fill="#CE1126"/><path d="M0,0 30,20" stroke="#fff" stroke-width="7"/><path d="M0,0 30,20" stroke="#000" stroke-width="5"/>`,
  TZ: () => `<rect width="30" height="20" fill="#00A3DD"/><path d="M0,0H30L0,20Z" fill="#1EB53A"/><path d="M0,20 30,0" stroke="#FCD116" stroke-width="7"/><path d="M0,20 30,0" stroke="#000" stroke-width="5"/>`,
  UG: () => `${flagBody("h:#000,#FCDC04,#D90000,#000,#FCDC04,#D90000")}<circle cx="15" cy="10" r="3" fill="#fff"/>`,
  ZM: () => `<rect width="30" height="20" fill="#198A00"/><rect x="20" y="8" width="3.3" height="12" fill="#DE2010"/><rect x="23.3" y="8" width="3.3" height="12" fill="#000"/>
    <rect x="26.6" y="8" width="3.4" height="12" fill="#EF7D00"/><path d="M21,5q2.3-2 4.5,0q2.3-2 4.5,0" stroke="#EF7D00" stroke-width=".9" fill="none"/>`,
  ZW: () => `${flagBody("h:#006400,#FFD200,#D40000,#000,#D40000,#FFD200,#006400")}<path d="M0,0 12,10 0,20Z" fill="#fff" stroke="#000" stroke-width=".5"/>
    <polygon points="${starPts(4.5, 10, 2)}" fill="#D40000"/>`,
};
const COUNTRY = { NL: "Нидерланды", DE: "Германия", RU: "Россия", LV: "Латвия", LT: "Литва", EE: "Эстония", AT: "Австрия", HU: "Венгрия",
  BG: "Болгария", UA: "Украина", PL: "Польша", LU: "Люксембург", AM: "Армения", ES: "Испания", RS: "Сербия", AZ: "Азербайджан",
  BY: "Беларусь", FR: "Франция", IT: "Италия", BE: "Бельгия", IE: "Ирландия", RO: "Румыния", MD: "Молдова", FI: "Финляндия",
  SE: "Швеция", DK: "Дания", NO: "Норвегия", IS: "Исландия", US: "США", GB: "Великобритания", CH: "Швейцария", JP: "Япония",
  TR: "Турция", KZ: "Казахстан", CZ: "Чехия", CA: "Канада", GE: "Грузия", SG: "Сингапур", PT: "Португалия", IN: "Индия",
  GR: "Греция", IL: "Израиль", AE: "ОАЭ", ID: "Индонезия", MC: "Монако", TH: "Таиланд", NG: "Нигерия", PE: "Перу",
  CO: "Колумбия", EC: "Эквадор", BO: "Боливия", VE: "Венесуэла", TJ: "Таджикистан", KE: "Кения", SK: "Словакия", SI: "Словения",
  HR: "Хорватия", CY: "Кипр", MT: "Мальта", MK: "Северная Македония", ME: "Черногория", BA: "Босния и Герцеговина", AL: "Албания",
  XK: "Косово", CN: "Китай", HK: "Гонконг", TW: "Тайвань", KR: "Южная Корея", VN: "Вьетнам", MY: "Малайзия", PH: "Филиппины",
  AU: "Австралия", NZ: "Новая Зеландия", BR: "Бразилия", MX: "Мексика", AR: "Аргентина", CL: "Чили", ZA: "ЮАР", EG: "Египет",
  SA: "Саудовская Аравия", QA: "Катар", KW: "Кувейт", IR: "Иран", PK: "Пакистан", BD: "Бангладеш", MA: "Марокко", TN: "Тунис",
  DZ: "Алжир", UZ: "Узбекистан", KG: "Киргизия", TM: "Туркменистан", MN: "Монголия",
  AO: "Ангола", BB: "Барбадос", BF: "Буркина-Фасо", BH: "Бахрейн", BN: "Бруней", BT: "Бутан", BW: "Ботсвана", CD: "ДР Конго",
  CI: "Кот-д’Ивуар", CM: "Камерун", CR: "Коста-Рика", DJ: "Джибути", DO: "Доминиканская Республика", ET: "Эфиопия", FJ: "Фиджи",
  GD: "Гренада", GH: "Гана", GT: "Гватемала", GU: "Гуам", GY: "Гайана", HN: "Гондурас", IQ: "Ирак", JM: "Ямайка", JO: "Иордания",
  KH: "Камбоджа", LA: "Лаос", LB: "Ливан", LK: "Шри-Ланка", MG: "Мадагаскар", MO: "Макао", MU: "Маврикий", MV: "Мальдивы",
  MW: "Малави", MZ: "Мозамбик", NA: "Намибия", NC: "Новая Каледония", NP: "Непал", OM: "Оман", PA: "Панама",
  PF: "Французская Полинезия", PR: "Пуэрто-Рико", PS: "Палестина", PY: "Парагвай", RE: "Реюньон", RW: "Руанда", SN: "Сенегал",
  SR: "Суринам", TT: "Тринидад и Тобаго", TZ: "Танзания", UG: "Уганда", ZM: "Замбия", ZW: "Зимбабве" };
function countryName(cc) {
  if (COUNTRY[cc]) return COUNTRY[cc];
  try { if (window.Intl && Intl.DisplayNames) return new Intl.DisplayNames(["ru"], { type: "region" }).of(cc) || cc; } catch (_) { /* старый движок */ }
  return cc;
}
function starPts(cx, cy, R) {
  const p = [];
  for (let i = 0; i < 10; i++) {
    const r = i % 2 ? R * 0.4 : R, a = Math.PI / 5 * i - Math.PI / 2;
    p.push(`${(cx + r * Math.cos(a)).toFixed(2)},${(cy + r * Math.sin(a)).toFixed(2)}`);
  }
  return p.join(" ");
}
function flagBody(f) {
  if (typeof f === "function") return f();
  const [k, list] = f.split(":"), c = list.split(","), n = c.length;
  // Полосы внахлёст на долю пикселя: без светлых щелей между ними при масштабе
  if (k === "h") return c.map((col, i) => `<rect y="${(20 * i / n).toFixed(2)}" width="30" height="${(20 / n + 0.1).toFixed(2)}" fill="${col}"/>`).join("");
  if (k === "v") return c.map((col, i) => `<rect x="${(30 * i / n).toFixed(2)}" width="${(30 / n + 0.1).toFixed(2)}" height="20" fill="${col}"/>`).join("");
  return `<rect width="30" height="20" fill="${c[0]}"/><rect x="8" width="5" height="20" fill="${c[1]}"/><rect y="7.5" width="30" height="5" fill="${c[1]}"/>`
    + (c[2] ? `<rect x="9.25" width="2.5" height="20" fill="${c[2]}"/><rect y="8.75" width="30" height="2.5" fill="${c[2]}"/>` : "");
}
function flagEl(cc, w) {
  if (!FLAGS[cc]) return null;
  const el = svg("svg", { class: "flag", viewBox: "0 0 30 20", width: w, height: Math.round(w * 2 / 3), role: "img", "aria-label": countryName(cc) });
  el.innerHTML = flagBody(FLAGS[cc]);
  return el;
}
// Подробные рисунки для полотна на «Обзоре»: на значке в шапке такое не разглядеть, крупно — видно.
// Остальные страны полотно берёт из FLAGS
const FLAGS_BIG = (() => {
  const f = (x) => +x.toFixed(3), R = (x, y, w, h, c) => `<rect x="${f(x)}" y="${f(y)}" width="${f(w)}" height="${f(h)}" fill="${c}"/>`, O = (x, y, r, c, o = "") => `<circle cx="${f(x)}" cy="${f(y)}" r="${f(r)}" fill="${c}" ${o}/>`;
  const at = (x, y, r, a) => [f(x + r * Math.sin(a)), f(y - r * Math.cos(a))], P = (pts, c, o = "") => `<path d="M${pts.map((q) => q.join()).join("L")}Z" fill="${c}" ${o}/>`;
  const star = (x, y, r, c, a = 0, n = 5, k = 0.382) => P(Array.from({ length: n * 2 }, (_, i) => at(x, y, i % 2 ? r * k : r, a + Math.PI * i / n)), c);
  const rays = (x, y, r1, r2, n, w, c, a0 = 0) => Array.from({ length: n }, (_, i) => { const a = a0 + 2 * Math.PI * i / n; return P([at(x, y, r1, a - w), at(x, y, r2, a), at(x, y, r1, a + w)], c); }).join("");
  const flip = (half) => half.concat(half.slice().reverse().map(([x, y]) => [-x, y])), G = (t, s) => `<g transform="${t}">${s}</g>`, moon = (x, y, r, dx, r2, c, bg) => O(x, y, r, c) + O(x + dx, y, r2, bg);
  const Y = "#FFD500";
  return {
    US: () => { let s = R(0, 0, 30, 20, "#fff"); for (let i = 0; i < 13; i += 2) s += R(0, 20 * i / 13, 30, 20 / 13, "#B31942"); const w = 13.2, h = 20 * 7 / 13; s += R(0, 0, w, h, "#0A3161"); for (let r = 0; r < 9; r++) for (let c = r % 2; c < 11; c += 2) s += star(w * (c + 1) / 12, h * (r + 1) / 10, 0.62, "#fff"); return s; },
    CA: () => R(0, 0, 30, 20, "#fff") + R(0, 0, 7.5, 20, "#D80621") + R(22.5, 0, 7.5, 20, "#D80621") + G("translate(15 10.2) scale(.72)", P(flip([[0, -10], [1.75, -6.75], [3.65, -7.75], [2.65, -2.5], [5.2, -5.1], [5.75, -3.75], [8.7, -4.3], [7.7, -1.25], [9.1, -0.55], [4.35, 3.35], [4.9, 5.3], [0.45, 4.55], [0.62, 9.4]]), "#D80621", 'stroke="#D80621" stroke-width=".5" stroke-linejoin="round"')),
    GE: () => { const q = (x, y) => G(`translate(${x} ${y}) scale(1.05)`, [0, 90, 180, 270].map((a) => `<path d="M-.32,-.32C-.5,-1.1 -.62,-1.5 -.85,-2L.85,-2C.62,-1.5 .5,-1.1 .32,-.32Z" transform="rotate(${a})" fill="#F00"/>`).join("") + R(-0.4, -0.4, 0.8, 0.8, "#F00")); return R(0, 0, 30, 20, "#fff") + R(13, 0, 4, 20, "#F00") + R(0, 8, 30, 4, "#F00") + q(6.5, 4) + q(23.5, 4) + q(6.5, 16) + q(23.5, 16); },
    SG: () => R(0, 0, 30, 20, "#fff") + R(0, 0, 30, 10, "#EE2536") + moon(6.3, 5, 3.65, 1.35, 3.65, "#fff", "#EE2536") + [0, 1, 2, 3, 4].map((i) => { const [x, y] = at(8.6, 5.1, 1.95, 2 * Math.PI * i / 5); return star(x, y, 0.82, "#fff"); }).join(""),
    KZ: () => { const G1 = "#FFEC2D"; let s = R(0, 0, 30, 20, "#00ABC2") + O(16, 8, 3, G1) + Array.from({ length: 32 }, (_, i) => `<path d="M0,-3.25C.34,-3.7 .3,-4.2 0,-4.75C-.3,-4.2 -.34,-3.7 0,-3.25Z" transform="translate(16 8) rotate(${i * 11.25})" fill="${G1}"/>`).join("");
      const w = "M0,1.9C-.5,1.9 -.8,2.2 -1.3,2.05C-2.6,1.7 -4.1,1.2 -5.2,-.2C-5.9,-1.1 -6.3,-2.3 -6.3,-3.6C-5.5,-2.1 -4.6,-1.2 -3.6,-.7C-2.6,-.2 -1.6,0 -.9,.1C-.7,-.4 -.3,-.6 0,-.6Z";
      s += G("translate(16 12.4)", `<path d="${w}" fill="${G1}"/><path d="${w}" transform="scale(-1 1)" fill="${G1}"/><path d="M-1.1,1.7L-1.5,3.5L-.6,3.1L0,3.8L.6,3.1L1.5,3.5L1.1,1.7Z" fill="${G1}"/>`);
      for (let i = 0; i < 5; i++) s += G(`translate(1.55 ${2 + i * 4})`, `<path d="M0,-1.75L.62,-.95L0,-.15L-.62,-.95ZM-.85,.15C-.85,1 -.3,1.2 0,1.75C.3,1.2 .85,1 .85,.15C.55,.6 .3,.55 0,.2C-.3,.55 -.55,.6 -.85,.15Z" fill="${G1}"/>`); return s; },
    HK: () => R(0, 0, 30, 20, "#DE2910") + [0, 1, 2, 3, 4].map((i) => G(`translate(15 10.2) rotate(${i * 72})`, `<path d="M.15,-.7C-1.9,-1.7 -2.75,-3.7 -1.7,-5.3C-1,-6.35 .6,-6.7 1.75,-5.75C.95,-5.1 2.2,-4.4 1.5,-3.2C1,-2.3 .2,-1.9 .15,-.7Z" fill="#fff"/><path d="M.05,-1.2C-.9,-2.1 -.95,-3 -.55,-3.75" fill="none" stroke="#DE2910" stroke-width=".17"/>${star(-0.42, -4.25, 0.5, "#DE2910", 0.2)}`)).join(""),
    KR: () => { const bar = (y, cut) => (cut ? R(-2.5, y, 2.29, 0.833, "#000") + R(0.21, y, 2.29, 0.833, "#000") : R(-2.5, y, 5, 0.833, "#000")), tri = (x, y, a, c) => G(`translate(${x} ${y}) rotate(${a})`, c.map((q, i) => bar(-1.667 + i * 1.25, q)).join(""));
      return R(0, 0, 30, 20, "#fff") + G("translate(15 10) rotate(33.69)", O(0, 0, 5, "#0047A0") + `<path d="M-5,0A5,5 0 0 1 5,0A2.5,2.5 0 0 0 0,0A2.5,2.5 0 0 1 -5,0Z" fill="#CD2E3A"/>`) + tri(5, 3.33, -56.31, [0, 0, 0]) + tri(25, 3.33, 56.31, [1, 0, 1]) + tri(5, 16.67, 56.31, [0, 1, 0]) + tri(25, 16.67, -56.31, [1, 1, 1]); },
    IN: () => R(0, 0, 30, 6.7, "#FF9933") + R(0, 6.67, 30, 6.7, "#fff") + R(0, 13.33, 30, 6.67, "#138808") + O(15, 10, 2.75, "none", 'stroke="#000080" stroke-width=".42"') + O(15, 10, 0.55, "#000080") + rays(15, 10, 0.4, 2.75, 24, 0.3, "#000080") + rays(15, 10, 2.6, 2.05, 24, 0.045, "#000080", Math.PI / 24),
    UZ: () => { let s = R(0, 0, 30, 6.3, "#0099B5") + R(0, 6.3, 30, 0.5, "#CE1126") + R(0, 6.8, 30, 6.4, "#fff") + R(0, 13.2, 30, 0.5, "#CE1126") + R(0, 13.7, 30, 6.3, "#1EB53A") + moon(4.2, 3.15, 2.35, 0.75, 2.35, "#fff", "#0099B5"); [3, 4, 5].forEach((n, r) => { for (let i = 0; i < n; i++) s += star(14.2 - (n - 1 - i) * 1.55, 1.35 + r * 1.8, 0.62, "#fff"); }); return s; },
    TW: () => R(0, 0, 30, 20, "#FE0000") + R(0, 0, 15, 10, "#000095") + rays(7.5, 5, 2.1, 3.75, 12, 0.2618, "#fff") + O(7.5, 5, 2.13, "#000095") + O(7.5, 5, 1.875, "#fff"),
    MY: () => { let s = R(0, 0, 30, 20, "#fff"); for (let i = 0; i < 14; i += 2) s += R(0, 20 * i / 14, 30, 20 / 14, "#CC0001"); return s + R(0, 0, 15, 20 * 8 / 14, "#010066") + moon(5.6, 5.7, 3.9, 1.1, 3.45, Y, "#010066") + star(9.9, 5.7, 2.85, Y, 0, 14, 0.52); },
    AR: () => { let s = R(0, 0, 30, 20, "#fff") + R(0, 0, 30, 6.67, "#6CACE4") + R(0, 13.33, 30, 6.67, "#6CACE4") + rays(15, 10, 1.3, 2.95, 16, 0.13, "#F6B40E") + rays(15, 10, 1.3, 2.55, 16, 0.11, "#D59A12", Math.PI / 16); return s + O(15, 10, 1.4, "#F6B40E", 'stroke="#85340A" stroke-width=".12"') + O(14.5, 9.75, 0.17, "#85340A") + O(15.5, 9.75, 0.17, "#85340A") + '<path d="M14.6,10.6H15.4" fill="none" stroke="#85340A" stroke-width=".15"/>'; },
    PH: () => R(0, 0, 30, 10, "#0038A8") + R(0, 10, 30, 10, "#CE1126") + P([[0, 0], [17.3, 10], [0, 20]], "#fff") + [0, 1, 2, 3, 4, 5, 6, 7].map((i) => G(`translate(5.8 10) rotate(${i * 45})`, P([[-0.28, -1.5], [-0.28, -3.7], [0, -3.95], [0.28, -3.7], [0.28, -1.5]], "#FCD116") + P([[-0.75, -1.4], [-0.62, -3.1], [-0.42, -1.4]], "#FCD116") + P([[0.75, -1.4], [0.62, -3.1], [0.42, -1.4]], "#FCD116"))).join("") + O(5.8, 10, 1.75, "#FCD116") + star(1.6, 2.9, 0.95, "#FCD116", 0.5) + star(1.6, 17.1, 0.95, "#FCD116", 2.6) + star(15, 10, 0.95, "#FCD116", 1.57),
    BR: () => R(0, 0, 30, 20, "#009739") + P([[2.6, 10], [15, 1.7], [27.4, 10], [15, 18.3]], "#FEDD00") + O(15, 10, 5, "#012169") + '<clipPath id="brc"><circle cx="15" cy="10" r="5"/></clipPath><path d="M9.6,8.9Q15.6,7.9 20.4,12.1" fill="none" stroke="#fff" stroke-width=".95" clip-path="url(#brc)"/>' + [[16.4, 7.3, 0.28], [11.3, 11, 0.42], [12.1, 12.1, 0.3], [11.7, 13, 0.24], [13.3, 11.6, 0.24], [13.9, 12.9, 0.3], [15, 11.4, 0.36], [15, 13.4, 0.36], [14.2, 12.2, 0.26], [15.75, 12.35, 0.3], [15.3, 12.8, 0.18], [15, 14.3, 0.18], [16.8, 13.1, 0.3], [17.4, 12.5, 0.26], [18, 12.1, 0.3], [18.5, 12.7, 0.36], [18.1, 13.2, 0.28], [17.5, 13.8, 0.28], [18.6, 11.8, 0.22]].map(([x, y, r]) => star(x, y, r, "#fff")).join(""),
    PT: () => { const y = "#FFE900"; let s = R(0, 0, 12, 20, "#046A38") + R(12, 0, 18, 20, "#DA291C") + O(12, 10, 4.7, "none", `stroke="${y}" stroke-width=".55"`) + `<g fill="none" stroke="${y}" stroke-width=".48"><ellipse cx="12" cy="10" rx="4.7" ry="1.7"/><ellipse cx="12" cy="10" rx="4.7" ry="1.6" transform="rotate(38 12 10)"/><ellipse cx="12" cy="10" rx="2.2" ry="4.7"/><path d="M8,7.4Q12,8.9 16,7.4M8,12.6Q12,11.1 16,12.6"/></g>`; const sh = (w, h) => `M${12 - w},${10 - h}H${12 + w}V${10 + h * 0.2}A${w},${w} 0 0 1 ${12 - w},${10 + h * 0.2}Z`; s += `<path d="${sh(2.7, 3.1)}" fill="#DA291C" stroke="#fff" stroke-width=".2"/><path d="${sh(1.75, 2.05)}" fill="#fff"/>`; [[0, 0], [0, -1.3], [0, 1.25], [-1.05, 0], [1.05, 0]].forEach(([x, z]) => { s += `<path d="M${12 + x - 0.38},${9.9 + z - 0.45}h.76v.5a.38,.38 0 0 1 -.76,0Z" fill="#003DA5"/>`; }); [[-2.2, -2.5], [0, -2.6], [2.2, -2.5], [-2.2, -0.2], [2.2, -0.2], [-1.6, 1.9], [1.6, 1.9]].forEach(([x, z]) => { s += R(12 + x - 0.28, 10 + z - 0.32, 0.56, 0.64, y); }); return s; },
    HR: () => { let s = R(0, 0, 30, 6.7, "#FF0000") + R(0, 6.67, 30, 6.7, "#fff") + R(0, 13.33, 30, 6.67, "#171796") + '<clipPath id="hrc"><path d="M11.75,5.6H18.25V11.2A3.25,3.5 0 0 1 11.75,11.2Z"/></clipPath><g clip-path="url(#hrc)">'; for (let r = 0; r < 6; r++) for (let c = 0; c < 5; c++) s += R(11.75 + c * 1.3, 5.6 + r * 1.55, 1.32, 1.57, (r + c) % 2 ? "#fff" : "#FF0000"); s += '</g><path d="M11.75,5.6H18.25V11.2A3.25,3.5 0 0 1 11.75,11.2Z" fill="none" stroke="#FF0000" stroke-width=".22"/>'; ["#6CB9E6", "#171796", "#6CB9E6", "#171796", "#6CB9E6"].forEach((c, i) => { const x = 11.75 + i * 1.3, d = Math.abs(i - 2) * 0.12; s += `<path d="M${f(x)},5.6L${f(x - (2 - i) * 0.07)},${f(3.75 + d)}L${f(x + 0.65)},${f(3.45 + d)}L${f(x + 1.3 + (i - 2) * 0.07)},${f(3.75 + d)}L${f(x + 1.3)},5.6Z" fill="${c}" stroke="#fff" stroke-width=".12"/>`; }); return s + star(12.4, 4.7, 0.42, "#FFD500", 0, 6, 0.5) + R(13.1, 4.2, 1.2, 0.28, "#FF0000") + R(13.1, 4.85, 1.2, 0.28, "#FF0000") + O(15, 4.6, 0.32, "#FFD500") + O(16.3, 4.6, 0.32, "#FFD500") + R(16.98, 4.55, 1.2, 0.35, "#FF0000"); },
    MD: () => { const b = "#8C4A1E", w = "M-.9,-1.6C-1.6,-3.2 -3.1,-3.9 -4.4,-3.5C-4.1,-3 -4.6,-2.6 -4.9,-2.3C-4.3,-2 -4.7,-1.3 -4.9,-.9C-4.2,-.8 -4.4,0 -4.5,.5C-3.8,.4 -3.8,1.1 -3.7,1.6C-3.1,1.3 -2.8,1.9 -2.6,2.3C-2.2,1.8 -1.4,1.7 -.9,1.2Z"; return R(0, 0, 10.1, 20, "#0046AE") + R(10, 0, 10.1, 20, "#FFD200") + R(20, 0, 10, 20, "#CC092F") + G("translate(15 10.3) scale(.98)", `<path d="${w}" fill="${b}"/><path d="${w}" transform="scale(-1 1)" fill="${b}"/><path d="M-1,-2C-1,-3.6 -.9,-4.3 -.2,-4.7C.3,-5 .9,-4.8 1,-4.3L1.7,-4L.9,-3.7C.9,-3 1,-2.6 1,-2L1,2.4L1.5,4.6L.5,4.1L0,4.9L-.5,4.1L-1.5,4.6L-1,2.4Z" fill="${b}"/><path d="M2.1,-5V-3.3M1.6,-4.5H2.6" stroke="${b}" stroke-width=".28"/><path d="M-1.75,-1.7H1.75V.1H-1.75Z" fill="#CC092F"/><path d="M-1.75,.1H1.75V1.4Q1.5,2.6 0,3.2Q-1.5,2.6 -1.75,1.4Z" fill="#0046AE"/><path d="M-.6,-.1L-1.05,-1.2L-.35,-.75H.35L1.05,-1.2L.6,-.1L.35,1.5L0,1.8L-.35,1.5Z" fill="#FFD200"/>${star(0, -1.2, 0.32, "#FFD200")}`); },
  };
})();

// ── Флаг страны полотном: фон шапки и заголовка «Обзора» ──
// Рисунок — в родных пропорциях, в стороны продолжаются цвета его краёв: ничего не растянуто и не
// обрезано. Ткань рисует видеокарта, холст один на все виды; без неё — та же картинка без движения.
// Яркость — в «Теме», у тёмной и светлой темы своя
const cloth = (() => {
  // Рельеф из трёх волн, свет — по наклону складки. L — где кончается текст (под ним яркое приглушается),
  // F — откуда и докуда полосы размываются вбок, G — место рисунка в полосе
  const FS = `#ifdef GL_FRAGMENT_PRECISION_HIGH
    precision highp float;
    #else
    precision mediump float;
    #endif
    varying vec2 p; uniform sampler2D t; uniform float T, N; uniform vec2 L, F; uniform vec3 G;
    vec3 tx(vec2 w, float m) { return texture2D(t, clamp(w, .004, .996), m).rgb; }
    float wave(vec2 q) { return (.55 * sin(q.x * 6.2 - T * 2.1 + q.y * 1.7) + .3 * sin(q.x * 10.7 - T * 3.1 - q.y * 2.3 + 1.3)
      + .15 * sin(q.x * 17. + q.y * 4.6 - T * 4.4)) * mix(1., smoothstep(-.02, .5, q.x), .2); }
    void main() {
      float e = .01, h = wave(p), dx = (wave(p + vec2(e, 0.)) - h) / e, dy = (wave(p + vec2(0., e)) - h) / e, A = .056 + .014 * sin(T * .41);
      vec2 uv = p + vec2(dx * A * .035 * min(1., 3.2 / G.y), h * A), w = vec2((uv.x - G.x) * G.y, uv.y * G.z);
      vec3 c = tx(w, -.4);
      float g = F.y > 0. ? .46 * smoothstep(F.x, F.y, p.x) : 0.;
      if (g > .003) {
        vec3 a = vec3(0.); float n = 0.;
        for (int i = -8; i <= 8; i++) { float z = float(i) / 8., k = exp(-3. * z * z); a += tx(w + vec2(0., z * g), 3.5 * min(1., g * 6.)) * k; n += k; }
        c = a / n;
      }
      float l = (dx * .075 + dy * .05) * 1.4;
      c = clamp(c * (1. - .5 * (1. - exp(min(l, 0.) * 2.3))) + max(l, 0.) * (.16 + .3 * c), 0., 1.);
      float k = smoothstep(L.x, L.y, p.x), y = dot(c * c, vec3(.2126, .7152, .0722));
      if (N > .5) { float m = mix(.1, 1., k); if (y > m) c *= sqrt(m / y); }
      else { float a = sqrt(y), z = sqrt(mix(.8, 0., k)); if (a < z) c = mix(c, vec3(1.), (z - a) / (1. - a)); }
      float al = 1. - smoothstep(.87, 1., w.y);
      gl_FragColor = vec4(c * al, al);
    }`;
  const VS = "attribute vec2 a; varying vec2 p; void main() { p = vec2(a.x * .5 + .5, .5 - a.y * .5); gl_Position = vec4(a, 0., 1.); }";
  const night = () => themeNow() === "dark", still = () => !!window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  let gl = null, glc = null, U = {}, tried = false, tex = {}, views = [], raf = 0, last = 0, T = 3, lag = 33, weak = false;
  function init() {
    if (tried) return;
    tried = true;
    try {
      glc = document.createElement("canvas");
      gl = glc.getContext("webgl", { premultipliedAlpha: true, alpha: true, antialias: false });
      if (!gl) return;
      const sh = (kind, src) => { const o = gl.createShader(kind); gl.shaderSource(o, src); gl.compileShader(o);
        if (!gl.getShaderParameter(o, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(o) || "shader"); return o; };
      const pr = gl.createProgram();
      gl.attachShader(pr, sh(gl.VERTEX_SHADER, VS)); gl.attachShader(pr, sh(gl.FRAGMENT_SHADER, FS)); gl.linkProgram(pr);
      if (!gl.getProgramParameter(pr, gl.LINK_STATUS)) throw new Error("link");
      gl.useProgram(pr);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
      const at = gl.getAttribLocation(pr, "a");
      gl.enableVertexAttribArray(at); gl.vertexAttribPointer(at, 2, gl.FLOAT, false, 0, 0);
      "TNLFG".split("").forEach((k) => { U[k] = gl.getUniformLocation(pr, k); });
      // Система забрала видеокарту (сон, много вкладок): картинки пересоздаются с новым холстом
      glc.addEventListener("webglcontextlost", () => { gl = null; tex = {}; tried = false; kick(true); });
    } catch (_) { gl = null; }
  }
  function texture(cc) {
    if (tex[cc]) return tex[cc];
    const o = (tex[cc] = { ok: false, cv: document.createElement("canvas"), t: null }), im = new Image();
    im.onload = () => {
      o.cv.width = 1024; o.cv.height = 512;
      o.cv.getContext("2d").drawImage(im, 0, 0, 1024, 512);
      if (gl) {
        o.t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, o.t);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, o.cv);
        // Стороны — степени двойки: иначе уменьшенных копий не сделать, и края рисунка на ПК рябят
        gl.generateMipmap(gl.TEXTURE_2D);
        [[gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]
          .forEach(([k, v]) => gl.texParameteri(gl.TEXTURE_2D, k, v));
      }
      o.ok = true; kick(true);
    };
    im.src = "data:image/svg+xml," + encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 30 20" width="768" height="512">`
      + `${FLAGS_BIG[cc] ? FLAGS_BIG[cc]() : flagBody(FLAGS[cc])}</svg>`);
    return o;
  }
  // Вид — обычный холст: кадр ему приносит общий рисовальщик; не виден — не рисуется
  const io = window.IntersectionObserver ? new IntersectionObserver((xs) => {
    xs.forEach((x) => { const v = views.find((q) => q.cv === x.target); if (v) v.see = x.isIntersecting; });
    kick();
  }) : null;
  // w, z — размер холста; b — высота полосы флага; nx — левый край рисунка; tx — правый край текста; far — где полотно кончается (ПК)
  function view(cv, cc, w, z, b, nx, tx, far) {
    const d = Math.min(2, (window.devicePixelRatio || 1) * zoomK()), nw = b * 1.5;
    cv.width = Math.round(w * d); cv.height = Math.round(z * d);
    cv.style.width = w + "px"; cv.style.height = z + "px";
    cv.style.setProperty("--tx", Math.round(tx) + "px");
    if (far) { cv.style.setProperty("--e1", Math.round(nx + nw * 0.7) + "px"); cv.style.setProperty("--e2", Math.round(far) + "px"); }
    const v = { cv, cc, g: cv.getContext("2d"), see: true, dirty: true, nx: nx / w, nw: nw / w, G: [nx / w, w / nw, z / b],
      L: [(tx - 30) / w, (tx + 70) / w], F: far ? [(nx + nw * 0.8) / w, far / w] : [0, 0] };
    views = views.filter((q) => q.cv !== cv).concat([v]);
    if (io) io.observe(cv);
    kick(true);
  }
  function paint(v) {
    const t = texture(v.cc), W = v.cv.width, Y = v.cv.height, g = v.g;
    if (!t.ok) return;
    g.clearRect(0, 0, W, Y);
    if (gl && t.t) {
      if (glc.width !== W || glc.height !== Y) { glc.width = W; glc.height = Y; }
      gl.viewport(0, 0, W, Y); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT); gl.bindTexture(gl.TEXTURE_2D, t.t);
      gl.uniform1f(U.T, T); gl.uniform1f(U.N, night() ? 1 : 0);
      gl.uniform2f(U.L, v.L[0], v.L[1]); gl.uniform2f(U.F, v.F[0], v.F[1]); gl.uniform3f(U.G, v.G[0], v.G[1], v.G[2]);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      g.drawImage(glc, 0, 0);
      return;
    }
    // Без видеокарты: рисунок на месте, края продолжены, под текстом — тон фона
    const b = Y / v.G[2], x = v.nx * W, w = v.nw * W;
    if (x > 0) g.drawImage(t.cv, 0, 0, 2, 512, 0, 0, x + 1, b);
    if (x + w < W) g.drawImage(t.cv, 1022, 0, 2, 512, x + w - 1, 0, W - x - w + 1, b);
    g.drawImage(t.cv, x, 0, w, b);
    const s = g.createLinearGradient(v.L[0] * W, 0, v.L[1] * W, 0), c = night() ? "0, 0, 0" : "255, 255, 255";
    s.addColorStop(0, `rgba(${c}, .6)`); s.addColorStop(1, `rgba(${c}, 0)`);
    g.fillStyle = s; g.fillRect(0, 0, W, b);
  }
  function kick(all) {
    if (all) views.forEach((v) => { v.dirty = true; });
    if (!raf) raf = requestAnimationFrame(loop);
  }
  function loop(now) {
    raf = 0;
    views = views.filter((v) => document.documentElement.contains(v.cv) || (io && io.unobserve(v.cv), false));
    const act = clothPct() > 0 ? views.filter((v) => v.see) : [];
    if (!act.length) { last = 0; return; }
    init();
    const go = !!gl && !weak && !still(), dt = last ? now - last : 33;
    // Около 30 кадров в секунду: волне хватает, батарее легче
    if (dt > 30 || act.some((v) => v.dirty)) {
      if (go) T += Math.min(dt, 60) / 1000;
      // Машина без видеокарты (виртуалка, удалённый стол) не тянет — флаг замирает и панель не тормозит
      if (go && last && dt < 400) { lag += (dt - lag) * 0.06; if (lag > 64) weak = true; }
      last = now;
      act.forEach((v) => { if (go || v.dirty) paint(v); if (texture(v.cc).ok) v.dirty = false; });
    }
    if (go) raf = requestAnimationFrame(loop);
  }

  // ── Место на «Обзоре»: от верха страницы до низа заголовка ──
  const bg = h("div", { id: "cloth", "aria-hidden": "true" }), H = document.documentElement;
  let key = "", soon = false;
  const country = () => { const cc = (S.status && S.status.country) || ""; return FLAGS[cc] ? cc : ""; };
  function top() { H.classList.toggle("cloth-top", !!key && window.scrollY < 6); }
  function sync() {
    soon = false;
    const cc = country(), hd = inApp() && root.dataset.path === "/" ? root.querySelector(".head") : null, h1 = hd && hd.querySelector("h1"), eb = hd && hd.querySelector(".eyebrow");
    let need = "";
    if (cc && h1 && clothPct() > 0) {
      if (!document.body.contains(bg)) document.body.insertBefore(bg, document.body.firstChild);
      const k = zoomRect(), o = bg.getBoundingClientRect(), W = bg.clientWidth, // Приписка «· обновляю…» у даты — на секунду: рисунок из-за неё не сдвигается
        box = (el) => { const q = document.createRange(), n = el.textContent.indexOf(" · обновляю"); q.selectNodeContents(el);
          if (n > 0 && el.firstChild.nodeType === 3 && el.firstChild.length >= n) q.setEnd(el.firstChild, n);
          return q.getBoundingClientRect(); };
      const t = box(h1), e = eb ? box(eb) : t, tx = Math.round((Math.max(t.right, e.right) - o.left) / k), pc = H.clientWidth > 720;
      // Нижний край колышется над подписью и её не задевает
      const b = Math.round((Math.max(t.bottom - 9 * k, e.bottom - 6 * k) - o.top) / k), z = b + 12, nw = b * 1.5;
      need = [cc, themeNow(), zoomK(), W, tx, b].join("|");
      if (need !== key) {
        // Справа — кнопки шапки: рисунок стоит между ними и текстом
        const nx = pc ? tx + 70 : Math.min(W - nw, Math.max(W - nw - 66, tx + 6)), far = pc ? Math.min(W, nx + nw + 640) : 0, cv = h("canvas", {});
        bg.style.height = z + "px";
        bg.replaceChildren(cv);
        view(cv, cc, far || W, z, b, nx, tx, far);
      }
    }
    key = need;
    H.classList.toggle("cloth", !!need);
    bg.classList.toggle("bad", srvPulse(S.status || {}) === "bad");
    top();
    if (need) kick();
  }
  const plan = () => { if (!soon) { soon = true; Promise.resolve().then(sync); } };
  window.addEventListener("scroll", top, { passive: true });
  window.addEventListener("resize", plan);
  window.addEventListener("awg-look", () => { plan(); kick(true); });
  // Шрифт панели подгрузился — заголовок стал другой ширины
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(plan);
  return { plan, view, country };
})();
// Образец в «Теме»: на телефоне окно закрывает «Обзор», яркость видно здесь
function clothPreview() {
  const cc = cloth.country();
  if (!cc) return h("div", { class: "muted small" }, "Страна сервера не определена — флага нет.");
  const cv = h("canvas", {}), el = h("div", { class: "clothp", "data-name": "cloth-prev", "aria-hidden": "true" }, cv, h("div", { class: "eyebrow" }, countryName(cc)), h("b", {}, "Всё работает"));
  Promise.resolve().then(() => { const w = el.clientWidth; if (w) cloth.view(cv, cc, w, 84, 78, w - 78 * 1.5 - 14, 126, 0); });
  return el;
}
// Страна сервера вручную: геобазы бывают дружно неправы (сервер в Вене, а адрес
// «нидерландский»). «Автоматически» — снова по геосервисам; выбор хранит awg2,
// поэтому он один для бота, Mini App и веб-панели
function pickCountry() {
  const st = S.status || {}, auto = st.country_auto || "", manual = !!st.country_manual, cur = manual ? st.country : "";
  const votes = String(st.country_votes || "").split(",").filter(Boolean).map((v) => v.replace("=", " × ")).join(", ");
  const codes = Object.keys(FLAGS).sort((a, b) => countryName(a).localeCompare(countryName(b), "ru"));
  const list = h("div", { class: "cpick" });
  const q = h("input", { type: "search", placeholder: "Поиск страны", autocomplete: "off", "aria-label": "Поиск страны" });
  let close = null;
  const choose = (btn, code) => busy(btn, async () => {
    await call("country", "set", code);
    await refreshStatus();
    haptic(); toast(code === "auto" ? "Страна — по геосервисам" : "Страна: " + countryName(code));
    close();
  });
  const item = (code, label, on, pic) => h("button", { class: "cpi" + (on ? " on" : ""), "data-cc": code,
    onclick: (ev) => choose(ev.currentTarget, code) }, pic, h("span", {}, label), on ? icon("check") : null);
  const draw = () => {
    const s = q.value.trim().toLowerCase();
    const hits = codes.filter((c) => !s || countryName(c).toLowerCase().indexOf(s) >= 0 || c.toLowerCase() === s);
    list.replaceChildren(...[
      s ? null : item("auto", "Автоматически — по геосервисам" + (auto ? ` (${countryName(auto)})` : ""), !manual, icon("globe")),
      ...hits.map((c) => item(c, countryName(c), c === cur, flagEl(c, 24))),
      hits.length ? null : h("div", { class: "muted small", style: "padding:8px 4px" }, "Ничего не нашлось")].filter(Boolean));
  };
  q.oninput = draw;
  draw();
  const box = h("div", { class: "sheet cpicker", "aria-label": "Страна сервера", "data-name": "country-pick" },
    h("h3", {}, "Страна сервера"),
    h("div", { class: "muted small", style: "margin:0 4px 10px" },
      auto ? `По геосервисам: ${countryName(auto)}` + (votes ? ` (голоса: ${votes})` : "") : "Геосервисы страну пока не определили"),
    q, list,
    h("button", { class: "muted", onclick: (ev) => busy(ev.currentTarget, async () => {
      const d = await call("country", "refresh") || {};
      await refreshStatus();
      haptic(); toast(d.country_auto ? "По геосервисам: " + countryName(d.country_auto) : "Геосервисы не ответили");
      close();
    }) }, icon("refresh-cw"), "Спросить геосервисы заново"),
    h("button", { class: "muted", onclick: () => close() }, "Отмена"));
  close = sheetOpen(box);
}

const srvState = (st) => { const s = st.server || {}; return !s.exists ? "сервер не создан" : s.up ? "awg0 работает" : "awg0 не поднят"; };
const srvPulse = (st) => { const s = st.server || {}; return !s.exists ? "off" : s.up ? "" : "bad"; };

// О сервере: страна, имя, адрес, awg0, протокол, аптайм, версия. На ПК — окно
// под флагом, на телефоне — лист снизу. «Скрыть адрес» — тут же, окно не закрывается
function serverInfo(anchor) {
  closeMore(); closePal();
  const row = (k, v, cls) => h("div", { class: "sir" }, h("span", {}, k), h("b", { class: cls || null, title: v }, v));
  let close = null;
  const box = h("div", { class: "sheet sinfo", "aria-label": "О сервере", "data-name": "server-info" });
  const fill = () => {
    const st = S.status || {}, s = st.server || {}, cc = st.country || "", hide = srvHidden(), up = uptimeParts(st.uptime);
    box.replaceChildren(
      // Страна — кнопкой: геобазы бывают неправы, её можно выбрать вручную
      h("button", { class: "sih", "aria-label": "Страна сервера — выбрать", "data-name": "country",
        onclick: () => { close(); pickCountry(); } },
        flagEl(cc, 42) || h("span", { class: "cc big" }, cc || icon("globe")),
        h("div", {}, h("h3", {}, cc ? countryName(cc) : "Страна не определена",
          st.country_manual ? h("small", { class: "muted" }, " · вручную") : null),
          h("div", { class: "muted small" }, h("i", { class: "pulse " + srvPulse(st) }), srvState(st))),
        h("span", { class: "sih-go" }, icon("chevron-right"))),
      h("div", { class: "sil" },
        row("имя", hide ? "скрыто" : st.host || "—", hide ? "hid" : null),
        row("адрес", !s.exists ? "—" : hide ? "скрыт" : s.endpoint || st.ip || "—", "mono" + (hide ? " hid" : "")),
        // Скрыт адрес — и порт: по нему сервер находится так же, как по адресу
        s.exists ? row("протокол", `AWG ${s.proto || "?"}` + (hide ? "" : ` · ${s.port || "?"}/udp`)) : null,
        s.exists ? row("клиенты", `${s.online || 0} в сети из ${s.clients || 0}`) : null,
        row("аптайм", up[0] + " " + up[1] + (up[2] != null ? ` ${up[2]} ${up[3]}` : "")),
        row("система", st.os || "—"),
        row("AWG Toolza", (S.version || "?") + (S.channel === "beta" ? " · бета" : "") + (hasUpd() ? ` · есть ${S.update}` : ""))),
      h("div", { class: "even2" },
        h("button", { class: "seye", "aria-pressed": String(hide), onclick: () => {
          toggleSrvHidden(); fill();           // drawTop() сам переводит возврат фокуса на новый флаг
          const b = box.querySelector(".seye");
          if (b) b.focus();
        } }, icon(hide ? "eye" : "eye-off"), hide ? "Показать адрес" : "Скрыть адрес"),
        h("button", { class: "btn-primary", onclick: () => { close(); go("/server"); } }, icon("server"), "Сервер")));
  };
  fill();
  close = sheetOpen(box);
  // На широком экране — выпадает из кнопки, а не окном посреди экрана или снизу
  const vw = document.documentElement.offsetWidth;
  if (anchor && box.parentNode && (railOn() || document.documentElement.clientWidth > 720)) {
    const q = anchor.getBoundingClientRect(), k = zoomRect(), r = { left: q.left / k, right: q.right / k, bottom: q.bottom / k, width: q.width / k };
    box.parentNode.classList.add("pop-bg");
    box.classList.add("pop");
    box.style.top = Math.round(r.bottom + 8) + "px";
    if (r.left + r.width / 2 < vw / 2) box.style.left = Math.round(Math.max(12, r.left)) + "px";
    else box.style.right = Math.round(Math.max(12, vw - r.right)) + "px";
  }
}

// ── Новый год ─────────────────────────────────────────────
// По дате на устройстве: 29 декабря – 8 января сугробы на карточках, лёгкий снег и
// обратный отсчёт на «Обзоре»; в новогоднюю ночь (31 декабря и 1 января) —
// снегопад на всех экранах, в полночь и при первом заходе в новом году — салют;
// кнопка «Салют» до полуночи 1 января не нажимается, дальше работает до 8 января. Снег, сугробы и
// салют рисует fx.js. «Меньше движения» в системе — без снега и салюта.
// Тумблер в «Теме» действует до конца ближайшего сезона (до 9 января), потом — снова само:
// выключил — без украшений в эти праздники; включил заранее — украшения уже сейчас.
const nyAfter = (d) => d.getMonth() === 0 && d.getDate() <= 8;
const nyAuto = (d) => (d.getMonth() === 11 && d.getDate() >= 29) || nyAfter(d);
const nyEnd = (d = new Date()) => new Date(nyAfter(d) ? d.getFullYear() : d.getFullYear() + 1, 0, 9).getTime();
const nyOn = (d = new Date()) => (LOOK.ny && LOOK.ny.until > d.getTime() ? !!LOOK.ny.on : nyAuto(d));
function nySeason(d = new Date()) {
  if (!nyOn(d)) return null;
  const after = nyAfter(d);
  return { year: after ? d.getFullYear() : d.getFullYear() + 1, before: !after,
    snow: (d.getMonth() === 11 && d.getDate() === 31) || (d.getMonth() === 0 && d.getDate() === 1) };
}

function nyApply() {
  document.documentElement.classList.toggle("ny-on", !!nySeason());
}

// До Нового года: дни, часы, минуты; в последние сутки — с секундами
function nyLeft(year) {
  const end = new Date(year, 0, 1).getTime(), box = h("div", { class: "ny-row", role: "timer", "data-name": "ny-left" }), u = {};
  const unit = (k, n, names) => {
    if (!u[k]) box.append(u[k] = h("div", { class: "ny-u" }, h("b", { class: "ua-n" }), h("span", {})));
    rollText(u[k].firstChild, String(n)); u[k].lastChild.textContent = plural(n, ...names);
  };
  const draw = () => {
    const s = Math.max(0, Math.ceil((end - Date.now()) / 1000)), d = Math.floor(s / 86400);
    if (d) unit("d", d, ["день", "дня", "дней"]); else if (u.d) { u.d.remove(); delete u.d; }
    unit("h", Math.floor(s / 3600) % 24, ["час", "часа", "часов"]); unit("m", Math.floor(s / 60) % 60, ["минута", "минуты", "минут"]);
    if (!d) unit("s", s % 60, ["секунда", "секунды", "секунд"]);
    return s;
  };
  draw();
  const t = setInterval(() => {
    if (box.isConnected === false) { clearInterval(t); return; }
    if (draw() > 0) return;
    clearInterval(t);
    if (curPath() === "/") render();
    if (window.fest) window.fest.salute(year);
  }, 1000);
  return box;
}
const nyToy = () => {
  const box = h("div", { class: "ny-toy", "aria-hidden": "true" });
  // Рисунок свой, без данных с сервера
  box.innerHTML = `<svg viewBox="0 0 78 112"><defs><radialGradient id="nyb" cx=".36" cy=".3" r=".78"><stop offset="0" stop-color="#ffd7d2"/><stop offset=".22" stop-color="#ff6b5e"/><stop offset=".62" stop-color="#e0261f"/><stop offset="1" stop-color="#7d0b14"/></radialGradient>
<linearGradient id="nyg" x1="0" x2="1" y1="0" y2="0"><stop offset="0" stop-color="#b9832b"/><stop offset=".4" stop-color="#ffe6a3"/><stop offset="1" stop-color="#a8701c"/></linearGradient><clipPath id="nyc"><circle cx="39" cy="77" r="29"/></clipPath></defs>
<path d="M39 0V40" stroke="#ffe6a3" stroke-opacity=".7" stroke-width="1.2"/><circle cx="39" cy="42" r="4" fill="none" stroke="url(#nyg)" stroke-width="1.8"/><rect x="32" y="45" width="14" height="7" rx="2" fill="url(#nyg)"/>
<circle cx="39" cy="77" r="29" fill="url(#nyb)"/><g clip-path="url(#nyc)" fill="none" stroke-linecap="round"><path d="M6 70Q39 88 72 70M6 84Q39 102 72 84" stroke="#fff" stroke-opacity=".34" stroke-width="1.6"/><path d="M6 77Q39 95 72 77" stroke="#ffe6a3" stroke-width="3.4" stroke-dasharray=".1 7.6"/></g>
<ellipse cx="28" cy="63" rx="8.5" ry="5.2" transform="rotate(-38 28 63)" fill="#fff" fill-opacity=".62"/><path d="M60 88A24 24 0 0 1 46 100" fill="none" stroke="#fff" stroke-opacity=".3" stroke-width="2.4" stroke-linecap="round"/></svg>`;
  return box;
};
const nyCard = () => {
  const ny = nySeason();
  if (!ny) return null;
  const go = h("button", { class: "ny-go", disabled: ny.before, onclick: () => window.fest && window.fest.salute(ny.year) }, icon("sparkles"), "Салют");
  const left = ny.before ? nyLeft(ny.year) : h("div", { class: "ny-row" });
  left.append(go);
  return h("div", { class: "ny-card", "data-name": "newyear" }, h("div", { class: "ny-sky", "aria-hidden": "true" }, h("i"), h("i"), h("i")),
    h("div", { class: "ny-t" }, h("b", { class: "ny-h" }, ny.before ? `С наступающим ${ny.year}!` : `С Новым ${ny.year} годом!`), h("span", {}, "Спасибо, что ты с Тулзой"), left), nyToy());
};

function drawTop() {
  const app = inApp();
  document.body.classList.toggle("rail-on", railOn());
  document.body.classList.toggle("rail-wide", railOn() && railWide());
  document.body.classList.toggle("bare", !app);
  // Сервер в шапке — флаг страны VPS и точка состояния; имя, адрес и остальное —
  // во всплывающем окне по нажатию на флаг
  const st = S.status || {}, s = st.server || {}, cc = st.country || "";
  // Страна и состояние awg0 — и в подписи для чтения с экрана: точка состояния цветом ничего не говорит
  const tip = ["О сервере", cc ? countryName(cc) : null, srvState(st)].filter(Boolean).join(" · ");
  const flag = app && S.status ? h("button", { class: "cflag", "aria-label": tip, title: tip, onclick: (ev) => serverInfo(ev.currentTarget) },
  h("span", { class: "fbox" }, flagEl(cc, 24) || h("span", { class: "cc" }, cc || icon("globe")), h("i", { class: "pulse " + srvPulse(st) }))) : null;
  const upd = hasUpd();
  // «Карточки» на телефоне и в узком окне: знак и версия «таблеткой», справа — значки
  // без рамок и меню-«бутерброд» (нижней панели разделов нет)
  topEl.classList.toggle("ktop", cardsSkin() && !railOn());
  if (cardsSkin() && !railOn()) {
    const ver = S.version || "", tb = (ic, label, onclick) => h("button", { class: "tbtn", title: label, "aria-label": label, onclick }, icon(ic));
    topEl.replaceChildren(...[
      h("a", { class: "kbrand", title: upd ? `AWG Toolza ${ver} · доступна ${S.update}` : "AWG Toolza",
        onclick: app ? () => go(upd && curPath() === "/" ? "/update" : "/") : null },
      logoImg(), h("b", {}, "AWG ", h("span", {}, "toolza")),
      ver ? h("span", { class: "vpill" + (upd ? " upd" : "") }, ver, upd ? " ↑" : "", S.channel === "beta" ? h("i", {}, "beta") : null) : null),
      h("div", { class: "grow" }), flag,
      app ? tb("search", "Раздел, клиент или действие", openPal) : null,
      app ? tb(themeNow() === "dark" ? "sun" : "moon", "Тема", lookPanel) : null,
      app ? h("button", { class: "tbtn kburger", title: "Разделы", "aria-label": "Разделы", "aria-expanded": String(moreEl.classList.contains("on")),
        onclick: toggleMore }, icon("menu"), upd ? h("i", { class: "tdot" }) : null) : supportButton()].filter(Boolean));
  } else topEl.replaceChildren(...[
    h("a", { class: "lock", title: upd ? `AWG Toolza ${S.version} · доступна ${S.update}` : "AWG Toolza",
      onclick: app ? () => go(upd && curPath() === "/" ? "/update" : "/") : null }, logoImg(), lockupEl()),
    flag, h("div", { class: "grow" }),
    app ? h("button", { class: "kbar", title: "Раздел, клиент или действие (Ctrl+K)", onclick: openPal },
      icon("search"), h("span", {}, "Команда или клиент…"), h("kbd", {}, "Ctrl K")) : null,
    app ? h("button", { class: "ibtn", title: "Тема и цвета", "aria-label": "Тема", onclick: lookPanel },
      icon(themeNow() === "dark" ? "sun" : "moon")) : null,
    app && WEB ? h("button", { class: "me", title: S.me.name || "Аккаунт", "aria-label": "Аккаунт", onclick: accountMenu },
      String(S.me.name || "A").slice(0, 1).toUpperCase()) : null,
    app ? null : supportButton()].filter(Boolean));
  nyApply();
  drawNav();
  cloth.plan();
  // Флаг в шапке — новый: окно, открытое по флагу, вернёт фокус ему, а не в пустоту
  const nf = topEl.querySelector(".cflag");
  traps.forEach((t) => { if (nf && t.back && t.back.classList && t.back.classList.contains("cflag") && !document.body.contains(t.back)) t.back = nf; });
}

// Лента (ПК) и нижняя панель с «Ещё» (телефон, Mini App) — по текущему адресу
const TABS = NAV.slice(0, 4);
const MORE = () => [...NAV.slice(4), ["look", "sliders-horizontal", "Тема"],
  ...(WEB ? [["/account", "user", "Аккаунт"], ["logout", "door-open", "Выйти"]]
    : [["chat", "message-square-text", "Меню бота"], ["support", "heart", "Поддержать"]])];
function drawNav() {
  const app = inApp(), rail = railOn();
  if (rail) {
    // С подписями — текст рядом с иконкой; узкая — подсказка при наведении
    const wide = railWide();
    const a = (p, ic, t, onclick, cls) => h("a", { href: onclick ? "#" : "#" + p,
      class: [cls, !onclick && isOn(p) ? "on" : null].filter(Boolean).join(" ") || null, "aria-label": t,
      onclick: (ev) => { if (onclick) { ev.preventDefault(); onclick(); } else sameTab(ev, p); } },
      icon(ic), h("span", { class: wide ? "lbl" : "tip" }, t), p === "/update" && hasUpd() ? h("i", { class: "badge" }) : null);
    // С подписями — рядом со знаком и название с версией (в шапке его тогда нет)
    const upd = hasUpd();
    railEl.replaceChildren(...[h("a", { class: "logo", href: "#/", "aria-label": "Обзор",
      title: upd ? `AWG Toolza ${S.version} · доступна ${S.update}` : "AWG Toolza",
      onclick: (ev) => { if (upd && curPath() === "/") { ev.preventDefault(); go("/update"); } } }, logoImg(), wide ? lockupEl(true) : null),
      ...NAV.map(([p, ic, t]) => a(p, ic, t)), h("div", { class: "sp" }),
      a("", "sliders-horizontal", "Тема", lookPanel),
      WEB ? a("/account", "user", "Аккаунт") : null,
      WEB ? a("", "door-open", "Выйти", logout) : null,
      a("", "menu", wide ? "Свернуть меню" : "Меню с подписями", toggleRail, "burger")].filter(Boolean));
  } else {
    railEl.replaceChildren();
  }
  const tabs = app && !rail, kmenu = tabs && cardsSkin();
  tabEl.style.display = tabs && !kmenu ? "" : "none";
  if (!tabs) { tabEl.replaceChildren(); closeMore(); return; }
  const more = MORE();
  if (kmenu) {
    // Все разделы списком, ниже — тема, аккаунт или бот
    const extra = more.filter(([p]) => !NAV.some(([q]) => q === p));
    const item = ([p, ic, t]) => h("a", { class: p.startsWith("/") && isOn(p) ? "on" : null, role: "button", onclick: () => moreGo(p) },
      icon(ic), h("span", {}, t), p === "/update" && hasUpd() ? h("i", { class: "badge" }) : null);
    tabEl.replaceChildren();
    moreEl.replaceChildren(h("nav", { class: "kmenu", "aria-label": "Разделы" }, NAV.map(item), h("hr"), extra.map(item)));
    return;
  }
  const moreOn = more.some(([p]) => p.startsWith("/") && isOn(p));
  tabEl.replaceChildren(...TABS.map(([p, ic, t]) => h("a", { href: "#" + p, class: isOn(p) ? "on" : null,
    onclick: (ev) => sameTab(ev, p) }, icon(ic), t)),
    h("a", { class: moreOn ? "on" : null, role: "button", onclick: toggleMore }, icon("layout-grid"), "Ещё",
      hasUpd() ? h("i", { class: "tdot" }) : null));
  moreEl.replaceChildren(h("div", { class: "mg" }, more.map(([p, ic, t]) => h("a", {
    class: p.startsWith("/") && isOn(p) ? "on" : null, role: "button", onclick: () => moreGo(p) },
  h("span", { class: "mi" }, icon(ic), p === "/update" && hasUpd() ? h("i", { class: "badge" }) : null), t))));
}
// Нажали раздел, который уже открыт: адрес тот же, hashchange не будет — обновить экран
function sameTab(ev, p) { if (curPath() === p) { ev.preventDefault(); closeMore(); render(); } }
function moreGo(p) {
  closeMore();
  if (p === "look") lookPanel();
  else if (p === "logout") logout();
  else if (p === "chat") menuToChat();
  else if (p === "support") openSupport();
  else go(p);
}
function toggleMore() { if (moreEl.classList.contains("on")) closeMore(); else { moreEl.classList.add("on"); syncScrim(); kburgerSync(); } }
function closeMore() { moreEl.classList.remove("on"); syncScrim(); kburgerSync(); }
function kburgerSync() { const b = topEl.querySelector(".kburger"); if (b) b.setAttribute("aria-expanded", String(moreEl.classList.contains("on"))); }
function syncScrim() {
  scrim.classList.toggle("on", moreEl.classList.contains("on") || drawerEl.classList.contains("on") || tpanel.classList.contains("on"));
}
scrim.addEventListener("click", () => {
  if (tpanel.classList.contains("on")) closeLook();
  else if (moreEl.classList.contains("on")) closeMore();
  else if (drawerEl.classList.contains("on")) go("/clients");
});

const openSupport = () => {
  if (tg && tg.initData && tg.openTelegramLink) tg.openTelegramLink(SUPPORT_URL); else window.open(SUPPORT_URL, "_blank", "noopener");
};
const supportButton = () => h("button", { class: "ibtn", "aria-label": "Поддержать", title: "Поддержать", onclick: openSupport }, icon("heart"));
async function accountMenu() {
  const v = await sheet(S.me && S.me.name ? S.me.name : "Аккаунт", [{ label: "👤 Аккаунт и безопасность", value: "/account" },
    { label: "🎨 Тема и цвета", value: "look" }, { label: "🚪 Выйти", value: "logout" }]);
  if (v === "look") lookPanel(); else if (v === "logout") logout(); else if (v) go(v);
}

// ── Командная палитра: Ctrl+K — раздел, клиент или действие ──
const AWG0_RESTART = "Перезапустить awg0? Клиенты переподключатся сами за несколько секунд.";
const palEl = document.getElementById("pal"), palQ = document.getElementById("palq"), palL = document.getElementById("pall");
let palItems = [], palSel = 0;
function palCatalog() {
  const dark = themeNow() === "dark";
  const items = NAV.map(([p, ic, t]) => ({ ic, t, g: "раздел", run: () => go(p) }));
  items.push(
    { ic: "plus", t: "Новый клиент", g: "действие", run: () => go("/add") },
    { ic: "users", t: "Несколько клиентов сразу", g: "действие", run: () => go("/bulk") },
    { ic: "download", t: WEB ? "Скачать все конфиги архивом" : "Все конфиги архивом в чат", g: "действие",
      run: () => busy(null, () => deliver({ what: "export" }, "Архив всех конфигов — в чате с ботом")) },
    { ic: "refresh-cw", t: "Перезапустить awg0", g: "действие",
      run: () => quickAsk(null, AWG0_RESTART, "awg0 перезапущен", ["server", "restart"], () => {}) },
    { ic: "stethoscope", t: "Проверить сервер", g: "действие", run: () => go("/diag") },
    { ic: "sliders-horizontal", t: "Тема и цвета", g: "вид", run: lookPanel },
    { ic: dark ? "sun" : "moon", t: dark ? "Светлая тема" : "Тёмная тема", g: "вид",
      run: () => { LOOK.mode = dark ? "light" : "dark"; applyLook(true); drawTop(); } });
  if (WEB) items.push({ ic: "user", t: "Аккаунт и пароль", g: "веб-панель", run: () => go("/account") },
    { ic: "door-open", t: "Выйти", g: "веб-панель", run: logout });
  else items.push({ ic: "message-square-text", t: "Меню бота в чат", g: "бот", run: menuToChat });
  for (const c of (S.clients && S.clients.rows) || []) {
    items.push({ ic: "user", t: c.name, g: c.blocked ? blockedWord(c) : c.online ? "онлайн" : "клиент",
      q: `${c.name} ${c.ip} ${c.note || ""}`, run: () => go("/client/" + encodeURIComponent(c.name)) });
  }
  return items;
}
function drawPal() {
  const q = palQ.value.trim().toLowerCase();
  palItems = palCatalog().filter((x) => !q || (x.q || x.t).toLowerCase().includes(q) || x.g.includes(q)).slice(0, 50);
  palSel = Math.min(palSel, Math.max(0, palItems.length - 1));
  palL.replaceChildren(...(palItems.length ? palItems.map((x, i) => h("li", { class: i === palSel ? "on" : null,
    onclick: () => runPal(i), onmousemove: () => { if (palSel !== i) { palSel = i; markPal(); } } },
  icon(x.ic), x.t, h("span", { class: "g2" }, x.g))) : [h("li", { class: "muted" }, "Ничего не нашлось")]));
}
function markPal() {
  [...palL.children].forEach((li, i) => li.classList.toggle("on", i === palSel));
  const on = palL.children[palSel];
  if (on && on.scrollIntoView) on.scrollIntoView({ block: "nearest" });
}
function runPal(i) { const x = palItems[i]; if (!x) return; closePal(); x.run(); }
function openPal() {
  if (!inApp()) return;
  closeMore();
  palSel = 0; palQ.value = "";
  palEl.classList.add("on"); drawPal(); trapOpen(palEl.querySelector(".w"), palQ);
  if (!S.clients) loadClients().then(() => { if (palEl.classList.contains("on")) drawPal(); }).catch(() => {});
}
function closePal() { palEl.classList.remove("on"); trapClose(palEl.querySelector(".w")); }
palQ.addEventListener("input", () => { palSel = 0; drawPal(); });
palQ.addEventListener("keydown", (ev) => {
  if (ev.key === "ArrowDown") { ev.preventDefault(); palSel = Math.min(palItems.length - 1, palSel + 1); markPal(); }
  else if (ev.key === "ArrowUp") { ev.preventDefault(); palSel = Math.max(0, palSel - 1); markPal(); }
  else if (ev.key === "Enter") { ev.preventDefault(); runPal(palSel); }
});
palEl.addEventListener("click", (ev) => { if (ev.target === palEl) closePal(); });
document.addEventListener("keydown", (ev) => {
  if ((ev.ctrlKey || ev.metaKey) && (ev.key === "k" || ev.key === "K" || ev.key === "л" || ev.key === "Л")) {
    ev.preventDefault(); palEl.classList.contains("on") ? closePal() : openPal();
  } else if (ev.key === "Escape") {
    const sheetBg = [...document.querySelectorAll(".sheet-bg")].pop();
    if (sheetBg) sheetBg.close ? sheetBg.close() : sheetBg.remove();   // как нажатие мимо окна — «Отмена»
    else if (palEl.classList.contains("on")) closePal();
    else if (tpanel.classList.contains("on")) closeLook();
    else if (moreEl.classList.contains("on")) closeMore();
    else if (drawerEl.classList.contains("on")) go("/clients");
  }
});

// Одна подсказка за раз: новая сменяет прежнюю, а не ложится поверх
let toastEl = null;
function toast(text, ms = 2000) {
  if (toastEl) toastEl.remove();
  const t = toastEl = h("div", { class: "toast" }, text);
  document.body.append(t);
  setTimeout(() => { t.remove(); if (toastEl === t) toastEl = null; }, ms);
}
// showAlert/showConfirm — это showPopup: текст длиннее 256 символов не
// обрезается, а бросает WebAppPopupParamInvalid, и окно не появляется вовсе.
// Режем середину: последний абзац — это вопрос («…Применить?»), он остаётся
const POPUP_MAX = 256;
function popupText(text) {
  if (text.length <= POPUP_MAX) return text;
  const i = text.lastIndexOf("\n"), tail = i > 0 ? text.slice(i) : "";
  if (tail && tail.length <= POPUP_MAX - 60) return text.slice(0, POPUP_MAX - tail.length - 1).replace(/\s+$/, "") + "…" + tail;
  return text.slice(0, 60).replace(/\s+$/, "") + "…" + text.slice(text.length - (POPUP_MAX - 61));
}
// Хвост журнала к ошибке — без строк, повторяющих её текст («× нет места» при
// ошибке «нет места»): префиксы журнала awg2 при сравнении не в счёт
function logTail(e, n) {
  const msg = String(e.message || "").trim();
  return (e.log || "").trim().split("\n").filter((l) => l.trim().replace(/^[×→▲√]\s*/, "") !== msg)
    .slice(-n).join("\n").trim();
}
function fail(e) {
  if (e.login) return;                     // сессия кончилась — на экране уже форма входа
  haptic("error");
  const tail = logTail(e, 6);
  const text = "❌ " + e.message + (tail ? "\n\n" + tail : "");
  // Без Telegram (веб-панель) — тем же листом, что и длинная ошибка, а не окном браузера
  if (!tg || !tg.showAlert) return logSheet("❌ " + e.message, tail || false);
  // Длинная ошибка с хвостом журнала — листом снизу, целиком
  if (text.length <= POPUP_MAX) {
    try { tg.showAlert(text); return; } catch (_) { /* окно уже открыто или клиент старый — листом */ }
  }
  logSheet("❌ " + (e.message || "Ошибка").slice(0, 80), text);
}
function confirmTg(text) {
  return new Promise((ok) => {
    if (!tg || !tg.showConfirm) return ok(window.confirm(popupText(text)));
    // Telegram бросает исключение, когда другое его окно ещё открыто или клиент старый:
    // без своего листа кнопка молча не делала бы ничего
    try { tg.showConfirm(popupText(text), ok); } catch (_) { confirmSheet(text).then(ok); }
  });
}
function confirmSheet(text) {
  return new Promise((done) => {
    let close = null;
    const box = h("div", { class: "sheet", "data-name": "confirm" }, h("h3", {}, "Подтверди действие"),
      h("div", { style: "white-space:pre-line;margin:0 4px 12px" }, text),
      h("button", { class: "btn-primary", onclick: () => { done(true); close(); } }, "Да"),
      h("button", { class: "muted", onclick: () => close() }, "Отмена"));
    close = sheetOpen(box, () => done(false));
  });
}
// Окно поверх страницы (лист, палитра, карточка справа, «Тема»): фокус —
// внутрь, Tab не уходит на страницу под ним, закрыли — фокус обратно к кнопке,
// которая его открыла
const traps = [];
const focusables = (el) => [...el.querySelectorAll("button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])")]
  .filter((x) => !x.disabled && x.getClientRects().length);
function trapOpen(el, first) {
  el.setAttribute("role", "dialog"); el.setAttribute("aria-modal", "true");
  if (!traps.some((t) => t.el === el)) traps.push({ el, back: document.activeElement });
  const f = first || focusables(el)[0];
  if (f) f.focus();
}
function trapClose(el) {
  const i = traps.findIndex((t) => t.el === el);
  if (i < 0) return;
  const back = traps.splice(i, 1)[0].back;
  // В Telegram фокус в поле ввода вернул бы экранную клавиатуру — только кнопкам
  if (back && back.focus && document.body.contains(back) && (WEB || !/^(INPUT|TEXTAREA|SELECT)$/.test(back.tagName))) back.focus();
}
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Tab" || !traps.length) return;
  const el = traps[traps.length - 1].el, f = focusables(el), a = document.activeElement;
  if (!f.length) { ev.preventDefault(); return; }
  if (!el.contains(a)) { ev.preventDefault(); f[0].focus(); }
  else if (ev.shiftKey && a === f[0]) { ev.preventDefault(); f[f.length - 1].focus(); }
  else if (!ev.shiftKey && a === f[f.length - 1]) { ev.preventDefault(); f[0].focus(); }
});
// Лист снизу (на ПК — окно по центру): мимо него, Esc, «Отмена» и смена экрана
// закрывают; onClose(nav) — nav = закрыт сменой экрана (render)
function sheetOpen(box, onClose) {
  const bg = h("div", { class: "sheet-bg", onclick: (ev) => { if (ev.target === bg) close(); } }, box);
  function close(nav) {
    if (!bg.parentNode) return;
    bg.remove(); trapClose(box);
    if (onClose) onClose(!!nav);
  }
  bg.close = close;
  if (!box.hasAttribute("aria-label")) { const t = box.querySelector("h3"); if (t) box.setAttribute("aria-label", t.textContent); }
  document.body.append(bg);
  trapOpen(box);
  return close;
}
// Смена экрана: листы и «Тема» прежнего экрана не остаются поверх нового
function closeOverlays() {
  document.querySelectorAll(".sheet-bg").forEach((bg) => (bg.close ? bg.close(true) : bg.remove()));
  closeLook();
}
// Выбор снизу: [{label, value, cls}] → значение или null (и когда лист закрыт сменой экрана)
function sheet(title, options) {
  return new Promise((done) => {
    let close = null;
    const box = h("div", { class: "sheet" }, h("h3", {}, title),
      options.map((o) => h("button", { class: o.cls || "", onclick: () => { done(o.value); close(); } }, o.label)),
      h("button", { class: "muted", onclick: () => close() }, "Отмена"));
    close = sheetOpen(box, () => done(null));
  });
}
// Кнопка на время действия гаснет; ошибка — всплывающим окном. fn(here): here() —
// человек всё ещё на экране, с которого начал (stay): переходы и перерисовка — только тогда
async function busy(btn, fn) {
  const here = stay();
  if (btn) btn.disabled = true;
  try { return await fn(here); } catch (e) { fail(e); } finally { if (btn) btn.disabled = false; }
}
async function copy(text) {
  let ok = true;
  try { await navigator.clipboard.writeText(text); } catch (_) {
    const ta = h("textarea", {}, text);
    document.body.append(ta); ta.select();
    try { ok = document.execCommand("copy"); } catch (_e) { ok = false; }
    ta.remove();
  }
  if (!ok) return copyByHand(text);
  haptic(); toast("Скопировано");
}
// Браузер не дал скопировать — текст на экране, уже выделенный
function copyByHand(text) {
  let close = null;
  haptic("error");
  const ta = h("textarea", { readonly: "", style: "min-height:140px", "aria-label": "Текст для копирования" }, text);
  const box = h("div", { class: "sheet", "data-name": "copy-hand" }, h("h3", {}, "Скопировать не вышло"),
    h("div", { class: "muted small", style: "margin:0 4px 8px" }, "Браузер не дал доступ к буферу обмена — скопируй выделенный текст сам."),
    ta, h("button", { onclick: () => close() }, "Закрыть"));
  close = sheetOpen(box);
  ta.focus(); ta.select();
}

// ── Роутер: #/путь, «Назад» — кнопка Telegram ──────────────
// На ПК карточка клиента и её экраны (QR, срок, лимит…) открываются панелью
// справа поверх списка клиентов; на телефоне и в Mini App — отдельным экраном.
const routes = [];
let token = 0;
const route = (re, fn) => { routes.push([re, fn]); return re; };
// Тот же адрес события hashchange не даёт — экран просто обновляется
const go = (path) => { if (curPath() === path) render(); else location.hash = path; };
const replace = (path) => { location.replace("#" + path); };
const back = () => (history.length > 1 ? history.back() : go("/"));
const CLIENT_SUB = /^\/client\//;
// Номер посещения экрана: растёт, когда открыт другой экран, но не когда обновлён
// тот же. here = stay() до запроса; после ответа here() — человек всё ещё на том же
// экране. Иначе перерисовка стёрла бы ввод на новом, а «Назад» увело бы с него
let visit = 0;
const stay = () => { const v = visit, p = curPath(); return () => v === visit && p === curPath(); };
// Сохранено — шаг назад; человек уже сам вернулся на экран path — обновить его
function backTo(here, path) { if (here()) back(); else if (curPath() === path) render(); }
// Переименовано — на карточку с новым именем; ушли с экрана — только если на
// экране осталась карточка (или её подэкран) со старым именем
function renamedTo(here, was, now) { if (here()) backWith(() => now); else if ((curPath() + "/").indexOf(was + "/") === 0) replace(now); }

function openDrawer(path) {
  const sub = /^\/client\/[^/]+\/./.test(path), name = decodeURIComponent((path.match(/^\/client\/([^/]+)/) || [])[1] || "");
  drawerEl.replaceChildren(
    h("header", {}, sub ? h("button", { class: "ibtn", "aria-label": "Назад", title: "Назад", onclick: back }, icon("arrow-left")) : null,
      h("div", {}, h("div", { class: "eyebrow", style: "margin:0" }, "клиент"), h("h2", {}, name)),
      h("div", { class: "grow" }),
      h("button", { class: "ibtn", "aria-label": "Закрыть", title: "Закрыть (Esc)", onclick: () => go("/clients") }, icon("x"))),
    h("div", { class: "body" }));
  drawerEl.classList.add("on");
  syncScrim();
  trapOpen(drawerEl);
  // Строка клиента в таблице — подсвечена, пока открыта его карточка
  root.querySelectorAll("[data-name]").forEach((el) => el.classList.toggle("cur", el.dataset.name === name));
  return drawerEl.querySelector(".body");
}
function closeDrawer() {
  if (!drawerEl.classList.contains("on")) return;
  drawerEl.classList.remove("on");
  root.querySelectorAll(".cur").forEach((el) => el.classList.remove("cur"));
  syncScrim();
  trapClose(drawerEl);
}

// Две и больше карточки (.ecard) подряд — в одну сетку: на ПК в два столбца
// ровными рядами, на телефоне — столбиком, как раньше
function egrid(nodes) {
  const out = [];
  for (let i = 0; i < nodes.length; i++) {
    const isCard = (n) => n instanceof Element && n.classList.contains("ecard");
    if (!isCard(nodes[i]) || !isCard(nodes[i + 1])) { out.push(nodes[i]); continue; }
    const run = [];
    while (i < nodes.length && isCard(nodes[i])) run.push(nodes[i++]);
    i--;
    out.push(h("div", { class: "egrid" }, run));
  }
  return out;
}

// Снимки экранов: вернулся на экран — прежний вид сразу (без «Загрузка…»;
// данные подтянулись быстро — даже без приглушения), свежие его заменяют,
// как только придут. Каждый экран — вызов awg2 на сервере, это секунда-две.
const SNAP = new Map(), SNAP_MAX = 12;
function snapSave(path, target) {
  if (!path || target !== root || !target.childElementCount || [...target.children].some((c) => c.classList.contains("spin"))) return;
  SNAP.delete(path);
  SNAP.set(path, [...target.childNodes]);
  if (SNAP.size > SNAP_MAX) SNAP.delete(SNAP.keys().next().value);
}

// Экран для замера: шаблон маршрута без имён — /client/…/qr
const perfRoute = (re) => {
  let s = re.source.replace(/^\^|\$$/g, ""), was;
  // Группы изнутри наружу: с классом символов или повтором — «…», остальное — как есть
  do { was = s; s = s.replace(/\((?:\?:)?([^()]*)\)[?]?/g, (_, x) => (/\[|\\[wdsS]|[+*]/.test(x) ? "…" : x)); } while (s !== was);
  return s.replace(/\\\//g, "/").replace(/\\(.)/g, "$1").replace(/…+/g, "…") || "/";
};
async function show(path, target, my) {
  const live = () => my === token, inDrawer = target !== root;
  const t0 = performance.now();
  let rec = null, spin = false;
  // Экран отрисовывает то, что успел загрузить; ушли с него — молчит.
  // Условные части экрана приходят как null — их просто нет (иначе «null» текстом)
  const ctx = { put: (...nodes) => {
    if (!live()) return;
    target.classList.remove("reloading");
    target.replaceChildren(...egrid(nodes.flat(Infinity).filter((n) => n != null && n !== false)));
    if (rec && !spin && !rec.first) rec.first = Math.round(performance.now() - t0);
    if (!inDrawer) cloth.plan();
  }, live, drawer: inDrawer };
  // Тот же экран обновляется после действия — прежнее остаётся на месте (без
  // «Загрузка…» и прыжка наверх), пока не придёт новое; нажать в нём нельзя
  const same = target.dataset.path === path && target.childElementCount > 0 && ![...target.children].some((c) => c.classList.contains("spin"));
  if (!same) snapSave(target.dataset.path, target);
  target.dataset.path = path;
  for (const [re, fn] of routes) {
    const m = path.match(re);
    if (!m) continue;
    const snap = !same && !inDrawer && SNAP.get(path);
    rec = { what: perfRoute(re), first: 0, full: 0, calls: 0, awg: 0, snap: !!snap, same };
    PERF.cur = rec;
    if (same) target.classList.add("reloading");
    else {
      if (inDrawer) target.scrollTop = 0;
      else { window.scrollTo(0, 0); S.listShown = false; S.listRedraw = null; }
      if (snap) { target.replaceChildren(...snap); target.classList.add("reloading"); if (!inDrawer) cloth.plan(); }
      else { spin = true; ctx.put(h("div", { class: "spin" }, "Загрузка…")); spin = false; }
    }
    try {
      await fn(ctx, ...m.slice(1).map(decodeURIComponent));
      if (live() && rec.what !== "/diag/perf") {
        rec.full = Math.round(performance.now() - t0); rec.first = rec.first || rec.full;
        PERF.nav.unshift(rec); PERF.nav.length = Math.min(PERF.nav.length, 20);
      }
      // Карточка поменяла клиента — список за ней показывает то же самое
      if (inDrawer && live() && S.listRedraw) S.listRedraw();
    } catch (e) {
      const tail = logTail(e, 12);
      ctx.put(h("div", { class: "card" }, h("div", { class: "bad" }, "❌ " + e.message),
        tail ? h("pre", {}, tail) : null,
        h("button", { class: "btn-block", onclick: render }, "Повторить")));
    } finally {
      if (live()) target.classList.remove("reloading");
      if (PERF.cur === rec) PERF.cur = null;
    }
    return true;
  }
  return false;
}

// Шаг назад с поправкой: экран, на который вернулись, заменяется адресом
// fix(путь) (null — остаётся). После переименования и удаления клиента в
// истории не остаётся шагов на «Клиента bob нет» и двух списков подряд
let backFix = null;
function backWith(fix) {
  if (history.length < 2) return replace(fix(curPath()) || "/");
  const my = backFix = fix;
  history.back();
  // «Назад» не сработал (истории внутри панели нет) — просто заменить адрес
  setTimeout(() => { if (backFix === my) { backFix = null; const p = fix(curPath()); if (p) replace(p); } }, 1000);
}

let shownPath = null;
async function render() {
  const path = curPath();
  const my = ++token;
  if (badPath(path)) return replace("/clients");
  if (backFix) {
    const fix = backFix, to = fix(path);
    backFix = null;
    if (to && to !== path) return replace(to);
  }
  // Другой экран — листы и панели прежнего закрываются (выбор в них уже ни к чему)
  // Тот же экран обновился сам (свежие данные обзора) — поиск и «Ещё» остаются открытыми
  if (path !== shownPath) { visit++; closeOverlays(); closePal(); closeMore(); }
  shownPath = path;
  if (tg && tg.BackButton) tg.BackButton[path === "/" ? "hide" : "show"]();
  drawNav();
  const toDrawer = railOn() && CLIENT_SUB.test(path);
  if (!toDrawer) closeDrawer();
  if (toDrawer && !S.listShown) await show("/clients", root, my);
  if (my !== token) return;
  if (!await show(path, toDrawer ? openDrawer(path) : root, my)) replace("/");
}

// Строка вывода awg2 для узкого экрана: отступ меньше, колонки из пробелов сжаты
const tidy = (l) => {
  const lead = l.length - l.trimStart().length;
  return " ".repeat(Math.max(0, lead - 2)) + l.trim().replace(/ {3,}/g, "  ");
};

// ── Анимация «Обновить» ───────────────────────────────────
// Один компонент, три вида (LOOK.upd): кольцо; знак Тулзы, который наливается цветом, и тонкая полоса
// под ним; шар с жидкостью. Цвет — акцент темы. Доля — та же, что у шкалы по журналу; показанное число
// догоняет её плавно (вернулась связь — пройденное «добегает», а не прыгает). wait — связи нет: бот и
// панель перезапускаются, задача на сервере идёт дальше.
const UA_STEPS = ["awg2", "бот и панель", "перезапуск"];
const uaStep = (p) => (p < 45 ? 0 : p < 92 ? 1 : 2);
const stillUi = () => !!window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
// Цифры сменяются по одной: прежняя уходит вверх, новая приходит снизу. quick — без движения
function rollText(el, text, quick) {
  if (el.dataset.v === text) return;
  const was = el.dataset.v || "", now = performance.now();
  quick = quick || was.length !== text.length || !el.animate || stillUi() || now - (el.__at || 0) < 110;
  el.dataset.v = text; el.__at = now;
  if (quick) { el.replaceChildren(...[...text].map((c) => h("span", { class: /\d/.test(c) ? "dg" : "dg s" }, h("i", {}, c)))); return; }
  [...text].forEach((c, i) => {
    if (was[i] === c) return;
    const box = el.children[i], old = box.lastChild, nw = h("i", {}, c), o = { duration: 340, easing: "cubic-bezier(.22, 1, .36, 1)" };
    [...box.children].forEach((x) => { if (x !== old) x.remove(); });
    old.className = "bye"; box.append(nw);
    old.animate([{ transform: "none", opacity: 1 }, { transform: "translateY(-55%) scale(.8)", opacity: 0 }], o).onfinish = () => old.remove();
    nw.animate([{ transform: "translateY(55%) scale(.8)", opacity: 0 }, { transform: "none", opacity: 1 }], o);
  });
}
// Шар с жидкостью: уровень — доля, волна живёт от прибавки и затихает; текст светлеет там, где залит
function uaOrb() {
  const cv = h("canvas", { class: "ua-orb", "aria-hidden": "true" }), g = cv.getContext("2d");
  let p = 0, kick = 0, t = 0, last = 0, raf = 0, num = "0%", sub = "", fin = 0, wait = false, col = null, age = 9, bub = [];
  const colors = () => { const s = getComputedStyle(cv), v = (k, d) => (s.getPropertyValue(k) || d).trim();
    col = { acc: s.color, ink: v("--acc-ink", "#fff"), text: v("--text", "#fff"), sans: v("--sans", "sans-serif") }; age = 0; };
  function draw(now) {
    raf = 0;
    if (cv.isConnected === false) { last = 0; return; }
    const dt = last ? Math.min(0.05, (now - last) / 1000) : 0.016, still = stillUi(); last = now; t += dt; age += dt;
    if (!col || age > 0.5) colors();
    const D = cv.clientWidth || 190, k = Math.min(2.5, (window.devicePixelRatio || 1) * zoomRect());
    if (cv.width !== Math.round(D * k)) cv.width = cv.height = Math.round(D * k);
    kick *= Math.exp(-dt * 1.1);
    if (fin && fin < 1) fin = Math.min(1, fin + dt / 0.6);
    const R = D / 2, lvl = D - (D + 14) * p / 100 + 4 + (wait && !still ? Math.sin(t * 2) * 2.5 : 0), amp = still ? 0 : (2.2 + kick * 8) * Math.min(1, p / 8) * (p > 97 ? 0.3 : 1);
    const surf = (a, w, ph) => (x) => lvl + a * Math.sin(x / D * 7 + t * w + ph) + a * 0.5 * Math.sin(x / D * 12 - t * w * 0.7 + ph);
    const body = (f) => { g.beginPath(); g.moveTo(0, D); for (let x = 0; x <= D; x += 4) g.lineTo(x, f(x)); g.lineTo(D, D); g.closePath(); };
    g.setTransform(k, 0, 0, k, 0, 0); g.clearRect(0, 0, D, D); g.save();
    g.beginPath(); g.arc(R, R, R - 1, 0, 7); g.clip();
    g.fillStyle = col.acc; g.globalAlpha = 0.1; g.fillRect(0, 0, D, D);
    g.globalAlpha = 0.38; body(surf(amp * 1.25, -1.7, 2)); g.fill();
    const front = surf(amp, 2.3, 0), text = (c) => {
      g.fillStyle = g.strokeStyle = c; g.textAlign = "center"; g.textBaseline = "alphabetic"; g.globalAlpha = 1;
      if (fin) {                              // галочка рисуется одним движением
        const q = [[-0.17, 0.02], [-0.045, 0.145], [0.19, -0.12]].map(([a, b]) => [R + a * D, R - D * 0.05 + b * D]), e = 1 - Math.pow(1 - fin, 3), l1 = 0.38;
        g.lineWidth = D * 0.055; g.lineCap = g.lineJoin = "round"; g.beginPath(); g.moveTo(...q[0]);
        const m = (a, b, u) => [a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u];
        g.lineTo(...m(q[0], q[1], Math.min(1, e / l1))); if (e > l1) g.lineTo(...m(q[1], q[2], (e - l1) / (1 - l1))); g.stroke();
      } else { g.font = `750 ${D * 0.225}px ${col.sans}`; g.fillText(num, R, R + D * 0.05); }
      g.font = `500 ${Math.max(11, D * 0.07)}px ${col.sans}`; g.globalAlpha = 0.85; g.fillText(sub, R, R + D * (fin ? 0.235 : 0.175)); };
    text(col.text);
    body(front); g.save(); g.clip();
    g.globalAlpha = 1; g.fillStyle = col.acc; g.fillRect(0, 0, D, D);
    const sh = g.createLinearGradient(0, lvl, 0, D); sh.addColorStop(0, "rgba(255,255,255,.26)"); sh.addColorStop(0.35, "rgba(255,255,255,0)"); sh.addColorStop(1, "rgba(0,0,0,.2)");
    g.fillStyle = sh; g.fillRect(0, 0, D, D);
    if (!still && !fin && p > 12 && bub.length < 7 && Math.random() < dt * 1.6) bub.push({ x: R + (Math.random() - 0.5) * D * 0.7, y: D, r: 1 + Math.random() * 2.4, s: Math.random() * 6 });
    bub = bub.filter((b) => { b.y -= (16 + b.r * 9) * dt; b.x += Math.sin(t * 2.4 + b.s) * 6 * dt; g.globalAlpha = 0.34; g.fillStyle = "#fff"; g.beginPath(); g.arc(b.x, b.y, b.r, 0, 7); g.fill(); return b.y > lvl + 4; });
    text(col.ink); g.restore(); g.restore();
    if (!still && !(fin >= 1 && kick < 0.02)) raf = requestAnimationFrame(draw); else last = 0;
  }
  const go = () => { if (!raf) raf = requestAnimationFrame(draw); };
  return { el: cv, set(v) { kick = Math.min(1, kick + Math.max(0, v - p) * 0.12); p = v; go(); }, text(n, s) { num = n; sub = s; go(); },
    wait(on) { wait = on; go(); }, done() { fin = 0.001; kick = Math.max(kick, 0.6); go(); }, recolor() { col = null; go(); } };
}
let uaId = 0;
function updAnim(kind, mini = false) {
  const root = h("div", { class: `ua ua--${kind}` + (mini ? " mini" : ""), "data-name": "upd-anim", role: "progressbar",
    "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": "0", "aria-label": "Ход обновления" });
  const num = h("b", { class: "ua-n" }), sub = h("small", { class: "ua-s" }, UA_STEPS[0]);
  const chip = h("div", { class: "ua-chip" });
  const C = 2 * Math.PI * 80;
  let arc = null, head = null, fill = null, ink = null, orb = null;
  const check = () => svg("path", { class: "ua-ck", d: "M70 101 L91 122 L131 79", fill: "none", "stroke-width": 11, "stroke-linecap": "round", "stroke-linejoin": "round" });
  if (kind === "ring") {
    const id = "uag" + (++uaId), ring = (cls, more) => svg("circle", Object.assign({ class: cls, cx: 100, cy: 100, r: 80, fill: "none", "stroke-width": 15, "stroke-linecap": "round", transform: "rotate(-90 100 100)" }, more));
    head = svg("circle", { class: "ua-head", cx: 100, cy: 20, r: 3 });
    root.append(h("div", { class: "ua-ring" }, h("i", { class: "ua-aura" }), svg("svg", { viewBox: "0 0 200 200", "aria-hidden": "true" },
      svg("defs", {}, svg("linearGradient", { id, x1: 0, y1: 0, x2: 1, y2: 1 }, svg("stop", { offset: 0, class: "ua-g0" }), svg("stop", { offset: 1, class: "ua-g1" }))),
      ring("ua-halo", {}), ring("ua-track", {}), arc = ring("ua-arc", { stroke: `url(#${id})`, "stroke-dasharray": C.toFixed(2), "stroke-dashoffset": C.toFixed(2) }), head,
      svg("g", { class: "ua-comet" }, ring("", { stroke: `url(#${id})`, "stroke-dasharray": `${(C * 0.2).toFixed(1)} ${C.toFixed(1)}` })), check()),
    h("div", { class: "ua-c" }, h("div", {}, num, sub))));
  } else if (kind === "line") {
    ink = h("img", { class: "ua-ink", src: tzIcon(true), alt: "" });
    root.append(h("div", { class: "ua-logo" }, h("i", { class: "ua-aura" }), h("img", { class: "ua-gray", src: tzIcon(true), alt: "" }), ink),
      h("div", { class: "ua-bar" }, fill = h("i")), h("div", { class: "ua-mid" }, num, sub));
  } else {
    orb = uaOrb();
    root.append(h("div", { class: "ua-ball" }, h("i", { class: "ua-aura" }), orb.el, h("i", { class: "ua-glass" })));
  }
  const steps = mini ? [] : UA_STEPS.map((t) => h("div", { class: "ua-step" }, h("i", {}, icon("check")), h("span", {}, t)));
  if (!mini) root.append(h("div", { class: "ua-foot" }, h("div", { class: "ua-steps" }, steps), chip));
  let shown = 0, target = 0, raf = 0, step = -1, done = false, fin = false, last = 0;
  const say = (s) => { sub.textContent = s; if (orb) orb.text(Math.floor(shown) + "%", s); };
  const paint = () => {
    const p = Math.max(0, Math.min(100, shown));
    root.setAttribute("aria-valuenow", String(Math.round(p)));
    if (!done) rollText(num, Math.floor(p) + "%", fin);
    if (arc) { arc.setAttribute("stroke-dashoffset", (C * (1 - p / 100)).toFixed(2)); head.setAttribute("transform", `rotate(${(p * 3.6).toFixed(2)} 100 100)`); arc.style.opacity = head.style.opacity = p < 0.6 ? 0 : ""; }
    if (fill) { fill.style.width = p.toFixed(2) + "%"; ink.style.webkitMaskSize = ink.style.maskSize = `100% ${(p * 1.12).toFixed(1)}%`; }
    if (orb) { orb.set(p); orb.text(Math.floor(p) + "%", sub.textContent); }
    // Шаги загораются по одному, даже если журнал принёс сразу два
    const st = done ? 3 : uaStep(p);
    if (st !== step) {
      step = st;
      if (!done) say(UA_STEPS[st]);
      steps.forEach((e, i) => { e.className = "ua-step" + (i < st ? " ok" : i === st ? " on" : ""); });
    }
  };
  // Плавно, по времени кадра: цель растёт раз в полторы секунды понемногу —
  // число догоняет её около секунды, без рывка и остановки между опросами;
  // в конце (100%) — быстро, хвост не тянется
  const loop = (t) => {
    const dt = last ? Math.min(0.1, (t - last) / 1000) : 1 / 60;
    last = t;
    const d = target - shown, tau = fin ? 0.3 : 1.1, minV = fin ? 60 : 3;
    const stepV = Math.max(Math.abs(d) * (1 - Math.exp(-dt / tau)), minV * dt);
    shown = Math.abs(d) <= stepV ? target : shown + Math.sign(d) * stepV;
    paint();
    if (Math.abs(target - shown) > 0.01 && root.isConnected !== false) raf = requestAnimationFrame(loop);
    else { raf = 0; last = 0; }
  };
  const go = () => { if (!raf) raf = requestAnimationFrame(loop); };
  paint();                        // положение, шаги и 0% — сразу, до первого кадра
  return {
    el: root,
    set(p) { target = Math.max(target, Math.min(100, p)); go(); },
    wait(on) { root.classList.toggle("wait", !!on); if (orb) orb.wait(!!on); if (!done) say(on ? "жду связь…" : UA_STEPS[Math.max(0, step)]); },
    finish(ok, ver) {
      root.classList.remove("wait"); if (orb) orb.wait(false);
      if (!ok) { root.classList.add("bad"); say("ошибка"); if (orb) orb.recolor(); return; }
      target = 100; fin = true; go();
      setTimeout(() => {
        done = true; root.classList.add("done"); step = -1; shown = target; paint(); say("обновлено");
        if (orb) orb.done();
        chip.replaceChildren(icon("check"), ver ? `AWG Toolza ${ver}` : "Готово");
        if (LOOK.confetti !== false && window.fest) window.fest.confetti(root);
      }, 700);
    },
  };
}
// Предпросмотр в «Теме»: тот же компонент, обновление «понарошку» по кругу
function updPreview(kind) {
  const box = h("div", { class: "ua-prev" });
  let a = null, p = 0;
  const start = () => { a = updAnim(kind, true); box.replaceChildren(a.el); p = 0; };
  start();
  const t = setInterval(() => {
    if (!box.isConnected && p > 1) { clearInterval(t); return; }
    p += p < 40 ? 4 : p < 90 ? 2.5 : 3;
    if (p < 100) a.set(p);
    else if (p < 101) a.finish(true, "v1.2.74");
    if (p > 140) start();
  }, 160);
  return box;
}

// ── Шкала долгих задач обновления ─────────────────────────
// Этапы — строки из журнала awg2 и установщика бота; доля — сколько обычно
// пройдено к этому месту. Тот же список — в progress.py бота.
const JOB_STAGES = {
  // «Обновить»: awg2, затем бот и панель (их ставит уже новый awg2) — один журнал
  "update install": [[/Канал:/, 5], [/Через зеркало/, 10], [/Прежняя версия|Уже последняя|awg2 — уже последняя/, 30], [/Установлено:/, 38],
    [/Бот и панель:/, 45], [/Скачиваю код бота|Код бота:/, 52], [/Зависимости Python/, 62], [/Код и зависимости:/, 85],
    [/Веб-панель перезапущена/, 92], [/Бот перезапущен|Бот запущен|уже последние|новее канала/, 96]],
  "bot update": [[/Установщик бота|Найден локальный код|Бот и панель:/, 5], [/Скачиваю код бота|Код бота:/, 15], [/Зависимости Python/, 30],
    [/Код и зависимости:/, 75], [/Веб-панель перезапущена/, 85], [/Бот перезапущен/, 92]],
};
// [пройдено, следующий этап] по журналу
function jobReached(stages, text) {
  let got = 0, next = stages.length ? stages[0][1] : 100;
  stages.forEach(([re, p], i) => { if (re.test(text)) { got = Math.max(got, p); next = i + 1 < stages.length ? stages[i + 1][1] : 100; } });
  return [got, next];
}

// ── Задача с живым журналом ────────────────────────────────
// Долгое (массовое создание, установка, сборка) идёт задачей awg2: журнал —
// по ходу, итог — на том же экране. done(data) рисует кнопки итога;
// opts.stdin — ввод задачи, opts.onBack(ok) — куда «Назад» (по умолчанию экран,
// с которого задачу запустили, уже с новым состоянием).
// Ушли с экрана — задача на сервере идёт дальше: опрос продолжается без
// отрисовки, итог — подсказкой. Пока идёт — «Назад» (уйти, не прерывая) и у
// поиска и диагностики «Отменить» (awg2 прерывает только их, cancel в ответе старта).
// Возвращает: удалась ли задача; undefined — итог не известен (нет связи, вход).
async function runJob(ctx, title, args, done, opts = {}) {
  const started = Date.now(), name = plainTitle(title);
  const state = pill("идёт", "accent");
  // Состояние и время — строкой под заголовком: в самом заголовке метка не вставала вровень
  const time = h("span", { class: "jt" }), log = h("pre", {}, "запускаю…");
  // Шкала — у обновлений awg2 и бота: этапы из журнала, между ними — понемногу к следующему
  const stages = JOB_STAGES[args.slice(0, 2).join(" ")];
  // «Обновить» (awg2, бот и панель) — анимация из «Темы» вместо тонкой шкалы
  const anim = args[0] === "update" && args[1] === "install" ? updAnim(LOOK.upd) : null;
  const barIn = h("i"), bar = stages && !anim ? h("div", { class: "jbar", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100" }, barIn) : null;
  let pct = 0, nextCap = 100;
  const setBar = (p, cls) => {
    if (!bar && !anim) return;
    pct = p;
    if (anim) anim.set(p);
    if (!bar) return;
    barIn.style.width = Math.round(p) + "%"; bar.setAttribute("aria-valuenow", String(Math.round(p)));
    if (cls) bar.classList.add(cls);
  };
  const finish = (ok, text, ver) => {
    state.className = "pill " + (ok ? "ok" : "bad"); state.textContent = text; setBar(ok ? 100 : pct, ok ? "ok" : "bad");
    if (anim) anim.finish(ok, ver);
  };
  const foot = h("div");
  const backBtn = (ok) => h("button", { class: "btn-block", onclick: () => (opts.onBack || render)(ok) }, "◀️ Назад");
  let id, canCancel = false, cancelling = false;
  const cancelBtn = () => h("button", { class: "btn-block", "data-name": "job-cancel", onclick: (ev) => busy(ev.currentTarget, async () => {
    if (cancelling || !await confirmTg(`Отменить «${name}»? Найденное к этому моменту не сохранится.`)) return;
    cancelling = true;
    time.textContent = "отменяю…";
    try { await post("/api/job/stop", { id }); } catch (e) { cancelling = false; throw e; }
  }) }, "✖️ Отменить");
  const runFoot = () => foot.replaceChildren(...[canCancel ? cancelBtn() : null,
    h("button", { class: "btn-block", "data-name": "job-leave", onclick: () => back() }, "◀️ Назад")].filter(Boolean));
  ctx.put(h("h1", {}, name), h("div", { class: "jobhead", "data-name": "job" }, state, bar, time), anim ? anim.el : null, log, foot);
  try {
    const st0 = (await post("/api/job", { args, stdin: opts.stdin })).data;
    id = st0.id; canCancel = st0.cancel === true;
  } catch (e) {
    finish(false, "ошибка"); time.textContent = e.message;
    log.textContent = (e.log || "").trim() || "задача не запустилась";
    haptic("error"); foot.replaceChildren(backBtn(false));
    return false;
  }
  runFoot();
  let offset = 0, text = "", lostAt = 0;
  for (;;) {
    await new Promise((ok) => setTimeout(ok, 1500));
    let st;
    try {
      st = (await post("/api/job/status", { id, offset }, false, 75000)).data;
      lostAt = 0;
    } catch (e) {
      if (e.login) return;                 // сессия веб-панели кончилась — на экране уже вход
      // Бот мог перезапуститься по ходу задачи — задача awg2 от этого не встаёт.
      // Связи нет — шкала честно ждёт: понемногу к следующему этапу, но не дальше него
      lostAt = lostAt || Date.now();
      if (ctx.live()) time.textContent = anim ? "Бот и панель перезапускаются — жду связь…" : `${e.message} — пробую снова…`;
      if (anim) { anim.wait(true); setBar(Math.min(pct + (nextCap - 1 - pct) * 0.03, nextCap - 1)); }
      // Обновлению — дольше: бот ставит зависимости, пока его нет на связи
      if (Date.now() - lostAt < (window.AWG_JOB_LOST_MS || (anim ? 300000 : 90000))) continue;
      if (!ctx.live()) { toast(`⚠️ ${name}: нет связи с сервером — итог не известен`, 6000); return; }
      // Связи нет давно: не бросаем ошибку в никуда, а говорим как есть
      finish(false, "нет связи");
      time.textContent = "Нет связи с сервером — задача могла продолжиться на сервере";
      haptic("error");
      await new Promise((ok) => foot.replaceChildren(
        h("button", { class: "btn-primary btn-block", onclick: ok }, "🔄 Повторить проверку"), backBtn(false)));
      state.className = "pill accent"; state.textContent = "идёт"; time.textContent = "проверяю…";
      runFoot(); lostAt = 0;
      continue;
    }
    offset = st.offset || offset;
    if (anim) anim.wait(false);
    if (st.log) text += st.log;
    const live = ctx.live();
    if (live && st.log) {
      // Рамки заголовков из терминального вывода awg2 здесь не нужны, как и шкала
      // curl «#### 45.0%» (её пишет awg2 прежних версий, пока качает обновление)
      log.textContent = text.split("\n").filter((l) => !/^[\s━─═—–-]*$/.test(l) && !/^[\s#0-9.,%]*#[\s#0-9.,%]*$/.test(l))
        .map(tidy).slice(-300).join("\n") || "идёт…";
      log.scrollTop = log.scrollHeight;
    }
    if (stages && st.state === "running") {
      const [got, next] = jobReached(stages, text);
      nextCap = next;
      const p = Math.max(pct, got);
      setBar(p < next - 1 ? Math.min(p + (next - p) * 0.08, next - 1) : p);
    } else if (stages && st.state === "done" && st.ok) setBar(100);
    // У анимации своё крупное число — второе в строке времени двоило бы его
    if (live) time.textContent = (bar ? Math.round(pct) + "% · " : "") + fmtDur((Date.now() - started) / 1000);
    if (st.state === "running") continue;
    const ok = st.state === "done" && st.ok, stopped = !ok && st.rc === 130 && st.error === "Отменено";
    if (!live) {
      haptic(ok ? "success" : stopped ? "warning" : "error");
      toast(ok ? `✅ ${name}: готово` : stopped ? `✖️ ${name}: отменено` : `❌ ${name}: ошибка — журнал: Диагностика → Журналы`, 6000);
      return ok;
    }
    finish(ok, ok ? "готово" : stopped ? "отменено" : "ошибка", st.data && st.data.version);
    if (!ok) time.textContent = stopped ? "Отменено — ничего не изменилось"
      : st.state === "lost" ? "Задача прервана: awg2 остановлен или сервер перезагружен" : (st.error || "ошибка");
    haptic(ok ? "success" : stopped ? "warning" : "error");
    foot.replaceChildren(...[].concat(ok && done ? done(st.data) : [], backBtn(ok)).flat(Infinity)
      .filter((n) => n != null && n !== false));
    return ok;
  }
}

// ── Общее для разделов ────────────────────────────────────
// Ответ awg2 api целиком: data и журнал
const callR = (args, { timeout = 120, stdin } = {}) => post("/api/call", { args, timeout, stdin });
// Итог по журналу awg2: строки «√», «→» и «▲», последние две-три
function outcome(log, fallback) {
  const lines = (log || "").split("\n").filter((l) => /^\s*[√→▲]/.test(l)).map((l) => l.replace(/^\s*[√→]\s*/, "").trim());
  return lines.slice(-3).join("\n") || fallback;
}
// Быстрое действие: итог — подсказкой, ошибка — окном с журналом, затем
// экран перерисовывается (then(r) — вместо перерисовки), если с него не ушли
function quick(btn, title, args, then = render, timeout = 600) {
  return busy(btn, async (here) => {
    const r = await callR(args, { timeout });
    haptic(); toast("✅ " + outcome(r.log, title), 3500);
    if (here()) then(r);
  });
}
async function quickAsk(btn, question, title, args, then) {
  if (await confirmTg(question)) await quick(btn, title, args, then);
}
async function jobAsk(ctx, question, title, args, done) {
  if (await confirmTg(question)) await runJob(ctx, title, args, done);
}
// Журнал awg2 «Ключ : значение» → строки карточки; ● — хорошо, ▲ — внимание
const tone = (s) => (/^[●√]/.test(s) ? "ok" : /^[▲×]/.test(s) ? "warn" : /^○/.test(s) ? "muted" : "");
function logCard(log, ...head) {
  const rows = [];
  for (const raw of (log || "").split("\n")) {
    const l = raw.trim();
    if (!l || /^[━─═—–-]+$/.test(l)) continue;
    const m = l.match(/^([^:]{2,22}?)\s*:\s+(.+)$/);
    // Длинное значение — под названием, а не узким столбцом справа
    rows.push(!m ? h("div", { class: "small " + tone(l) }, l.replace(/^→\s*/, ""))
      : m[2].length > 26 ? h("div", { style: "padding:5px 0" }, h("div", { class: "muted" }, m[1]), h("div", { class: tone(m[2]) }, m[2]))
        : kv(m[1], h("span", { class: tone(m[2]) }, m[2])));
  }
  return h("div", { class: "card" }, head, rows);
}
// Вывод awg2 без рамок заголовков — на телефоне они переносятся в мусор
const plainLog = (text) => (text || "").split("\n").filter((l) => !/^[\s━─═]+$/.test(l) || !l.trim()).map(tidy).join("\n").trim();
// Длинный вывод (диагностика) — снизу, поверх экрана; text === false — без вывода
function logSheet(title, text) {
  let close = null;
  const box = h("div", { class: "sheet" }, h("h3", {}, title), text === false ? null : h("pre", {}, plainLog(text) || "пусто"),
    h("button", { onclick: () => close() }, "Закрыть"));
  close = sheetOpen(box);
}
// Переключатель строкой: onToggle(новое, here) — промис; ошибка оставляет как было
function switchRow(title, sub, on, onToggle) {
  const sw = h("div", { class: "switch" + (on ? " on" : "") });
  return h("div", { class: "card item", onclick: () => busy(null, async (here) => {
    const next = !sw.classList.contains("on");
    await onToggle(next, here);
    sw.classList.toggle("on", next);
    haptic();
  }) }, h("div", { class: "main" }, h("div", { class: "title wrap" }, title), sub ? h("div", { class: "sub wrap" }, sub) : null), sw);
}
// Файл с телефона в поле ввода (конфиги, профили)
function fileField(ta) {
  const input = h("input", { type: "file", accept: ".conf,.txt,text/plain", style: "display:none", onchange: async () => {
    const f = input.files[0];
    if (!f) return;
    if (f.size > 64 * 1024) return fail(new Error("Файл больше 64 КБ — это не конфиг"));
    ta.value = await f.text();
    toast("Загружен " + f.name);
  } });
  return [input, h("button", { class: "btn-block", style: "margin-top:0", onclick: () => input.click() }, "📎 Выбрать файл"),
    h("label", {}, "или вставь текст")];
}
// Кнопка «Скопировать» — с иконкой копирования, а не списка
const copyBtn = (label, text, cls = "btn-block") => h("button", { class: cls, onclick: () => copy(text) }, icon("copy"), label);
const btn = (label, onclick, cls) => h("button", { class: cls || null, onclick: (ev) => onclick(ev.currentTarget) }, label);
const hint = (text) => h("div", { class: "muted small", style: "margin:8px 4px" }, text);
// IPv4 и домен — как valid_ip и valid_domain в awg2: октет до 255 без ведущих
// нулей; метки домена не начинаются и не кончаются дефисом, одни цифры — не домен
const IP_RE = /^(0|[1-9]\d{0,2})\.(0|[1-9]\d{0,2})\.(0|[1-9]\d{0,2})\.(0|[1-9]\d{0,2})$/;
const validIp = (v) => { const m = IP_RE.exec(v); return !!m && m.slice(1).every((o) => +o <= 255); };
const DOMAIN_RE = /^(?=.{1,253}$)(?![\d.]+$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$/;
// Enter в поле — как нажатие кнопки формы (в многострочном — Ctrl+Enter)
function enterTo(button, ...fields) {
  fields.forEach((f) => f.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter" || ev.isComposing || (f.tagName === "TEXTAREA" && !(ev.ctrlKey || ev.metaKey))) return;
    ev.preventDefault();
    if (!button.disabled) button.click();
  }));
  return button;
}
const validPort = (v, min = 1) => /^\d{1,5}$/.test(v) && +v >= min && +v <= 65535;
// Порт AWG и обфускатора, как awg_port_ok в awg2: 1024-65535 или 443 — порт QUIC (HTTP/3)
const awgPortOk = (v) => validPort(v) && (+v >= 1024 || +v === 443);

// Строка меню раздела: иконка (из эмодзи в подписи), заголовок, пояснение, «›»
function menuItem(label, sub, onclick) {
  const m = EMOJI_RE.exec(label);
  const name = m && EMOJI_ICON[m[1]];
  return h("div", { class: "item", onclick }, name ? h("div", { class: "ibox" }, icon(name)) : null,
    h("div", { class: "main" }, h("div", { class: "title" }, name ? label.slice(m[0].length) : label),
      sub ? h("div", { class: "sub wrap" }, sub) : null),
    h("div", { class: "side" }, icon("chevron-right")));
}

// ── Обзор ─────────────────────────────────────────────────
// Выходы трафика и путь каждого клиента: напрямую, WARP, Xray (свой выход у
// клиента), tun2socks, exit-ноды. Цвет выхода — один на схеме, в таблице и списках.
const OUT_COLORS = ["var(--violet)", "var(--amber)", "var(--blue)", "var(--cyan)", "var(--red)", "var(--ok)"];
// Серверы подписки Xray — теги sub_…; имена выходов — из подписки (r.names)
const isSubTag = (t) => /^sub[2-9]?_/.test(t || "");
// Подписки из маршрута: номер, начало тегов, название (старый ответ без subs — одна, №1)
const routeSubs = (r) => (r && r.subs && r.subs.length ? r.subs
  : (r && (r.tags || []).some((t) => /^sub_/.test(t)) ? [{ id: 1, pfx: "sub_", name: r.sub_name || "" }] : []));
const subOf = (r, t) => routeSubs(r).find((x) => (t || "").startsWith(x.pfx));
// Имя выхода Xray там, где маршрута под рукой нет (карточки, Phobos) — из последнего списка клиентов
const xrayOutName = (t) => xrayNameMs((S.clients && S.clients.route) || {}, t);
const xrayName = (r, t) => ((r && r.names) || {})[t] || t;
// Итог последней проверки выхода: « · 120 мс», « · ✕» (не ответил) или ничего (не проверялся)
const xrayMs = (r, t) => { const m = ((r && r.ms) || {})[t]; return m == null ? "" : m > 0 ? ` · ${m} мс` : " · ✕"; };
const xrayNameMs = (r, t) => xrayName(r, t) + xrayMs(r, t);
const cutName = (t, n) => (t.length > n ? t.slice(0, n - 1) + "…" : t);
// subOpen — серверы подписки каждый своим выходом (только те, куда кто-то идёт);
// иначе — одним выходом «📡 название подписки», сервер клиента — в подсказке (det)
function exitsModel(rows, r, subOpen) {
  r = r || {};
  const ex = [{ id: "direct", name: "Напрямую", short: "Direct", c: "var(--muted)" }], det = {};
  const add = (id, name, short, c, grp, fixed) => {
    if (!ex.some((e) => e.id === id)) ex.push({ id, name, short, fixed, grp: grp || short, c: c || OUT_COLORS[(ex.length - 1) % OUT_COLORS.length] });
    return id;
  };
  const subExit = (sb) => add("x:sub" + sb.id, "📡 " + (sb.name || "Подписка"), cutName(sb.name || "Подписка", 14), null, "Xray", true);
  const kind = r.kind || "";
  const pick = (c) => {
    if (kind === "warp") return c.warp !== false ? add("warp", "WARP", "WARP", "var(--cyan)") : "direct";
    if (kind === "tun2socks") return c.tun2socks !== false ? add("t2s", "tun2socks", "tun2socks", "var(--blue)") : "direct";
    if (kind === "xray") {
      if (c.xray === false) return "direct";
      const out = c.xray_out || (r.main && r.main !== "balancer" ? r.main : "");
      if (isSubTag(out) && !subOpen && subOf(r, out)) { det[c.name] = xrayName(r, out); return subExit(subOf(r, out)); }
      if (isSubTag(out)) return add("x:" + out, "📡 " + xrayName(r, out), cutName(xrayName(r, out), 14), null, "Xray", true);
      return add("x:" + (out || "main"), out ? "Xray · " + xrayName(r, out) : r.main === "balancer" ? "Xray · балансировщик" : "Xray", out || "Xray", null, "Xray");
    }
    if (kind === "exits") {
      const v = c.exit_choice || "shared";
      if (v === "off") return "direct";
      return v === "shared" ? add("shared", "Exit-ноды WG · общий", "Exit WG", null, "Exit WG") : add("n:" + v, "Exit WG · " + v, v, null, "Exit WG");
    }
    return "direct";
  };
  const of = {};
  for (const c of rows) of[c.name] = pick(c);
  // Выходы, на которые сейчас никто не идёт, — тоже на схеме
  // Серверы подписки, куда никто не идёт, — не по одному: одним выходом подписки (или никак, если развёрнуто)
  if (kind === "xray" && r.per_client) (r.tags || []).forEach((t) => (isSubTag(t) ? (subOpen || !subOf(r, t) ? null : subExit(subOf(r, t)))
    : add("x:" + t, "Xray · " + xrayName(r, t), t, null, "Xray")));
  if (kind === "exits" && r.mode === "peers") (r.nodes || []).forEach((n) => add("n:" + n, "Exit WG · " + n, n, null, "Exit WG"));
  // Теги выходов Xray бывают длинными (proxy_страна_сервер_…) — коротко, 5 символов
  const xs = ex.filter((e) => e.id.startsWith("x:") && e.id !== "x:main" && !e.fixed), sh = xrayShort(xs.map((e) => e.short));
  xs.forEach((e) => { e.short = sh[e.short]; });
  // Подсказка выхода подписки: кто через какой её сервер
  ex.filter((e) => /^x:sub\d$/.test(e.id)).forEach((se) => {
    const dl = Object.keys(det).filter((n) => of[n] === se.id);
    se.tip = se.name + (dl.length ? "\n" + dl.map((n) => `${n} → ${det[n]}`).join("\n") : "");
  });
  return { ex, of, det, get: (id) => ex.find((e) => e.id === id) || ex[0] };
}
// Короткие имена выходов Xray: без общего начала всех тегов и слова proxy/out —
// первые 5 символов; совпали у двух выходов — по символу больше, пока не различатся
function xrayShort(tags) {
  let pre = "";
  if (tags.length > 1) {
    pre = tags.reduce((p, t) => { while (!t.startsWith(p)) p = p.slice(0, -1); return p; });
    pre = pre.slice(0, pre.search(/[_\-.\s][^_\-.\s]*$/) + 1);
  }
  let base = tags.map((t) => t.slice(pre.length).replace(/^(proxy|outbound|out|xray)(?=[_\-.\s]|$)/i, "")
    .replace(/^[_\-.\s]+/, "") || t);
  // Остались огрызки вроде «1» и «2» (out-1, out-2) — лучше теги как есть
  if (base.some((b) => b.length < 2)) base = tags;
  const cut = (b, n) => b.slice(0, n).replace(/[_\-.\s]+$/, "") || b.slice(0, n);
  const res = {};
  tags.forEach((t, i) => {
    let n = 5;
    while (n < base[i].length && base.some((b, j) => j !== i && cut(b, n) === cut(base[i], n))) n++;
    res[t] = cut(base[i], n);
  });
  return res;
}
// Подпись выхода: длинный тег Xray — «Xray · коротко», полное имя — подсказкой
const exitLabel = (e, max = 24) => (e.name.length <= max ? e.name
  : e.grp === "Xray" && e.id !== "x:main" ? "Xray · " + e.short : e.name.slice(0, max - 1) + "…");
const routeChip = (c, mdl) => { const e = mdl.get(mdl.of[c.name]); return h("span", { class: "rt", title: e.name }, h("i", { style: `background:${e.c}` }), e.short); };

// Скорость: байт/с → «12.4 Мбит/с»
function fmtRate(bps) {
  const bit = (bps || 0) * 8;
  if (bit >= 1e9) return [(bit / 1e9).toFixed(2), "Гбит/с"];
  if (bit >= 1e6) return [(bit / 1e6).toFixed(bit >= 1e8 ? 0 : 1), "Мбит/с"];
  return [(bit / 1e3).toFixed(bit >= 1e5 ? 0 : 1), "Кбит/с"];
}
const rateText = (bps) => fmtRate(bps).join(" ");

// Маршруты трафика: полоса — доля выходов в трафике за сегодня, под ней выходы
// списком — имя целиком, сколько клиентов и сколько в сети, сегодня, клиенты чипами
function routesView(rows, mdl) {
  const by = {};
  for (const c of rows) {
    const id = mdl.of[c.name], x = by[id] || (by[id] = { e: mdl.get(id), clients: [], today: 0 });
    x.clients.push(c); x.today += c.today || 0;
  }
  // Выход, куда сейчас никто не идёт (свободный выход Xray, нода), — в конце списка
  const list = mdl.ex.map((e) => by[e.id] || { e, clients: [], today: 0 })
    .filter((x) => x.clients.length || x.e.id !== "direct")
    .sort((a, b) => (b.today - a.today) || (b.clients.length - a.clients.length));
  const total = list.reduce((a, x) => a + x.today, 0);
  // Сегодня трафика ещё не было — доли по числу клиентов
  const share = (x) => (total ? x.today / total : x.clients.length / Math.max(1, rows.length));
  const pct = (x) => Math.round(share(x) * 100);
  const bar = h("div", { class: "rbar", role: "img",
    "aria-label": list.filter((x) => share(x) > 0).map((x) => `${x.e.name} ${pct(x)}%`).join(", ") },
  list.filter((x) => share(x) > 0).map((x) => h("i", { style: `flex:${share(x).toFixed(4)};background:${x.e.c}`, title: `${x.e.name} · ${pct(x)}%` })));
  const MAXCHIPS = 8;
  // Клиенты выхода чипами; «ещё N» раскрывает всех — в области с прокруткой,
  // блок не растёт (запоминается, пока открыт обзор)
  const open = S.chipsOpen || (S.chipsOpen = {});
  const chips = (id, clients) => {
    const rc = h("div", { class: "rc" });
    const fill = () => {
      const all = !!open[id], n = clients.length;
      rc.classList.toggle("open", all);
      rc.replaceChildren(...(all ? clients : clients.slice(0, MAXCHIPS)).map((c) => h("a", {
        class: "cchip" + (c.blocked ? " bad" : c.online ? " on" : ""),
        title: ((mdl.det || {})[c.name] ? mdl.det[c.name] + " · " : "") + (c.blocked ? blockedWord(c) : seen(c)),
        onclick: (ev) => { ev.stopPropagation(); go("/client/" + encodeURIComponent(c.name)); } }, c.name)),
      n > MAXCHIPS ? h("a", { class: "xmore", role: "button",
        onclick: (ev) => { ev.stopPropagation(); open[id] = !all; fill(); } }, all ? "свернуть" : `ещё ${n - MAXCHIPS}`) : null);
    };
    fill();
    return rc;
  };
  return [
    bar,
    h("div", { class: "rcap" }, total ? `сегодня ${fmtBytes(total)}` : "сегодня трафика ещё не было — доля по числу клиентов"),
    h("div", { class: "rlist" }, list.map((x) => {
      const on = x.clients.filter((c) => c.online).length, n = x.clients.length;
      const clients = sortRows(x.clients, "activity");
      // Выход подписки — какие её серверы заняты
      const srv = /^x:sub\d$/.test(x.e.id) ? x.clients.map((c) => (mdl.det || {})[c.name]).filter((v, i, a) => v && a.indexOf(v) === i) : [];
      return h("div", { class: "rx", onclick: () => go("/tunnels") },
        h("i", { class: "sw", style: `background:${x.e.c}` }),
        h("div", { class: "rm" }, h("b", { title: x.e.tip || x.e.name }, exitLabel(x.e)),
          h("span", {}, n ? `${n} ${plural(n, "клиент", "клиента", "клиентов")}` + (on ? ` · ${on} в сети` : " · никого в сети") : "никто не идёт"),
          srv.length ? h("span", { class: "small muted" }, "серверы: " + srv.join(", ")) : null,
          n ? chips(x.e.id, clients) : null),
        h("div", { class: "rv" }, fmtBytes(x.today), h("small", {}, share(x) ? pct(x) + "%" : "—")));
    })),
  ];
}

// Клиенты WG + обфускатора в виде «список»: строка на выход (напрямую, WARP),
// клиенты чипами (нажатие — карточка клиента обфускатора)
function wgobfRoutes(wrows, wmdl) {
  const groups = wmdl.ex.map((e) => ({ e, rows: wrows.filter((c) => wmdl.of[c.name] === e.id) })).filter((g) => g.rows.length);
  return h("div", { class: "rlist" }, groups.map(({ e, rows }) => {
    const on = rows.filter((c) => c.online).length, n = rows.length, total = rows.reduce((a, c) => a + (c.today || 0), 0);
    return h("div", { class: "rx", onclick: () => go("/wgobf") },
      h("i", { class: "sw", style: `background:${e.c}` }),
      h("div", { class: "rm" }, h("b", {}, `wgobf0 → ${e.id === "direct" ? "напрямую" : exitLabel(e)}`),
        h("span", {}, `${n} ${plural(n, "клиент", "клиента", "клиентов")}` + (on ? ` · ${on} в сети` : " · никого в сети")),
        h("div", { class: "rc" }, sortRows(rows, "activity").map((c) => h("a", { class: "cchip" + (c.online ? " on" : ""), title: c.sub,
          onclick: (ev) => { ev.stopPropagation(); go("/wgobf/client/" + encodeURIComponent(c.name)); } }, c.name)))),
      h("div", { class: "rv" }, fmtBytes(total), h("small", {}, "с запуска")));
  }));
}

// Выход клиента обфускатора: direct | warp | xray[:выход] | exits[:нода]. Работает
// только поднятый туннель (в сводке обфускатора warp/xray/exits === "up"), остальные —
// честно «пока напрямую»
const WG_TUN = { warp: "WARP", xray: "Xray", exits: "exit-ноды" };
const wgobfSplit = (route) => { const p = (route || "direct").split(":"); return [p[0], p.slice(1).join(":")]; };
const wgobfRouteLabel = (route) => {
  const [k, sub] = wgobfSplit(route);
  return k === "warp" ? "через WARP" : k === "xray" ? (sub ? "через Xray: " + xrayOutName(sub) : "через Xray")
    : k === "exits" ? (sub ? "через exit-ноду " + sub : "через exit-ноды") : "напрямую";
};
const wgobfIdle = (route, d) => {
  const k = wgobfSplit(route)[0], st = (d || {})[k] || "none";
  if (!WG_TUN[k] || st === "up") return "";
  return k === "exits" ? (st === "off" ? "exit-ноды выключены" : "exit-нод нет") : `${WG_TUN[k]} ${st === "off" ? "выключен" : "не настроен"}`;
};
const wgobfRouteText = (route, d) => { const idle = wgobfIdle(route, d); return idle ? idle + " — пока напрямую" : wgobfRouteLabel(route); };
// Выходы на выбор — только настроенные туннели; свои выходы Xray — если Xray их умеет
const wgobfRouteOpts = (d) => {
  const on = (k) => d[k] && d[k] !== "none", nodes = d.exit_nodes || [];
  return [["direct", "Напрямую"]].concat(on("warp") ? [["warp", "WARP"]] : [],
    on("xray") ? [["xray", "Xray"]].concat((d.xray_tags || []).filter((t) => !isSubTag(t)).map((t) => ["xray:" + t, "Xray · " + xrayOutName(t)])) : [],
    on("exits") ? [["exits", "Exit-ноды"]].concat(nodes.length > 1 ? nodes.map((n) => ["exits:" + n, "Нода " + n]) : []) : []);
};
const wgobfPick = (d, cur, apply) => {
  const chip = ([v, l]) => h("button", { class: v === cur ? "on" : null, "data-v": v, title: l,
    onclick: (ev) => (v === cur ? null : apply(ev.currentTarget, v)) }, l);
  const xt = d.xray && d.xray !== "none" ? (d.xray_tags || []) : [], rr = (S.clients && S.clients.route) || {};
  const sl = routeSubs(Object.assign({}, rr, { tags: xt }));
  return [h("div", { class: "chips rchips" }, wgobfRouteOpts(d).map(chip)),
    sl.map((sb) => { const ts = xt.filter((t) => t.startsWith(sb.pfx));
      return ts.length ? subGroup(ts.map((t) => ["xray:" + t, xrayOutName(t)]), cur, chip, sb.name,
        cur.startsWith("xray:" + sb.pfx) ? xrayOutName(cur.slice(5)) : "") : null; })];
};
// Серверы подписки на выбор — свёрнутым списком «📡 название (N)»; открыт, если
// выбран один из них
function subGroup(opts, cur, chip, name, curName) {
  return h("details", { class: "subgrp", open: curName ? "" : null },
    h("summary", {}, `📡 ${name || "Подписка"}` + (curName ? `: ${curName}` : "") + ` · ${opts.length}`),
    h("div", { class: "chips rchips" }, opts.map(chip)));
}
// Туннель выхода выключен (настроен) — кнопка «Включить» прямо под выбором
const wgobfOnBtn = (ctx, route, d, all) => {
  const k = wgobfSplit(route)[0];
  return WG_TUN[k] && d[k] === "off" ? btn("▶️ Включить " + TUN_NAME[k], (b) => wgobfTunnelOn(ctx, b, k, all), "btn-block") : null;
};
// Выход выбран: туннель маршрута выключен — включить его отсюда же. Одновременно
// работает только один туннель: другой — спросить и выключить (как на экране «Туннели»)
async function wgobfRouteGo(ctx, b, who, v, d) {
  const k = wgobfSplit(v)[0], all = who === "all", here = stay();
  const ok = await busy(b, async () => {
    if (v.indexOf("xray") === 0 && d.xray === "up") toast("Перенастраиваю Xray…", 4000);
    await callR(["wgobf", "route", who, v]);
    haptic(); toast(`${all ? "Клиенты обфускатора" : "Выход " + who}: ${wgobfRouteLabel(v)}`); return true;
  });
  if (!ok || !here()) return;            // ушли с экрана — спрашивать и обновлять уже нечего
  if (!WG_TUN[k] || d[k] !== "off") return render();
  return wgobfTunnelOn(ctx, b, k, all);
}
async function wgobfTunnelOn(ctx, b, k, all) {
  const here = stay();
  const [t, e] = await Promise.all([call("tunnels", "status").catch(() => null),
    k === "exits" ? call("exits", "status").catch(() => null) : null]);
  if (!here()) return;
  const other = Object.keys(TUN_DOWN).filter((x) => x !== k && (t || {})[x] === "up");
  const name = TUN_NAME[k], was = other.map((x) => TUN_NAME[x]).join(", ");
  // Exit-ноды — в их режиме, как на экране «Туннели»: «все» уводит и клиентов AWG
  const mode = (e || {}).mode === "peers" ? "peers" : "all";
  const now = `${name} ${k === "exits" ? "выключены" : "выключен"} — ${all ? "клиенты пока идут" : "клиент пока идёт"} напрямую.`
    + (k === "exits" && mode === "all" ? " Режим exit-нод «все клиенты»: через них пойдут и клиенты AWG." : "");
  if (!await confirmTg(other.length ? `${now} Сейчас работает ${was}, а одновременно — только один туннель. Выключить ${was} `
    + `и включить ${name}? Кто идёт через ${was}, пойдёт напрямую, пока его не включат.` : `${now} Включить ${name}?`)) return here() && render();
  if (!await busy(b, async () => { for (const x of other) await callR(TUN_DOWN[x]); return true; })) return here() && render();
  if (k !== "exits") return runJob(ctx, "Включение " + name, [k, "up"]);
  return busy(b, async () => {
    const r = await callR(["exits", "up", mode]);
    haptic(); toast("✅ " + outcome(r.log, "Exit-ноды включены"), 3500); if (here()) render();
  });
}

// Схема: клиенты → сервер → выходы. Клиентов много — показаны самые активные.
// opt — та же схема для WG + обфускатора: свой узел (hub), куда ведут нажатия
// (hubPath, cpath, exitPath), подпись трафика выхода (esub), ключ прокрутки (key)
function topology(el, rows, mdl, srvLabel, opt) {
  opt = opt || {};
  const hub = opt.hub || "awg0", stKey = "topoSt" + (opt.key || "");
  const cpath = opt.cpath || ((n) => "/client/" + encodeURIComponent(n));
  const esub = opt.esub || ((v) => `${fmtBytes(v)} сегодня`);
  const W = Math.max(300, el.clientWidth || 600), narrow = W < 560, MAXC = 6;
  const shown = sortRows(rows, "activity").sort((a, b) => (b.online - a.online) || ((b.today || 0) - (a.today || 0)));
  // Клиентов больше, чем влезает, — схема той же высоты, а столбец клиентов
  // листается внутри неё (колесо, тачпад, палец); awg0 и выходы стоят на месте
  const scroll = shown.length > MAXC;
  const cname = (c) => (c.name.length > 16 ? c.name.slice(0, 15) + "…" : c.name);
  const exits = mdl.ex.filter((e) => e.id !== "direct" || shown.some((c) => mdl.of[c.name] === "direct") || mdl.ex.length === 1);
  const row = narrow ? 44 : 46, Hc = Math.max(scroll ? MAXC : shown.length, exits.length, 2) * row + 24;
  const cap = scroll ? 22 : 0, Hh = Hc + cap;
  const exLabel = (e) => (narrow ? (e.short.length > 10 ? e.short.slice(0, 9) + "…" : e.short) : exitLabel(e));
  // На телефоне поля под подписи — по самой длинной подписи, остальное — линиям
  let cx = 190, exX = W - 200;
  if (narrow) {
    const tw = topology.tw || (topology.tw = document.createElement("canvas").getContext("2d"));
    tw.font = `600 12px ${(getComputedStyle(document.documentElement).getPropertyValue("--sans") || "system-ui").trim()}`;
    const widest = (list) => Math.max(0, ...list.map((t) => tw.measureText(t).width));
    cx = Math.round(Math.min(130, Math.max(64, widest(shown.map((c) => cname(c))) + 26)));
    exX = Math.round(W - Math.min(116, Math.max(54, widest(exits.map(exLabel)) + 28)));
  }
  const sx = narrow ? Math.round((cx + 9 + exX - 11) / 2) : W / 2, sy = Hc / 2;
  const spread = (i, k) => 12 + row / 2 + i * (Hc - 24 - row) / ((k - 1) || 1) + (k === 1 ? (Hc - 24 - row) / 2 : 0);
  const cy = (i) => (scroll ? 12 + row / 2 + i * row : spread(i, shown.length)), ey = (i) => spread(i, exits.length);
  const sw = narrow ? 66 : 124, sh = narrow ? 72 : 96;
  const bez = (x1, y1, x2, y2) => { const m = (x1 + x2) / 2; return `M${x1},${y1} C${m},${y1} ${m},${y2} ${x2},${y2}`; };
  const esc = (t) => String(t).replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));
  const sum = {}, maxT = Math.max(1, ...rows.map((c) => c.today || 0));
  rows.forEach((c) => { const e = mdl.of[c.name]; sum[e] = (sum[e] || 0) + (c.today || 0); });
  const maxE = Math.max(1, ...Object.values(sum));
  const csub = (c) => c.sub || (c.blocked ? blockedWord(c) : c.online ? `${fmtBytes(c.today || 0)} сегодня` : c.handshake ? `${fmtDur(c.ago)} назад` : "не подключался");
  const ctitle = (c) => `${c.name} → ${mdl.get(mdl.of[c.name]).name}` + ((mdl.det || {})[c.name] ? ": " + mdl.det[c.name] : "");
  // Линии клиент → awg0 (у листаемого столбца — только видимых клиентов)
  const links = (y0) => {
    let p = "";
    shown.forEach((c, i) => {
      const y = cy(i) - y0;
      if (y < 6 || y > Hc - 6) return;
      const e = mdl.get(mdl.of[c.name]), d = bez(cx + 9, y, sx - sw / 2, sy), t = (c.today || 0) / maxT;
      p += `<path class="link ${c.online ? "" : "off"}" data-c="${esc(c.name)}" data-e="${esc(e.id)}" d="${d}" stroke="${c.blocked ? "var(--red)" : e.c}"/>`;
      if (c.online) p += `<path class="flow" data-c="${esc(c.name)}" data-e="${esc(e.id)}" d="${d}" stroke="${e.c}" style="animation-duration:${(7 - t * 4.5).toFixed(1)}s"/>`;
    });
    return p;
  };
  // Толщина линии к выходу — трафик за сегодня; бегущие точки — только пока через
  // выход идёт кто-то в сети (никого нет — линия стоит)
  const used = new Set(rows.filter((c) => c.online && !c.blocked).map((c) => mdl.of[c.name]));
  let s = "";
  exits.forEach((e, j) => {
    const d = bez(sx + sw / 2, sy, exX - 11, ey(j)), t = (sum[e.id] || 0) / maxE;
    s += `<path class="link${used.has(e.id) ? "" : " idle"}" data-e="${esc(e.id)}" d="${d}" stroke="${e.c}" style="stroke-width:${(1.4 + t * 2.4).toFixed(1)}"/>`;
    if (used.has(e.id)) s += `<path class="flow" data-e="${esc(e.id)}" d="${d}" stroke="${e.c}" style="animation-duration:${(5.5 - t * 3.5).toFixed(1)}s"/>`;
  });
  if (!scroll) {
    s += links(0);
    shown.forEach((c, i) => {
      const col = c.blocked ? "var(--red)" : c.online ? "var(--ok)" : "var(--dim)";
      s += `<g class="node" data-c="${esc(c.name)}" data-e="${esc(mdl.of[c.name])}"><title>${esc(ctitle(c))}</title>
        <circle cx="${cx}" cy="${cy(i)}" r="${c.online ? 6 : 5}" fill="${col}"/>
        ${c.online ? `<circle cx="${cx}" cy="${cy(i)}" r="10" fill="none" stroke="${col}" stroke-opacity=".3"/>` : ""}
        <text class="lbl" x="${cx - 16}" y="${cy(i) + (narrow ? 4 : 0)}" text-anchor="end">${esc(cname(c))}</text>
        ${narrow ? "" : `<text class="lbl2" x="${cx - 16}" y="${cy(i) + 14}" text-anchor="end">${esc(csub(c))}</text>`}</g>`;
    });
  } else {
    s += `<g class="cl"></g><text class="lbl2" x="${cx - 16}" y="${Hh - 6}" text-anchor="end">↕ ${shown.length} ${plural(shown.length, "клиент", "клиента", "клиентов")}</text>`;
  }
  s += `<g class="node" data-srv="1"><rect x="${sx - sw / 2}" y="${sy - sh / 2}" width="${sw}" height="${sh}" rx="16" fill="var(--panel2)" stroke="var(--acc)" stroke-width="1.5"/>
    <image class="tz" x="${sx - 18}" y="${sy - sh / 2 + 8}" width="36" height="36" href="${tzIcon()}"/>
    <text class="lbl" x="${sx}" y="${sy + (narrow ? 26 : 18)}" text-anchor="middle">${esc(hub)}</text>
    ${narrow ? "" : `<text class="lbl2" x="${sx}" y="${sy + 34}" text-anchor="middle">${esc(srvLabel)}</text>`}</g>`;
  exits.forEach((e, j) => {
    s += `<g class="node" data-e="${esc(e.id)}"><title>${esc(e.tip || e.name)}</title><rect x="${exX - 11}" y="${ey(j) - 11}" width="22" height="22" rx="7" fill="${e.c}"/>
      <text class="lbl" x="${exX + 20}" y="${ey(j) + (narrow ? 4 : 0)}">${esc(exLabel(e))}</text>
      ${narrow ? "" : `<text class="lbl2" x="${exX + 20}" y="${ey(j) + 14}">${esc(esub(sum[e.id] || 0))}</text>`}</g>`;
  });
  el.innerHTML = `<svg viewBox="0 0 ${W} ${Hh}" height="${Hh}" role="img" aria-label="Маршруты трафика: клиенты, ${esc(hub)}, выходы">${s}</svg>`;
  if (scroll) {
    // Столбец клиентов — обычная прокрутка браузера; линии перерисовываются по ней
    const prev = S[stKey] || 0;
    const inner = h("div", { class: "tci", style: `height:${shown.length * row + 24}px` }, shown.map((c, i) => h("div", {
      class: "node tc", "data-c": c.name, "data-e": mdl.of[c.name], title: ctitle(c), style: `top:${cy(i) - row / 2}px;height:${row}px` },
    h("span", { class: "tn" }, h("b", {}, cname(c)), narrow ? null : h("small", {}, csub(c))),
    h("i", { class: "dot" + (c.blocked ? " bad" : c.online ? " on" : "") }))));
    const col = h("div", { class: "tcl", style: `width:${cx + 14}px;height:${Hc}px` }, inner);
    el.append(col);
    const g = el.querySelector("g.cl");
    let raf = 0;
    const redraw = () => { raf = 0; S[stKey] = col.scrollTop; g.innerHTML = links(col.scrollTop); };
    col.addEventListener("scroll", () => { if (!raf) raf = requestAnimationFrame(redraw); }, { passive: true });
    col.scrollTop = prev;
    redraw();
  }
  // Наведение — путь клиента или выхода; нажатие — карточка клиента или туннели
  el.querySelectorAll(".node").forEach((g) => {
    g.addEventListener("mouseenter", () => {
      if (g.dataset.srv) return;
      const c = g.dataset.c, e = g.dataset.e;
      el.classList.add("dimmed");
      el.querySelectorAll("[data-e]").forEach((p) => {
        p.classList.toggle("hl", c ? p.dataset.c === c || (!p.dataset.c && p.dataset.e === e) : p.dataset.e === e);
      });
    });
    g.addEventListener("mouseleave", () => { el.classList.remove("dimmed"); el.querySelectorAll(".hl").forEach((p) => p.classList.remove("hl")); });
    g.addEventListener("click", () => go(g.dataset.srv ? opt.hubPath || "/server" : g.dataset.c ? cpath(g.dataset.c)
      : opt.exitPath || "/tunnels"));
  });
}

// Окна, которые листаются пальцем и вкладками (tabs — кнопки окон). Лента едет
// transform'ом, без scroll-snap — работает и в старом Edge. Неактивное окно
// сжато по высоте: короткое окно не тянет за собой высоту длинного; на время
// сдвига соседнее — не выше текущего. onGo(i) — окно сменилось
function swiper(slides, tabs, i0, onGo) {
  const track = h("div", { class: "ptrack" }, slides), el = h("div", { class: "pager" }, track);
  let cur = Math.max(0, Math.min(slides.length - 1, i0)), tmr = 0, x0 = null, y0 = 0, dx = 0, horiz = null, swiped = 0;
  const open = () => {
    const hh = slides[cur].offsetHeight;
    slides.forEach((s, k) => { if (k !== cur) { s.style.maxHeight = hh + "px"; s.classList.remove("off"); s.classList.add("peek"); } });
  };
  const settle = () => slides.forEach((s, k) => {
    s.classList.remove("peek"); s.style.maxHeight = ""; s.classList.toggle("off", k !== cur); s.setAttribute("aria-hidden", String(k !== cur));
  });
  const show = (i, anim) => {
    i = Math.max(0, Math.min(slides.length - 1, i));
    const was = cur;
    clearTimeout(tmr);
    if (anim) open();
    cur = i;
    track.style.transition = anim ? "" : "none";
    track.style.transform = `translateX(${-100 * cur}%)`;
    tabs.forEach((b, k) => { b.classList.toggle("on", k === cur); b.setAttribute("aria-pressed", String(k === cur)); });
    if (anim) tmr = setTimeout(settle, 320); else settle();
    if (i !== was) onGo(i);
  };
  tabs.forEach((b, k) => b.addEventListener("click", () => show(k, true)));
  // Палец: в сторону — листает, вверх-вниз — прокрутка страницы как обычно
  const start = (x, y) => { x0 = x; y0 = y; dx = 0; horiz = null; };
  const move = (x, y, ev) => {
    if (x0 == null) return;
    if (horiz == null) {
      if (Math.abs(x - x0) < 8 && Math.abs(y - y0) < 8) return;
      horiz = Math.abs(x - x0) > Math.abs(y - y0);
      if (horiz) { clearTimeout(tmr); open(); track.style.transition = "none"; }
    }
    if (!horiz) return;
    if (ev.cancelable) ev.preventDefault();
    dx = (x - x0) / zoomK();
    // За крайним окном лента тянется туго
    const edge = (cur === 0 && dx > 0) || (cur === slides.length - 1 && dx < 0);
    track.style.transform = `translateX(${-cur * track.clientWidth + (edge ? dx / 3 : dx)}px)`;
  };
  const end = () => {
    if (x0 == null) return;
    x0 = null;
    if (!horiz) return;
    swiped = Date.now();
    const need = Math.min(60, track.clientWidth / 5);
    show(cur + (dx < -need ? 1 : dx > need ? -1 : 0), true);
  };
  el.addEventListener("touchstart", (ev) => { if (ev.touches.length === 1) start(ev.touches[0].clientX, ev.touches[0].clientY); else x0 = null; },
    { passive: true });
  el.addEventListener("touchmove", (ev) => { if (ev.touches.length === 1) move(ev.touches[0].clientX, ev.touches[0].clientY, ev); }, { passive: false });
  el.addEventListener("touchend", end);
  el.addEventListener("touchcancel", end);
  if (!("ontouchstart" in window) && window.PointerEvent) {
    // Сенсорный экран без touch-событий (Edge): те же жесты указателем, мышь — вкладками
    el.addEventListener("pointerdown", (ev) => { if (ev.pointerType !== "mouse" && ev.isPrimary) start(ev.clientX, ev.clientY); });
    el.addEventListener("pointermove", (ev) => { if (ev.pointerType !== "mouse" && ev.isPrimary) move(ev.clientX, ev.clientY, ev); });
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
  }
  // Пролистнул — отпущенный палец не нажимает узел схемы под ним
  el.addEventListener("click", (ev) => { if (Date.now() - swiped < 400) { ev.stopPropagation(); ev.preventDefault(); } }, true);
  show(cur, false);
  return el;
}

// Живая скорость — по счётчикам awg0 раз в 3 секунды, пока открыт обзор
function liveSvg(L) {
  const W = 300, Hh = 120, n = Math.max(L.rx.length, 2);
  const max = Math.max(1, ...L.rx, ...L.tx) * 1.15;
  const pts = (a) => a.map((v, i) => `${((i + n - a.length) * W / (n - 1)).toFixed(1)},${(Hh - v * Hh / max).toFixed(1)}`).join(" ");
  const el = svg("svg", { viewBox: `0 0 ${W} ${Hh}`, preserveAspectRatio: "none", "aria-hidden": "true" });
  el.innerHTML = `<defs><linearGradient id="lg" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="var(--cyan)" stop-opacity=".35"/>
      <stop offset="1" stop-color="var(--cyan)" stop-opacity="0"/></linearGradient></defs>
    ${[0.25, 0.5, 0.75].map((f) => `<line x1="0" x2="${W}" y1="${Hh * f}" y2="${Hh * f}" stroke="var(--line)" vector-effect="non-scaling-stroke"/>`).join("")}
    ${L.rx.length > 1 ? `<polygon points="${((n - L.rx.length) * W / (n - 1)).toFixed(1)},${Hh} ${pts(L.rx)} ${W},${Hh}" fill="url(#lg)"/>
    <polyline points="${pts(L.rx)}" fill="none" stroke="var(--cyan)" stroke-width="2" vector-effect="non-scaling-stroke"/>
    <polyline points="${pts(L.tx)}" fill="none" stroke="var(--acc)" stroke-width="2" vector-effect="non-scaling-stroke"/>` : ""}`;
  return el;
}
// «В сети» по живым счётчикам: от клиента за 45 с пришёл хоть пакет — keepalive
// шлёт их раз в 22-30 с. Рукопожатие в сводке держит отключившегося «в сети»
// ещё до 3 минут. Пока замеров меньше 45 с или они перестали приходить —
// верим сводке
const LIVE_IDLE = 45000;
function liveOnline(c, L) {
  const now = Date.now();
  if (!L || !L.since || !L.act || c.blocked || now - L.at > 10000) return c.online;
  const t = L.act[c.name];
  if (t && now - t < LIVE_IDLE) return true;
  return now - L.since < LIVE_IDLE ? c.online : false;
}

async function liveLoop(ctx, onTick) {
  const L = S.live || (S.live = { rx: [], tx: [], prev: null, per: {}, at: 0, act: {}, since: 0 });
  // Давние замеры не годятся: скорость и «в сети» считаются с нуля
  if (Date.now() - L.at > 30000) { L.prev = null; L.rx = []; L.tx = []; L.per = {}; L.act = {}; L.since = 0; }
  while (ctx.live()) {
    if (!document.hidden) {
      try {
        // Вкладка была скрыта: первый замер охватил бы весь провал — скорость и «в сети» считаются с нуля
        if (L.at && Date.now() - L.at > 10000) { L.prev = null; L.rx = []; L.tx = []; L.per = {}; L.act = {}; L.since = 0; }
        const d = (await post("/api/call", { args: ["traffic", "now"] }, true, 8000)).data;
        if (d && d.peers) {
          if (L.prev && d.ts > L.prev.ts) {
            const dt = d.ts - L.prev.ts, per = {};
            let rx = 0, tx = 0;
            for (const [n, [r, t]] of Object.entries(d.peers)) {
              const p = L.prev.peers[n];
              if (!p) continue;
              // Счётчик сбросился (рестарт awg0) — этот замер без прироста
              const a = Math.max(0, r - p[0]) / dt, b = Math.max(0, t - p[1]) / dt;
              per[n] = [a, b]; rx += a; tx += b;
              if (r > p[0]) L.act[n] = Date.now();             // от клиента пришёл пакет
            }
            // Клиенты WG + обфускатора (wgobf0) — в общую скорость сервера
            const wp = L.prev.wpeers || {};
            for (const [n, [r, t]] of Object.entries(d.wpeers || {})) {
              const p = wp[n];
              if (p) { rx += Math.max(0, r - p[0]) / dt; tx += Math.max(0, t - p[1]) / dt; }
            }
            L.rx.push(rx); L.tx.push(tx);
            if (L.rx.length > 60) { L.rx.shift(); L.tx.shift(); }
            L.per = per;
          }
          L.prev = d; L.at = Date.now(); L.since = L.since || L.at;
        }
      } catch (_) { /* сервер не ответил — следующий замер */ }
      // И без ответа: давний замер обзор показывает как «нет связи», а не застывшую скорость
      if (ctx.live()) onTick(L);
    }
    await new Promise((ok) => setTimeout(ok, 3000));
  }
}

// Журнал сроков и лимитов (/var/log/awg2-expire.log) → события
const EV_KIND = {
  limit: ["shield-off", "var(--red)", (n, x) => [`${n} заблокирован: лимит исчерпан`, x]],
  limit90: ["gauge", "var(--amber)", (n, x) => [`${n} израсходовал 90% лимита`, x]],
  unlimit: ["circle-check", "var(--ok)", (n, x) => [`${n} разблокирован`, x]],
  expired: ["hourglass", "var(--red)", (n, x) => [`${n}: срок истёк`, x]],
  warn1h: ["clock", "var(--amber)", (n, x) => [`${n}: срок истекает через час`, x]],
  meta: ["shield-off", "var(--red)", (n, x) => [`${n} заблокирован`, x]],
  unmeta: ["circle-check", "var(--ok)", (n, x) => [`${n}: метки исправлены`, x]],
  badmeta: ["triangle-alert", "var(--amber)", (n, x) => [`${n}: метка не действует`, x]],
  watchdog: ["refresh-cw", "var(--blue)", (n, x) => ["Таймер сроков и лимитов перезапущен", [n, x].filter(Boolean).join(" ")]],
};
function parseEvents(log) {
  const out = [];
  for (const line of (log || "").split("\n")) {
    const m = /^(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):\d\d (\w+): ?([^(]*?)\s*(?:\((.*)\))?\s*$/.exec(line.trim());
    if (!m || !EV_KIND[m[6]]) continue;
    const [ic, col, fn] = EV_KIND[m[6]];
    const [t, x] = fn(m[7].trim(), (m[8] || "").trim());
    out.push({ date: `${m[3]}.${m[2]}`, time: `${m[4]}:${m[5]}`, day: `${m[1]}-${m[2]}-${m[3]}`, ic, col, t, x, name: m[7].trim() });
  }
  return out.reverse();
}
const todayIso = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
const evRow = (e) => h("div", { class: "ev", style: e.name && !/\s/.test(e.name) ? "cursor:pointer" : null,
  onclick: e.name && !/\s/.test(e.name) && byName(e.name) ? () => go("/client/" + encodeURIComponent(e.name)) : null },
h("time", {}, e.day === todayIso() ? e.time : e.date), h("span", { class: "ic", style: `color:${e.col};background:color-mix(in srgb, ${e.col} 14%, transparent)` }, icon(e.ic)),
h("div", { class: "t" }, e.t, e.x ? h("span", { class: "x" }, e.x) : null));

// «Нужна перезагрузка» можно убрать крестиком — на этом устройстве и до нового
// повода: текст другой (новое ядро — другой номер), и замечание вернётся.
// Серьёзное (awg0 лежит, ядро без модуля) не убирается
const hiddenAlerts = () => { try { const a = JSON.parse(pref("hidden-alerts", "[]")); return Array.isArray(a) ? a : []; } catch (_) { return []; } };
const alertHidden = (t) => hiddenAlerts().indexOf(t) >= 0;
const hideAlert = (t) => setPref("hidden-alerts", JSON.stringify(hiddenAlerts().filter((x) => x !== t).concat([t]).slice(-10)));
// Повод сменился или пропал (перезагрузились) — «убрано» по нему забывается: тексты
// «обновлены пакеты» и «в памяти прежняя сборка модуля» не меняются, и без этого
// следующий такой повод остался бы скрытым навсегда. known — сводка получена
const forgetAlerts = (known, reason) => { const was = hiddenAlerts(), keep = was.filter((x) => x === reason);
  if (known && keep.length !== was.length) setPref("hidden-alerts", JSON.stringify(keep)); };
// Карточка замечаний: [текст, куда ведёт, можно убрать]
const alertCard = (alerts) => (alerts.length ? h("div", { class: "card warn", "data-name": "alerts" }, alerts.map(([a, path, can]) =>
  h("div", { class: "row", style: "cursor:pointer;padding:3px 0", onclick: () => go(path) }, icon("triangle-alert"), h("span", { class: "grow" }, a),
    can ? h("button", { class: "ibtn sm", "aria-label": "Убрать", title: "Убрать — до следующего раза",
      onclick: (ev) => { ev.stopPropagation(); hideAlert(a); render(); } }, icon("x")) : null))) : null);

// Предупреждения сервера — те же, что были на главной
function homeAlerts(d) {
  const s = d.server || {}, c = d.components || {}, t = d.tunnels || {};
  forgetAlerts(d.components, c.reboot);
  return [
    s.exists && !s.up ? ["awg0 не поднят — Сервер → Починить", "/server"] : null,
    t.xray_fail ? [t.xray_fail === "down" ? "Xray включён, но не запущен — перезапусти его"
      : "Xray: через выход трафик не идёт — проверь ссылку выхода", "/tunnels/xray"] : null,
    c.installed && c.reboot && !alertHidden(c.reboot) ? [c.reboot, "/server/module", !/не (собран|загружен)/.test(c.reboot)] : null,
    c.kernel_gap ? [`Ядро ${c.kernel_gap} без модуля AWG — пересобрать до перезагрузки`, "/server/module"] : null,
    d.update ? [`Доступна ${d.update} — обновить`, "/update"] : null,
  ].filter(Boolean);
}

// Трафик за период (кнопками, запоминается): линия по дням или неделям — всего сервера
// или одного клиента. Чей — выбирается в листе с поиском: ряд кнопок на сорок имён
// занимал весь экран. first — что загрузил обзор (homeExtraLoad); другой период и
// клиент — по нажатию
function trafficBox(first) {
  if (!first || !(first.total || first.since)) return null;
  const got = {}, wait = {}, key = (days, sel) => days + "|" + sel, sum = (c) => c.rx + c.tx;
  got[key(first.want || 14, "")] = first;
  const pills = h("div"), who = h("div", { class: "tfwho" }), body = h("div");
  const total = h("b", { class: "mono", style: "color:var(--text)" });
  const box = h("section", { class: "box", "data-name": "traffic" }, h("header", {}, h("h3", {}, "Трафик"),
    h("div", { class: "r" }, total)), h("div", { class: "in" }, pills, who, body));
  const now = () => trafDays("traffic-days", 14), pick = (name) => { setPref("traffic-client", name); draw(); };
  // Ответ на прежний выбор кладётся в got, а рисуется только нынешний; прежний график до ответа — бледный
  function load(days, sel) {
    const k = key(days, sel);
    if (!body.querySelector(".chart")) body.replaceChildren(loadingRow());
    body.setAttribute("aria-busy", "true");
    if (wait[k]) return;
    wait[k] = true;
    call("traffic", "daily", sel || "all", days).then((d) => { got[k] = d || {}; wait[k] = false; draw(); })
      .catch((e) => {
        wait[k] = false;
        if (now() !== days) return;
        if (!got[key(days, "")]) total.textContent = "—";
        body.removeAttribute("aria-busy");
        body.replaceChildren(h("div", { class: "bad" }, "❌ " + e.message));
      });
  }
  function draw() {
    const days = now(), t = got[key(days, "")];
    pills.replaceChildren(trafPills(days, (n) => { setPref("traffic-days", n); draw(); }));
    if (!t) { total.textContent = "…"; return load(days, ""); }
    const rows = t.clients || [], mine = rows.find((c) => c.name === pref("traffic-client", "")), sel = mine ? mine.name : "";
    total.textContent = fmtBytes(mine ? sum(mine) : t.total);
    const pct = (c) => { const p = sum(c) * 100 / (t.total || 1); return p && p < 1 ? "меньше 1%" : Math.round(p) + "%"; };
    who.replaceChildren(...(rows.length > 1 && t.total ? [
      h("button", { class: "tfpick", "aria-haspopup": "dialog", onclick: () => trafficPick(rows, sel, t.total, pick) }, icon(mine ? "user" : "users"),
        h("span", {}, h("b", {}, mine ? mine.name : "Все клиенты"),
          h("small", {}, mine ? pct(mine) + " трафика сервера" : `больше всех ${rows[0].name}, ${pct(rows[0])}`)),
        h("em", {}, String(rows.length)), icon("chevron-down")),
      mine ? h("button", { class: "tfall", title: "Все клиенты", "aria-label": "Показать всех клиентов", onclick: () => pick("") }, icon("x")) : null].filter(Boolean) : []));
    const one = got[key(days, sel)];
    if (t.total && !one) return load(days, sel);
    body.removeAttribute("aria-busy");
    body.replaceChildren(t.total ? lineChart(one, { H: 64 }) : h("div", { class: "muted small" }, "За этот период трафика не было."));
  }
  draw();
  return box;
}
// Чей трафик показать: все клиенты с объёмом и долей от самого большого, сверху поиск
function trafficPick(rows, sel, all, pick) {
  const sum = (c) => c.rx + c.tx, max = Math.max(1, ...rows.map(sum)), list = h("div", { class: "tflist" });
  const q = rows.length > 8 ? h("input", { type: "search", placeholder: "Имя клиента", "aria-label": "Найти клиента", autocomplete: "off" }) : null;
  let close = null;
  const row = (name, title, v, part) => h("button", { class: "tfrow" + (name === sel ? " on" : ""), "aria-pressed": String(name === sel), onclick: () => { close(); pick(name); } },
    h("b", {}, title), h("span", { class: "mono" }, v ? fmtBytes(v) : "нет"),
    part == null ? null : h("i", { "aria-hidden": "true" }, h("i", { style: `width:${v ? Math.max(1, part * 100).toFixed(1) : 0}%` })));
  const fill = () => {
    const s = (q ? q.value : "").trim().toLowerCase(), hits = rows.filter((c) => c.name.toLowerCase().indexOf(s) >= 0);
    list.replaceChildren(...[s ? null : row("", "Все клиенты", all), ...hits.map((c) => row(c.name, c.name, sum(c), sum(c) / max)),
      hits.length ? null : h("div", { class: "muted small", style: "padding:14px 6px" }, "Такого клиента нет")].filter(Boolean));
  };
  if (q) q.oninput = fill;
  fill();
  const box = h("div", { class: "sheet tfsheet", tabindex: "-1", "data-name": "traffic-pick" }, h("h3", {}, "Чей трафик показать"),
    q ? h("div", { class: "search" }, icon("search"), q) : null, list);
  close = sheetOpen(box);
  if (q && !desk()) box.focus({ preventScroll: true });      // на телефоне клавиатура сама не выскакивает
}

// События: две последних строки, по кнопке — до четырёх. «Очистить» прячет прежние на этом
// устройстве, журнал на сервере цел. Отметка — минута самого нового события и сколько их в ней
// было: пришедшее позже в ту же минуту не потеряется
function eventsBox(events) {
  const SHOW = 2, MAX = 4, at = (e) => e.day + " " + e.time;
  const feed = h("div", { class: "feed" }), foot = h("div", { class: "evfoot" });
  const clr = h("button", { class: "lnk", onclick: () => slide(() => {
    const k = at(events[0]);
    setPref("events-cut", k + "|" + events.filter((e) => at(e) === k).length); S.evOpen = false;
  }) }, "очистить");
  const el = box("События", [clr, linkTo("журнал →", "/log/expire")], feed, foot);
  el.setAttribute("data-name", "events");
  function fresh() {
    const [k, n] = pref("events-cut", "").split("|");
    if (!k) return events;
    const same = events.filter((e) => at(e) === k);
    return events.filter((e) => at(e) > k).concat(same.slice(0, Math.max(0, same.length - Number(n || 1))));
  }
  function paint() {
    const v = fresh(), top = Math.min(MAX, v.length), n = S.evOpen ? top : Math.min(SHOW, top);
    feed.replaceChildren(...v.slice(0, n).map(evRow));
    feed.hidden = !n; clr.hidden = !v.length;
    foot.replaceChildren(...(!events.length ? [h("span", { class: "muted small" }, "Блокировок по сроку и лимиту ещё не было.")]
      : !v.length ? [h("span", { class: "muted small" }, "Новых событий нет"), h("button", { class: "lnk", onclick: () => slide(() => setPref("events-cut", "")) }, "вернуть")]
        : top > SHOW ? [h("button", { class: "lnk", "aria-expanded": String(!!S.evOpen), onclick: () => slide(() => { S.evOpen = !S.evOpen; }) }, S.evOpen ? "свернуть" : `ещё ${top - SHOW}`)] : []));
    foot.hidden = !foot.childElementCount;
  }
  // Высота меняется плавно (на ПК блоки в ряд одной высоты — менять нечего); нажатая кнопка перерисована — фокус на её месте
  function slide(change) {
    const a = el.offsetHeight;
    change(); paint();
    const b = el.offsetHeight, f = foot.querySelector("button") || (clr.hidden ? null : clr);
    if (f && !el.contains(document.activeElement)) f.focus({ preventScroll: true });
    if (a !== b && !desk() && el.animate && !matchMedia("(prefers-reduced-motion: reduce)").matches)
      el.animate([{ height: a + "px", overflow: "hidden" }, { height: b + "px", overflow: "hidden" }], { duration: 320, easing: "cubic-bezier(.22, 1, .36, 1)" });
  }
  paint();
  return el;
}

// График одного клиента в его карточке: период — кнопками, запоминается
function clientTraffic(name) {
  const box = h("div"), pills = h("div", { style: "margin-top:12px" }), body = h("div");
  let gen = 0;
  async function load(first) {
    const my = ++gen, days = trafDays("client-days", 30);
    pills.replaceChildren(trafPills(days, (n) => { setPref("client-days", n); load(false); }));
    if (!first) body.replaceChildren(loadingRow());
    try {
      const t = await call("traffic", "daily", name, days);
      if (my !== gen) return;
      if (first && !(t && (t.total || t.since))) return;      // трафика ещё не было — и графика нет
      body.replaceChildren(t.total ? lineChart(t) : h("div", { class: "muted small" }, "За этот период трафика не было."));
      if (first) box.append(pills, body);
    } catch (e) { if (my === gen && !first) body.replaceChildren(h("div", { class: "bad" }, "❌ " + e.message)); }
  }
  load(true);
  return box;
}

const head = (eyebrow, h1, sub, acts) => h("div", { class: "head" },
  h("div", {}, eyebrow ? h("div", { class: "eyebrow" }, eyebrow) : null, h("h1", {}, h1), sub ? h("div", { class: "sub" }, sub) : null),
  acts && acts.length ? h("div", { class: "hacts" }, acts) : null);
// «Обзор»: день и время — под заголовком
function headDay(day, ...rest) {
  const el = head(null, ...rest);
  el.querySelector("h1").after(h("div", { class: "eyebrow day" }, day));
  return el;
}
const box = (title, right, ...kids) => h("section", { class: "box" }, h("header", {}, h("h3", {}, title), right ? h("div", { class: "r" }, right) : null),
  h("div", { class: "in" }, kids));
const linkTo = (text, path) => h("a", { onclick: () => go(path) }, text);
const kpi = (label, value, small, d, onclick) => h("div", { class: "kpi" + (onclick ? " tap" : ""), onclick },
  h("div", { class: "eyebrow" }, label), h("div", { class: "v" }, value, small ? (small instanceof Node ? small : h("small", {}, small)) : null),
  h("div", { class: "d" }, d));
// Текстовое значение (ОС, адрес) — переносится, а не режется многоточием
const kpiTxt = (...a) => { const k = kpi(...a); k.querySelector(".v").classList.add("txt"); return k; };
function uptimeParts(sec) {
  sec = Math.max(0, sec || 0);
  const d = Math.floor(sec / 86400), hh = Math.floor(sec % 86400 / 3600), mm = Math.floor(sec % 3600 / 60);
  return d ? [d, "д", hh, "ч"] : hh ? [hh, "ч", mm, "м"] : [mm, "м", null, null];
}
// Канал переключили, пока шёл запрос сводки: её канал — прежний, не затирать им
// только что выбранный (шапка показывала бы «стабильный» до следующей сводки)
let chanGen = 0;
function setStatus(d, gen) {
  S.status = d;
  S.version = d.version || S.version;
  if (gen === undefined || gen === chanGen) {
    S.channel = d.channel || S.channel;
    S.update = d.update || "";           // «↑» прежнего канала — тоже не затирать
  }
  favRefresh();
}

// Вторичное на главной (график трафика, события, клиенты Phobos) экран не
// держит: сводку и клиентов рисуем, как только пришли, а это ждём не дольше
// HOME_EXTRA_WAIT — опоздавшее дорисуется само, тем, что пришло. Дорисовка — со
// сводкой и клиентами, что уже на экране: без новых запросов (раньше она заново
// ждала awg2, и экран всё это время был притушен и не нажимался).
// Каждый заход на главную берёт свежее; идущий запрос не повторяется
const HOME_EXTRA_WAIT = 250;
let homeExtra = null, homeRedraw = null;
function homeExtraLoad() {
  if (homeExtra && !homeExtra.v) return homeExtra;
  const want = trafDays("traffic-days", 14);
  const p = Promise.all([call("traffic", "daily", "all", want).then((t) => t && Object.assign({ want }, t)).catch(() => null), callR(["log", "expire", "80"]).catch(() => null),
    call("wgobf", "clients").catch(() => null)]);
  const x = homeExtra = { p, v: null };
  p.then((v) => { x.v = v; });
  return x;
}

// Снимок обзора на устройстве: Mini App каждый раз открывается заново, и обзор
// ждал свежие сводки секунды. Теперь при открытии он сразу рисуется из прошлой
// сводки (не старше суток: панель открывают раз в несколько часов) с пометкой
// «обновляю… данные N назад», а свежая подменяет её, когда придёт. Только
// сводки — без ключей и конфигов, только в этом браузере; выход из веб-панели
// его стирает
const HOME_SNAP = "awg-home-snap", HOME_SNAP_MAX = 24 * 3600 * 1000;
let homeSnapUsed = false;
function homeSnapGet() {
  try {
    const s = JSON.parse(localStorage.getItem(HOME_SNAP) || "null");
    return s && Date.now() - s.at < HOME_SNAP_MAX && Array.isArray(s.main) && s.main[1] ? s : null;
  } catch (_) { return null; }
}
function homeSnapSave(main, extra) {
  try { localStorage.setItem(HOME_SNAP, JSON.stringify({ at: Date.now(), main, extra })); } catch (_) { /* нет места или запрещено — без снимка */ }
}
const homeSnapDrop = () => { try { localStorage.removeItem(HOME_SNAP); } catch (_) { /* нечего стирать */ } };

route(/^\/$/, async (ctx) => {
  const gen = chanGen;
  let redraw = homeRedraw;
  homeRedraw = null;
  // Первое открытие обзора на этой странице: свежего ещё нет, а снимок есть —
  // сразу он, свежие сводки грузятся следом и перерисовывают экран
  if (!redraw && !homeSnapUsed) {
    homeSnapUsed = true;
    const snap = homeSnapGet();
    if (snap) {
      const ex = homeExtraLoad();
      let clE = null;
      Promise.all([post("/api/me", ME_BODY), post("/api/status"), post("/api/clients").catch((e) => { clE = e; return null; })])
        .then((main) => { if (curPath() === "/") { homeRedraw = { ex, main, clErr: clE }; render(); } })
        .catch((e) => { if (curPath() === "/") toast("⚠️ Обзор не обновился: " + e.message, 5000); });
      redraw = { ex: { v: snap.extra || [null, null, null], p: ex.p }, main: snap.main, clErr: null, stale: true, age: Date.now() - snap.at };
    }
  }
  const stale = !!(redraw && redraw.stale), staleAge = stale ? redraw.age : 0;
  let clErr = redraw ? redraw.clErr : null;
  const ex = redraw ? redraw.ex : homeExtraLoad();
  const [me, d, cl] = redraw ? redraw.main
    : await Promise.all([post("/api/me", ME_BODY), post("/api/status"), post("/api/clients").catch((e) => { clErr = e; return null; })]);
  const extra = ex.v || await Promise.race([ex.p, new Promise((ok) => setTimeout(() => ok(null), HOME_EXTRA_WAIT))]);
  if (!extra) ex.p.then(() => { if (ctx.live() && curPath() === "/") { homeRedraw = { ex, main: [me, d, cl], clErr }; render(); } });
  const [traffic, evlog, wob] = extra || [null, null, null];
  S.me = me;
  setStatus(d, gen);
  // Клиенты из снимка — только для этого экрана: остальные берут свежих
  if (cl && !stale) { S.clients = cl; if (!S.sort) S.sort = cl.sort || "activity"; }
  if (!stale && d) homeSnapSave([me, d, cl], extra);
  drawTop();
  const s = d.server || {}, comp = d.components || {}, rows = (cl && cl.rows) || [], r = (cl && cl.route) || {};
  const subOpen = () => pref("routes-sub", "") === "open";
  let mdl = exitsModel(rows, r, subOpen());
  const alerts = homeAlerts(d);
  // Клиенты WG + обфускатора — своя схема под схемой AWG: wgobf0 → напрямую.
  // Трафик — счётчики WireGuard с запуска обфускатора, суточного учёта у него нет
  const wrows = (Array.isArray(wob) ? wob : []).map((c) => Object.assign({}, c, { online: wgobfOnline(c), blocked: false,
    handshake: c.ago != null, today: (c.rx || 0) + (c.tx || 0),
    sub: wgobfOnline(c) ? `в сети · ${fmtBytes((c.rx || 0) + (c.tx || 0))}` : c.ago != null ? `${fmtDur(c.ago)} назад` : "не подключался" }));
  // Выход клиентов Phobos — в полях клиента AWG: туннель их маршрута, если он сейчас
  // работает (активный туннель); tun2socks клиентов обфускатора не возит
  const wmap = wrows.map((c) => { const [k, sub] = wgobfSplit(c.route);
    return Object.assign({}, c, { warp: k === "warp", xray: k === "xray", xray_out: k === "xray" ? sub : "",
      exit_choice: k === "exits" ? sub || "shared" : "off" }); });
  const wroute = { kind: WG_TUN[r.kind] ? r.kind : "", main: r.main, names: r.names, sub_name: r.sub_name, subs: r.subs, tags: r.tags };
  let wmdl = exitsModel(wmap, wroute, subOpen());
  const won = wrows.filter((c) => c.online).length;
  for (const c of rows) c.online = liveOnline(c, S.live);
  const now = new Date();
  const day = now.toLocaleDateString("ru-RU", { weekday: "long", day: "numeric", month: "long" });
  const eyebrow = day.charAt(0).toUpperCase() + day.slice(1) + " · "
    + now.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })
    + (stale ? " · обновляю…" + (staleAge >= 120000 ? ` данные ${fmtDur(staleAge / 1000)} назад` : "") : "");
  const online = rows.filter((c) => c.online).length, byLimit = rows.filter((c) => c.blocked && c.blocked_by === "traffic").length;
  const byExp = rows.filter((c) => c.blocked && c.blocked_by === "expire").length;
  const byMeta = rows.filter((c) => c.blocked && c.blocked_by === "meta").length;
  const today = rows.reduce((a, c) => a + (c.today || 0), 0), month = rows.reduce((a, c) => a + (c.month || 0), 0);
  const foot = h("div", { class: "foot" }, WEB ? `${me.name} · веб-панель · ${me.bot}` : `${me.name} · ${me.owner ? "владелец" : "админ"} · бот ${me.bot}`);
  // Список клиентов не пришёл — не «Клиентов пока нет» и «Лимитов нет», а честно и с повтором
  const clFail = () => h("div", { class: "card warn", "data-name": "clients-error" },
    h("div", {}, "Не удалось загрузить клиентов" + (clErr && clErr.message ? ": " + clErr.message : "")),
    h("button", { class: "btn-block", onclick: () => render() }, "🔄 Повторить"));

  if (!s.exists) {
    // Сервера ещё нет: компоненты и мастер создания
    return ctx.put(headDay(eyebrow, "Сервер не создан", comp.installed ? "Компоненты стоят — осталось создать сервер: те же вопросы, что в меню awg2"
      : "Сначала компоненты AmneziaWG, затем сервер", [btn("✨ Создать сервер", () => go("/server/create"), "btn-primary"),
      btn("🖥 Сервер", () => go("/server"))]),
    alertCard(alerts),
    h("div", { class: "kpis" }, kpiTxt("система", d.os || "—", null, h("span", {}, d.kernel || "")),
      kpi("компоненты", comp.installed ? "есть" : "нет", null, h("span", {}, comp.module ? "модуль " + comp.module : "модуль не собран")),
      kpiTxt("адрес", d.ip || "—", null, h("span", {}, d.host || "")),
      kpi("аптайм", ...((p) => [p[0], p[1] + (p[2] != null ? ` ${p[2]}${p[3]}` : "")])(uptimeParts(d.uptime)), h("span", {}, "сервер не создан"))),
    foot);
  }

  const tun = rows.filter((c) => mdl.of[c.name] !== "direct").length;
  const via = mdl.ex.filter((e) => e.id !== "direct").map((e) => e.grp || e.short).filter((v, i, a) => a.indexOf(v) === i).join("/");
  const [uD, uDu, uH, uHu] = uptimeParts(d.uptime);
  const speedV = h("span", {}, "—"), speedU = h("small", {}, "Мбит/с");
  const speedD = h("span", { style: "display:contents" }, h("span", { class: "dn" }, "↓ приём"), h("span", { class: "up" }, "↑ отдача"));
  const lrx = h("span", {}, "—"), ltx = h("span", {}, "—"), lrxU = h("small", {}, "↓"), ltxU = h("small", {}, "↑");
  const chart = h("div", { class: "lsvg" }, liveSvg(S.live || { rx: [], tx: [] }));
  const livePill = pill("live", "ok"), liveT0 = Date.now();
  const topToday = [...rows].filter((c) => c.today).sort((a, b) => b.today - a.today).slice(0, 5);
  const tmax = Math.max(1, ...topToday.map((c) => c.today));
  const lims = rows.filter((c) => c.limit).map((c) => [c, Math.min(999, Math.round((c.used || 0) * 100 / c.limit))]).sort((a, b) => b[1] - a[1]);
  const nowS = Date.now() / 1000, D30 = 30 * 86400;
  const exps = rows.filter((c) => expLive(c) && c.expires - nowS < D30).sort((a, b) => a.expires - b.expires);
  // В обзоре — события только нынешних клиентов: удалённый (или прежний сервер)
  // остаётся в журнале, но не висит тут. Клиенты не загрузились — без отбора
  const names = new Set(rows.map((c) => c.name));
  const events = parseEvents(evlog && evlog.log).filter((e) => clErr || !cl || !e.name || /\s/.test(e.name) || names.has(e.name));
  // Маршруты трафика: схема (по умолчанию) или список — выбор запоминается на устройстве.
  // Есть клиенты WG + обфускатора — в блоке два окна, AWG и Phobos: листаются
  // свайпом и вкладками, открытое окно тоже запоминается
  const routesIn = h("div", { class: wrows.length ? null : "in" }), wgIn = h("div", { "data-name": "wgobf-routes" });
  const tA = h("small", {}), tW = h("small", {});
  const tabs = wrows.length ? [h("button", {}, "AWG ", tA), h("button", {}, "Phobos ", tW)] : [];
  const rlink = (i) => (i ? linkTo("обфускатор →", "/wgobf") : linkTo("туннели →", "/tunnels"));
  const rhLink = h("div", { class: "r" }, rlink(wrows.length && pref("routes-pane", "awg") === "w" ? 1 : 0));
  const vseg = (v) => h("div", { class: "seg rseg", role: "group", "aria-label": "Вид маршрутов" }, [["map", "схема"], ["list", "список"]].map(([k, t]) =>
    h("button", { class: v === k ? "on" : null, "aria-pressed": String(v === k), onclick: () => { setPref("routes", k); drawRoutes(); } }, t)));
  // Подпись окна Phobos: сколько идут через туннель, сколько ждут выключенный туннель
  const wtun = wrows.filter((c) => wmdl.of[c.name] !== "direct");
  const widle = wrows.filter((c) => (c.route || "direct") !== "direct" && wmdl.of[c.name] === "direct");
  const uniq = (v, i, a) => a.indexOf(v) === i;
  const wviaT = wtun.map((c) => { const e = wmdl.get(wmdl.of[c.name]); return e.grp || e.short; }).filter(uniq).join("/");
  const widleK = widle.map((c) => wgobfSplit(c.route)[0]).filter(uniq);
  const idleT = widleK.length !== 1 ? "туннель выключен" : widleK[0] === "exits" ? "exit-ноды выключены" : WG_TUN[widleK[0]] + " выключен";
  const wvia = [wtun.length ? (wtun.length === wrows.length ? "идут через " + wviaT : `через ${wviaT}: ${wtun.length}`) : "",
    widle.length ? (widle.length === wrows.length ? idleT + " — пока напрямую" : `${idleT} — ${widle.length} пока напрямую`) : ""]
    .filter(Boolean).join(" · ") || "идут напрямую";
  const wcap = () => h("div", { class: "muted small", style: "margin-top:6px" },
    `${won} из ${wrows.length} ${plural(wrows.length, "клиента", "клиентов", "клиентов")} в сети · ${wvia} · трафик с запуска wgobf0`);
  // Серверы подписки на схеме и в списке: одним выходом или каждый свой
  const hasSub = (r.tags || []).some(isSubTag);
  const sseg = () => (hasSub ? h("div", { class: "seg rseg", role: "group", "aria-label": "Серверы подписки" },
    [["", "📡 группой"], ["open", "по серверам"]].map(([k, t]) => h("button", { class: (subOpen() ? "open" : "") === k ? "on" : null,
      "aria-pressed": String((subOpen() ? "open" : "") === k), title: k ? "Каждый занятый сервер подписки — своим выходом"
        : "Серверы подписки — одним выходом; сервер клиента — в подсказке",
      onclick: () => { setPref("routes-sub", k); drawRoutes(); } }, t))) : null);
  const drawRoutes = () => {
    if (!ctx.live()) return;
    mdl = exitsModel(rows, r, subOpen()); wmdl = exitsModel(wmap, wroute, subOpen());
    const v = pref("routes", "map") === "list" ? "list" : "map";
    // Окно WG + обфускатора — тот же вид (схема или список), что у маршрутов AWG
    if (wrows.length) {
      tA.textContent = clErr ? "—" : `${rows.filter((c) => c.online).length}/${rows.length}`;
      tW.textContent = `${won}/${wrows.length}`;
      const wtopo = v === "map" ? h("div", { class: "topo" }) : null;
      wgIn.replaceChildren(h("div", { class: "rhead" }, wcap(), h("div", { class: "rsegs" }, sseg(), vseg(v))), wtopo || wgobfRoutes(wrows, wmdl));
      if (wtopo) requestAnimationFrame(() => { if (ctx.live()) topology(wtopo, wrows, wmdl, "WG + обфускатор",
        { hub: "wgobf0", hubPath: "/wgobf", exitPath: "/wgobf", key: "w", esub: (n) => `${fmtBytes(n)} с запуска`,
          cpath: (n) => "/wgobf/client/" + encodeURIComponent(n) }); });
    }
    if (clErr) { routesIn.replaceChildren(clFail()); return; }
    if (!rows.length) {
      routesIn.replaceChildren(h("div", { class: "empty" }, "Клиентов AWG пока нет — ", linkTo("создать первого", "/add")));
      return;
    }
    const topo = v === "map" ? h("div", { class: "topo" }) : null;
    routesIn.replaceChildren(
      h("div", { class: "rhead" },
        h("div", { class: "legend" }, v === "map" ? mdl.ex
          // «Напрямую» — в легенде, только если кто-то и правда идёт напрямую (как на схеме)
          .filter((e) => e.id !== "direct" || mdl.ex.length === 1 || rows.some((c) => mdl.of[c.name] === "direct"))
          .map((e) => h("span", { title: e.tip || e.name }, h("i", { style: `background:${e.c}` }), e.short)) : null),
        h("div", { class: "rsegs" }, sseg(), vseg(v))),
      ...(topo ? [topo] : routesView(rows, mdl)));
    if (topo) requestAnimationFrame(() => { if (ctx.live()) topology(topo, rows, mdl, `AWG ${s.proto || "?"}` + (srvHidden() ? "" : ` · :${s.port || "?"}`)); });
  };
  const routesBody = wrows.length ? h("div", { class: "in" }, h("div", { class: "seg ptabs", role: "group", "aria-label": "Окно маршрутов" }, tabs),
    swiper([routesIn, wgIn], tabs, pref("routes-pane", "awg") === "w" ? 1 : 0, (i) => {
      setPref("routes-pane", i ? "w" : "awg"); rhLink.replaceChildren(rlink(i)); })) : routesIn;
  const subText = () => [`${rows.filter((c) => c.online).length} из ${rows.length} ${plural(rows.length, "клиента", "клиентов", "клиентов")} в сети`,
    byLimit ? `${byLimit} ${plural(byLimit, "заблокирован", "заблокированы", "заблокированы")} по лимиту` : null,
    byExp ? `${byExp} с истёкшим сроком` : null,
    byMeta ? `${byMeta} ${plural(byMeta, "заблокирован", "заблокированы", "заблокированы")}: повреждена метка` : null, wrows.length ? `обфускатор: ${won} из ${wrows.length} в сети` : null,
    alerts.length ? "есть замечания" : "сервер без замечаний"].filter(Boolean).join(" · ");
  const sub = h("span", {}, subText()), kOnline = h("span", {}, String(online));

  ctx.put(
    headDay(eyebrow, !s.up ? "awg0 не поднят" : alerts.length ? "Нужно внимание" : "Всё работает", sub, [
      btn("🩺 Проверить", () => go("/diag")), btn("➕ Новый клиент", () => go("/add"), "btn-primary")]),
    nyCard(),
    alertCard(alerts),
    clErr ? clFail() : null,
    h("div", { class: "kpis" },
      kpi("в сети", kOnline, `/ ${rows.length}`, h("span", {}, tun ? `${tun} через ${via}` : "все напрямую"), () => go("/clients")),
      kpi("сейчас", speedV, speedU, speedD),
      kpi("сегодня", ...fmtBytes(today).split(" "), h("span", {}, `за месяц ${fmtBytes(month)}`)),
      kpi("аптайм сервера", h("span", {}, uD, h("small", { class: uDu === "д" ? "dd" : null }, uDu), uH != null ? " " + uH : "", uH != null ? h("small", {}, uHu) : null), null,
        h("span", {}, [comp.module ? "модуль " + comp.module : null, d.kernel ? "ядро " + String(d.kernel).split("-")[0] : null].filter(Boolean).join(" · ")))),
    h("div", { class: "g ov1" },
      h("section", { class: "box", "data-name": "routes" }, h("header", {}, h("h3", {}, "Маршруты трафика"), rhLink), routesBody),
      h("section", { class: "box live" }, h("header", {}, h("h3", {}, "Скорость сейчас"), h("div", { class: "r" }, livePill)),
        h("div", { class: "in" }, h("div", { class: "big" }, h("div", { class: "dn" }, lrx, lrxU), h("div", { class: "up" }, ltx, ltxU)), chart,
          h("div", { class: "eyebrow", style: "margin-top:16px" }, "больше всех сегодня"),
          topToday.length ? h("div", { class: "talk" }, topToday.map((c) => h("div", { class: "trow", onclick: () => go("/client/" + encodeURIComponent(c.name)) },
            h("span", { class: "n" }, c.name), h("div", { class: "tbar" }, h("i", { style: `width:${(c.today * 100 / tmax).toFixed(1)}%;background:${mdl.get(mdl.of[c.name]).c}` })),
            h("span", { class: "s mono" }, fmtBytes(c.today))))) : h("div", { class: "muted small" }, "сегодня трафика ещё не было")))),
    trafficBox(traffic),
    h("div", { class: "g ov2" },
      box("Лимиты", lims.length ? `${lims.length} ${plural(lims.length, "клиент", "клиента", "клиентов")}` : null,
        clErr ? h("div", { class: "muted small" }, "Клиенты не загрузились — лимиты неизвестны.")
          : lims.length ? h("div", { class: "rings" }, lims.map(([c, p]) => h("div", { class: "ring", onclick: () => go("/client/" + encodeURIComponent(c.name)) },
          ringSvg(p, 40, 5), h("div", { class: "t" }, h("b", {}, c.name),
            h("span", { style: `color:${p >= 100 ? "var(--red)" : p >= 85 ? "var(--amber)" : "var(--acc)"}` }, p + "%"),
            h("span", { class: "dim" }, ` из ${fmtBytes(c.limit)}`)))))
          : h("div", { class: "muted small" }, "Лимитов нет. Лимит ставится в карточке клиента: исчерпал — клиент блокируется (лимит «в месяц» — до нового месяца).")),
      box("Сроки", "ближайшие 30 дней",
        clErr ? h("div", { class: "muted small" }, "Клиенты не загрузились — сроки неизвестны.") : exps.length ? h("div", { class: "talk" }, exps.map((c) => {
          const left = c.expires - nowS, warn = left < 3 * 86400;
          return h("div", { class: "trow", onclick: () => go("/client/" + encodeURIComponent(c.name)) }, h("span", { class: "n" }, c.name),
            h("div", { class: "tbar" }, h("i", { style: `width:${Math.max(3, Math.min(100, left * 100 / D30)).toFixed(1)}%;background:${warn ? "var(--amber)" : "var(--acc)"}` })),
            h("span", { class: "s mono", style: warn ? "color:var(--amber)" : null }, expShort(c.expires)));
        })) : h("div", { class: "muted small" }, "В ближайшие 30 дней ни у кого срок не истекает."),
        h("div", { class: "muted small", style: "margin-top:14px" }, "Истёкший клиент не удаляется — блокируется; новый срок возвращает его.")),
      eventsBox(events)),
    box("Сервер", linkTo("подробнее →", "/server"), h("div", { class: "params" }, [
      ["протокол", "AWG " + (s.proto || "?")], ["профиль", s.profile_label || s.profile || "—"], ["порт", (s.port || "?") + "/udp"],
      ["MTU", String(s.mtu || "—")], ["мимикрия", s.mimicry && s.mimicry !== "none" ? s.mimicry : "без I1-I5"],
      ["DNS", (d.tunnels || {}).dns === "up" ? "dnscrypt" : "как у клиента"], ["подсеть", s.net || "—"], ["система", d.os || "—"]]
      .map(([k, v]) => h("div", {}, h("span", {}, k), h("b", { title: v }, v))))),
    foot);
  drawRoutes();
  // Ширина окна поменялась — схема перерисовывается под неё
  // Слушатель один на окно: прежний снимается при новом заходе на экран и когда экран закрыт
  if (S.onResize) window.removeEventListener("resize", S.onResize);
  const onResize = () => { if (!ctx.live()) { window.removeEventListener("resize", onResize); if (S.onResize === onResize) S.onResize = null; return; } clearTimeout(onResize.t); onResize.t = setTimeout(drawRoutes, 150); };
  S.onResize = onResize;
  window.addEventListener("resize", onResize);
  liveLoop(ctx, (L) => {
    // Отключился или подключился — схема, счётчик и подзаголовок меняются на лету
    let moved = false;
    for (const c of rows) {
      const v = liveOnline(c, L);
      if (v === c.online) continue;
      c.online = v; moved = true;
      if (!v && L.act[c.name]) c.ago = Math.round((Date.now() - L.act[c.name]) / 1000);
    }
    if (moved) { kOnline.textContent = String(rows.filter((c) => c.online).length); sub.textContent = subText(); drawRoutes(); }
    // Последний замер старше 10 с — связи нет: скорость не застывает на старом числе
    const stale = Date.now() - Math.max(L.at || 0, liveT0) > 10000;
    livePill.className = "pill " + (stale ? "bad" : "ok");
    livePill.textContent = stale ? "нет связи" : "live";
    if (stale) { [lrx, ltx, speedV].forEach((el) => { el.textContent = "—"; }); speedD.replaceChildren(h("span", {}, "нет связи")); return; }
    const rx = L.rx.length ? L.rx[L.rx.length - 1] : 0, tx = L.tx.length ? L.tx[L.tx.length - 1] : 0;
    if (!L.rx.length) return;
    const [a, au] = fmtRate(rx), [b, bu] = fmtRate(tx), [c, cu] = fmtRate(rx + tx);
    lrx.textContent = a; lrxU.textContent = "↓ " + au; ltx.textContent = b; ltxU.textContent = "↑ " + bu;
    speedV.textContent = c; speedU.textContent = cu;
    speedD.replaceChildren(h("span", { class: "dn" }, `↓ ${rateText(rx)}`), h("span", { class: "up" }, `↑ ${rateText(tx)}`));
    chart.replaceChildren(liveSvg(L));
  });
});

// ── Клиенты ───────────────────────────────────────────────
const FILTERS = [["all", "Все"], ["online", "Онлайн"], ["blocked", "Заблок."], ["mon", "Мониторинг"]];
const EXPIRES = [["", "♾ Бессрочно"], ["+1h", "1 час"], ["+1d", "1 день"], ["+7d", "7 дней"], ["+30d", "30 дней"]];

const blockedWord = (c) => (c.blocked_by === "traffic" ? "лимит исчерпан" : c.blocked_by === "meta" ? "метка повреждена" : "срок истёк");
function seen(c) {
  if (c.blocked) return blockedWord(c);
  if (c.online) return "онлайн";
  if (c.handshake) return `был ${fmtDur(c.ago)} назад`;
  return "не подключался";
}
function expShort(ts) {
  const left = ts - Date.now() / 1000;
  return left > 0 ? fmtDur(left) : "истёк";
}
function sortRows(rows, mode) {
  const byName = (a, b) => a.name.localeCompare(b.name, "ru", { sensitivity: "base" });
  if (mode === "name") return [...rows].sort(byName);
  return [...rows].sort((a, b) => (a.blocked - b.blocked) || (b.online - a.online) || ((b.handshake || 0) - (a.handshake || 0)) || byName(a, b));
}
async function loadClients() {
  S.clients = await post("/api/clients");
  if (!S.sort) S.sort = S.clients.sort || "activity";
  return S.clients;
}
const byName = (name) => (S.clients && S.clients.rows || []).find((c) => c.name === name);
// Веб-панель без Telegram-бота: уведомлений и автобэкапов в чат не будет
const noBot = () => !!WEB && !(S.me && S.me.tg_bot);

// Состояние клиента: рамка и точка карточки, пометка справа, чипы
const clientState = (c) => (c.blocked ? "bad" : c.online ? "on" : "");
function statusPill(c) {
  if (c.blocked) return pill(blockedWord(c), "bad");
  if (c.online) return pill("онлайн · " + fmtDur(c.ago), "ok");
  if (c.handshake) return pill(fmtDur(c.ago) + " назад");
  return pill("не подключался");
}
function routeTag(c, r) {
  const t = { warp: "WARP", xray: "Xray", tun2socks: "tun2socks" }[r.kind];
  if (t && r.kind === "xray" && c.xray !== false && c.xray_out) return tag((isSubTag(c.xray_out) ? "📡 " : "Xray: ") + xrayName(r, c.xray_out), "ok", "network");
  if (t) return c[r.kind] !== false ? tag(t, "ok", "network") : tag("мимо " + t, "", "network");
  if (r.kind !== "exits") return null;
  const v = c.exit_choice || "shared";
  return v === "off" ? tag("мимо нод", "", "door-open") : tag(v === "shared" ? "общий выход" : "нода " + v, "ok", "door-open");
}
function clientTags(c) {
  const left = c.expires ? c.expires - Date.now() / 1000 : 0;
  return [
    c.amnezia ? tag("из Amnezia", "", "package") : c.mimicry && c.mimicry !== "none" ? tag(c.mimicry, "accent", "drama") : tag("без I1-I5"),
    expLive(c) ? tag(expShort(c.expires), left < 3 * 86400 ? "warn" : "", "hourglass") : null,
    badMetaText(c) ? tag(badMetaText(c), "bad", "triangle-alert") : null,
    c.limit ? tag(`лимит ${Math.min(999, Math.round(c.used * 100 / c.limit))}%`, c.used >= c.limit * 0.9 ? "warn" : "", "gauge") : null,
    speedNow(c) ? tag(`${speedNow(c)} Мбит/с`, speedNow(c) !== c.speed ? "warn" : "", speedNow(c) !== c.speed ? "timer" : "zap") : null,
    routeTag(c, (S.clients && S.clients.route) || {}),
    c.mon ? tag("мониторинг", "", "bell") : null,
  ];
}
async function removeClients(btn, names, after) {
  const list = names.slice(0, 5).join(", ") + (names.length > 5 ? ` и ещё ${names.length - 5}` : "");
  if (!await confirmTg(names.length === 1 ? `Удалить клиента ${names[0]}? Его конфиг перестанет работать.`
    : `Удалить клиентов: ${names.length}?\n${list}\n\nИх конфиги перестанут работать.`)) return;
  await busy(btn, async (here) => {
    const r = await post("/api/client/del", { names });
    // Сервер отвечает именами, которые удалил на самом деле
    const gone = Array.isArray(r && r.data) ? r.data.filter((n) => names.includes(n)) : names;
    haptic();
    if (gone.length === names.length) toast(names.length === 1 ? `Удалён: ${names[0]}` : `Удалено: ${names.length}`);
    else if (!gone.length) toast("Не удалось удалить: " + list, 4000);
    else toast(`Удалено ${gone.length} из ${names.length}; остались: ${names.filter((n) => !gone.includes(n)).join(", ")}`, 5000);
    after(here);
  });
}

// Аватар клиента: буквы имени, цвет — от имени; точка — в сети / заблокирован
const avaColor = (name) => { let x = 7; for (const ch of name) x = (x * 31 + ch.charCodeAt(0)) >>> 0; return `hsl(${x % 360}, 62%, 66%)`; };
const ava = (c) => h("div", { class: "ava " + clientState(c), style: `background:${avaColor(c.name)}` },
  c.name.replace(/[^A-Za-z0-9]/g, "").slice(0, 2) || "?");

// ── Стиль «Карточки»: общие детали экранов ────────────────
// Вид карточек: список (коротко), подробно, сетка (подробности в две колонки)
const KVIEWS = [["list", "list", "Список"], ["full", "layout-list", "Подробно"], ["grid", "layout-grid", "Сетка"]];
const kviewOf = (key, list = KVIEWS) => { const v = pref(key, "full"); return list.some(([k]) => k === v) ? v : "full"; };
const kchip = (text, cls = "", ic = null) => h("span", { class: "kchip " + cls }, ic ? icon(ic) : null, text);
// Вкладки с подчёркиванием и счётчиком в кружке
const ktabs = (items, cur, pick) => h("div", { class: "ktabs", role: "tablist" }, items.map(([k, label, n]) =>
  h("button", { class: k === cur ? "on" : null, role: "tab", "aria-selected": String(k === cur), "data-tab": k, onclick: () => pick(k) },
    label, n != null ? h("span", { class: "kn" }, n) : null)));
// Сводка одним блоком: 2×2 на телефоне, в ряд на широком экране. [значение, ПОДПИСЬ, пояснение, onclick]
const kstats = (cells) => h("div", { class: "kstats" }, cells.filter(Boolean).map(([big, label, sub, onclick]) =>
  h("div", { class: onclick ? "tap" : null, onclick }, h("b", { class: String(big).length > 10 ? "long" : null }, big),
    h("div", { class: "lb" }, label), sub ? h("div", { class: "sb" }, sub) : null)));
// Адрес сервера, прокси: скрыт точками, «глаз» показывает
function masked(text) {
  if (!text) return "—";
  const val = h("span", { class: "mask" }, "••••••••");
  const eye = h("button", { class: "eyeb", "aria-label": "Показать", title: "Показать", onclick: (ev) => {
    ev.stopPropagation();
    const open = val.classList.contains("mask");
    val.textContent = open ? text : "••••••••";
    val.classList.toggle("mask", !open);
    eye.replaceChildren(icon(open ? "eye-off" : "eye"));
    eye.setAttribute("aria-label", open ? "Скрыть" : "Показать");
  } }, icon("eye"));
  return [val, eye];
}
// Переключатель и шестерня в карточке: нажатие не открывает саму карточку
const kswitch = (on, label, fn, dis) => h("button", { class: "kswitch", role: "switch", "aria-checked": String(!!on), "aria-label": label,
  title: dis || label, disabled: dis ? true : null, onclick: (ev) => { ev.stopPropagation(); fn(ev.currentTarget); } },
h("i", { class: "switch" + (on ? " on" : "") }));
const kgear = (label, fn) => h("button", { class: "tbtn", title: label, "aria-label": label,
  onclick: (ev) => { ev.stopPropagation(); fn(); } }, icon("settings"));
// Замок: туннель работает — «Удалить» не нажимается, пока его не выключат
const klock = (why) => h("span", { class: "klock", title: why, "aria-label": why, role: "img" }, icon("lock"));
// Кнопка внизу карточки; dis — причина, почему сейчас нельзя (кнопка бледная)
const kact = (ic, label, fn, cls, dis) => h("button", { class: cls || null, disabled: dis ? true : null, title: dis || null,
  onclick: (ev) => { ev.stopPropagation(); fn(ev.currentTarget); } }, icon(ic), label);
// Карточка: рамка и точка по состоянию (on — работает, warn — внимание, bad — сбой,
// none — не настроено), имя, справа замок / переключатель / шестерня, строка
// «интерфейс + чипы», подробности (в «Сетке» — в две колонки), кнопки снизу
function kcard({ state = "", cls = "", name, iface, chips, right, kv, view = "full", extra, acts, onopen, attrs = {} }) {
  const rows = view === "list" ? [] : (kv || []).filter(Boolean);
  const ch = (chips || []).filter(Boolean);
  return h("div", Object.assign({ class: ["kcard", state, cls].filter(Boolean).join(" ") }, attrs),
    h("div", { class: "kc-h", onclick: onopen }, h("i", { class: "kdot " + state }), h("div", { class: "kc-n" }, name),
      right ? h("div", { class: "kc-r" }, right) : null),
    iface || ch.length ? h("div", { class: "kc-s", onclick: onopen }, iface ? h("span", { class: "kc-if" }, iface) : null, ch) : null,
    rows.length ? h("div", { class: "kc-kv" + (view === "grid" ? " g2" : "") },
      rows.map(([k, v]) => h("div", {}, h("span", {}, k), h("b", {}, v)))) : null,
    view === "list" ? null : extra || null,
    acts && acts.length ? h("div", { class: "kc-a" }, acts) : null);
}
// Пустые клетки после плотной укладки (grid-auto-flow: dense) на cols колонок;
// items — [ширина, высота] в клетках, по порядку
function gridHoles(items, cols) {
  const g = [];
  const free = (r, c, w, ht) => {
    for (let y = r; y < r + ht; y++) for (let x = c; x < c + w; x++) if (g[y] && g[y][x]) return false;
    return true;
  };
  let rows = 0, used = 0;
  items.forEach(([w0, ht]) => {
    const w = Math.min(w0, cols);
    for (let r = 0; ; r++) {
      for (let c = 0; c + w <= cols; c++) {
        if (!free(r, c, w, ht)) continue;
        for (let y = r; y < r + ht; y++) { g[y] = g[y] || []; for (let x = c; x < c + w; x++) g[y][x] = 1; }
        rows = Math.max(rows, r + ht); used += w * ht;
        return;
      }
    }
  });
  return rows * cols - used;
}
// Трафик карточки: принято, отдано, всего — счётчики интерфейса, с его запуска
// (после перезапуска туннеля — снова с нуля)
const kTraffic = (rx, tx) => h("div", { class: "kc-tr", title: "С запуска интерфейса" },
  [["принято", "↓ " + fmtBytes(rx)], ["отдано", "↑ " + fmtBytes(tx)], ["всего", fmtBytes(rx + tx)]]
    .map(([k, v]) => h("div", {}, h("span", {}, k), h("b", {}, v))), h("i", { class: "kc-trn" }, "с запуска интерфейса"));
// ↓ и ↑ коротко — в узкой ячейке сводки
const rxtx = (rx, tx) => `↓${fmtBytes(rx)} ↑${fmtBytes(tx)}`;
const agoText = (ts) => (ts ? fmtDur(Date.now() / 1000 - ts) + " назад" : "не было");
// Заголовок экрана, строка «N чего-то» со значками справа, панель 2×2
const khead = (text, ...right) => h("div", { class: "khead" }, h("h1", {}, text), right);
const kline = (text, ...right) => h("div", { class: "kline" }, h("span", { class: "grow" }, text), right);
const ktbtn = (ic, label, fn, on) => h("button", { class: "tbtn" + (on ? " on" : ""), title: label, "aria-label": label,
  "aria-pressed": on == null ? null : String(!!on), onclick: (ev) => fn(ev.currentTarget) }, icon(ic));

// Площадь под линией: мини-график трафика по дням в карточке клиента
function areaSvg(vals, W, H) {
  const n = vals.length, max = Math.max(1, ...vals);
  const X = (i) => (n > 1 ? i * W / (n - 1) : W / 2), Y = (v) => H - 1.5 - (H - 5) * v / max;
  const pts = vals.map((v, i) => `${X(i).toFixed(1)},${Y(v).toFixed(1)}`);
  const el = svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", "aria-hidden": "true" });
  if (n) el.append(svg("path", { class: "ar", d: `M${pts.join("L")}L${X(n - 1)},${H}L${X(0)},${H}Z` }), svg("path", { class: "ln", d: "M" + pts.join("L") }));
  return el;
}
// Окно графика клиента: период кнопками, итоги (трафик, пик, в среднем), график по дням
function clientChart(name) {
  let days = 14, close = null, gen = 0;
  const pills = h("div"), period = kchip("", "", "calendar-clock");
  const body = h("div", { class: "kch-b" });
  const box = h("div", { class: "sheet kchs", "aria-label": "Трафик " + name, "data-name": "client-chart" },
    h("div", { class: "kch-h" }, h("h3", {}, "Трафик"), h("button", { class: "tbtn", "aria-label": "Закрыть", title: "Закрыть", onclick: () => close() }, icon("x"))),
    h("div", { class: "kc-s" }, kchip(name, "acc", "user"), period), pills, body);
  async function load() {
    const my = ++gen;
    pills.replaceChildren(trafPills(days, (n) => { days = n; load(); }));
    period.lastChild.textContent = "последние " + TRAF_DAYS.find(([n]) => n === days)[1];
    body.replaceChildren(h("div", { class: "spin" }, "Загрузка…"));
    try {
      const t = await call("traffic", "daily", name, days);
      if (my !== gen) return;
      const sum = (a) => (a || []).reduce((x, y) => x + y, 0), rx = sum(t.rx), tx = sum(t.tx);
      const tot = (t.days || []).map((_, i) => (t.rx[i] || 0) + (t.tx[i] || 0)), peak = Math.max(0, ...tot);
      // Среднее — по дням с начала данных: клиенту неделя, а период полгода — занизило бы в 26 раз
      const cnt = (t.days || []).filter((d) => !t.since || d >= t.since).length;
      body.replaceChildren(h("div", { class: "ksum" }, [["трафик", `↓ ${fmtBytes(rx)} · ↑ ${fmtBytes(tx)}`], ["пик за день", fmtBytes(peak)],
        ["в среднем", fmtBytes(cnt ? Math.round((rx + tx) / cnt) : 0) + "/день"]]
        .map(([k, v]) => h("div", {}, h("span", {}, k), h("b", {}, v)))), lineChart(t, { H: 120 }));
    } catch (e) { if (my === gen) body.replaceChildren(h("div", { class: "bad" }, "❌ " + e.message)); }
  }
  close = sheetOpen(box);
  load();
}

const CLIENTS_RE = route(/^\/clients$/, async (ctx) => {
  await loadClients();
  const D = () => S.clients;                 // карточка справа обновляет S.clients — список рисуется заново
  // На ПК — таблица или карточки сеткой; на телефоне и в Mini App — карточки или строки
  const wide = desk(), kskin = cardsSkin();
  // «Карточки»: на телефоне — список, подробно, сетка; на ПК вместо списка — таблица
  const KV = wide ? [["table", "grid-3x3", "Таблица"]].concat(KVIEWS.slice(1)) : KVIEWS;
  const vkey = kskin ? (wide ? "kview-desk" : "kview") : wide ? "view-desk" : "view";
  S.view = pref(vkey, kskin ? (wide ? "table" : "full") : wide ? "table" : "cards");
  if (kskin && !KV.some(([k]) => k === S.view)) S.view = wide ? "table" : "full";
  if (!kskin && wide && S.view === "list") S.view = "table";
  if (!kskin && !wide && S.view === "table") S.view = "cards";
  // Трафик по дням всех клиентов — для мини-графиков; приходит позже списка
  let daily = null;
  if (kskin) {
    call("traffic", "daily", "all", 14).then((t) => {
      daily = {};
      ((t && t.clients) || []).forEach((c) => { daily[c.name] = c.d || []; });
      daily[""] = ((t && t.days) || []).map(() => 0);
      const sum = (a) => (a || []).reduce((x, y) => x + y, 0);
      daily.$ = { rx: sum(t && t.rx), tx: sum(t && t.tx) };
      if (ctx.live() && S.listRedraw) S.listRedraw();
    }).catch(() => {});
  }
  const tabs = h("div"), toolbar = h("div", { class: kskin ? "ktools" : "ctools" }), list = h("div"), bar = h("div", { class: "bar", style: "display:none" });
  const kseg = h("div"), stats = h("div");
  const headBox = h("div");
  const search = h("input", { type: "search", placeholder: kskin ? "Поиск" : "Поиск по имени, IP, заметке", value: S.q, "aria-label": "Поиск",
    oninput: () => { S.q = search.value.trim().toLowerCase(); draw(); } });
  // Поле поиска остаётся в панели инструментов навсегда: пересоздай его draw() — фокус пропал бы после каждой буквы
  toolbar.append(h("div", { class: "search" }, icon("search"), search));
  const count = (k) => D().rows.filter((c) => k === "all" || (k === "online" && c.online) || (k === "blocked" && c.blocked)
    || (k === "mon" && c.mon)).length;

  function visible() {
    return sortRows(D().rows, S.sort).filter((c) =>
      (S.filter === "all" || (S.filter === "online" && c.online) || (S.filter === "blocked" && c.blocked) || (S.filter === "mon" && c.mon))
      && (!S.q || `${c.name} ${c.ip} ${c.note || ""}`.toLowerCase().includes(S.q)));
  }
  const toggle = (c) => { S.select.has(c.name) ? S.select.delete(c.name) : S.select.add(c.name); draw(); };
  const open = (c) => (S.select ? toggle(c) : go("/client/" + encodeURIComponent(c.name)));
  const mark = (c) => h("div", { class: "check" + (S.select.has(c.name) ? " on" : "") }, S.select.has(c.name) ? icon("check") : null);
  function card(c) {
    const enc = encodeURIComponent(c.name);
    return ecard({ state: clientState(c), cls: S.select && S.select.has(c.name) ? "sel" : "", name: c.name,
      attrs: { "data-name": c.name }, onopen: () => open(c), right: S.select ? mark(c) : statusPill(c),
      meta: clientTags(c), lines: [`${c.ip} · ↓ ${fmtBytes(c.rx)} · ↑ ${fmtBytes(c.tx)}` + (c.today ? ` · сегодня ${fmtBytes(c.today)}` : "")],
      note: c.note,
      acts: S.select ? null : [act("qr-code", "QR", () => go(`/client/${enc}/qr`)),
        act("square-pen", "Изменить", () => go(`/client/${enc}`)),
        act("trash-2", "Удалить", (b) => removeClients(b, [c.name], render), "bad")] });
  }
  // Строка таблицы (ПК): клиент, состояние, трафик, лимит, срок, маршрут, действия
  const sortHead = (label, mode) => h("th", { class: "sort" + (S.sort === mode ? " on" : ""), title: "Сортировать",
    onclick: () => { S.sort = mode; post("/api/settings", { sort: mode }).catch(() => {}); draw(); } }, label);
  function trow(c, mdl) {
    const enc = encodeURIComponent(c.name), sel = S.select && S.select.has(c.name);
    const pct = c.limit ? Math.min(999, Math.round((c.used || 0) * 100 / c.limit)) : 0;
    const op = (ic, label, fn, cls) => h("button", { class: cls || null, title: label, "aria-label": label,
      onclick: (ev) => { ev.stopPropagation(); fn(ev.currentTarget); } }, icon(ic));
    const left = c.expires ? c.expires - Date.now() / 1000 : 0;
    const expActive = expLive(c);
    return h("tr", { class: sel ? "sel" : null, "data-name": c.name, onclick: () => open(c) },
      S.select ? h("td", {}, mark(c)) : null,
      h("td", {}, h("div", { class: "who" }, ava(c), h("div", { style: "min-width:0" }, h("b", {}, c.name, c.mon ? " 🔔" : ""),
        h("span", { class: "note" }, [c.ip, c.note].filter(Boolean).join(" · ")),
        badMetaText(c) ? h("span", { class: "note", style: "color:var(--red)" }, "⚠ " + badMetaText(c)) : null))),
      h("td", {}, statusPill(c)),
      h("td", { class: "num" }, c.today != null ? `${fmtBytes(c.today)} сегодня` : "—", h("br"),
        h("span", { class: "muted" }, `↓ ${fmtBytes(c.rx)} · ↑ ${fmtBytes(c.tx)}`)),
      h("td", {}, c.limit ? h("div", { class: "lim", title: limitText(c) }, ringSvg(pct, 26, 4), pct + "%") : h("span", { class: "muted" }, "—")),
      h("td", { class: "num", style: expActive && left < 3 * 86400 ? "color:var(--amber)" : null },
        expActive ? expShort(c.expires) : badMeta(c, "expires") ? "метка повреждена" : c.expires ? "истёк" : "∞"),
      h("td", {}, routeChip(c, mdl), c.mimicry && c.mimicry !== "none" ? h("div", { class: "muted small mono" }, c.mimicry) : null),
      h("td", {}, S.select ? null : h("div", { class: "ops" },
        op("qr-code", "Конфиг и QR", () => go(`/client/${enc}/qr`)),
        op("square-pen", "Изменить", () => go(`/client/${enc}`)),
        op("trash-2", "Удалить", (b) => removeClients(b, [c.name], render), "bad"))));
  }
  const table = (rows) => {
    const mdl = exitsModel(D().rows, D().route);
    return h("table", { class: "ctable" },
      h("thead", {}, h("tr", {}, S.select ? h("th", {}) : null, sortHead("Клиент", "name"), sortHead("Состояние", "activity"),
        h("th", {}, "Трафик"), h("th", {}, "Лимит"), h("th", {}, "Срок"), h("th", {}, "Маршрут"), h("th", {}))),
      h("tbody", {}, rows.map((c) => trow(c, mdl))));
  };
  function row(c) {
    return h("div", { class: "item", "data-name": c.name, onclick: () => open(c) },
      S.select ? mark(c) : ava(c),
      h("div", { class: "main" }, h("div", { class: "title" }, c.name + (c.mon ? " 🔔" : "")),
        h("div", { class: "sub" }, [c.ip, seen(c), expLive(c) ? "⏳ " + expShort(c.expires) : null, c.note].filter(Boolean).join(" · "))),
      h("div", { class: "side" }, "↓" + fmtBytes(c.rx), h("br"), "↑" + fmtBytes(c.tx)));
  }
  function exportBtn() {
    return h("button", { disabled: !D().rows.length || null, onclick: (ev) => busy(ev.currentTarget, async () => {
      await deliver({ what: "export" }, "Архив всех конфигов — в чате с ботом");
    }) }, icon("download"), "Экспорт");
  }
  function createBtn(label = "Новый клиент") {
    return h("button", { class: "btn-primary", onclick: async () => {
      const v = await sheet("Новые клиенты", [{ label: "➕ Один клиент", value: "/add" }, { label: "👥 Несколько сразу", value: "/bulk" }]);
      if (v) go(v);
    } }, icon("plus"), label);
  }
  const sortFlip = () => {
    S.sort = S.sort === "name" ? "activity" : "name";
    post("/api/settings", { sort: S.sort }).catch(() => {});
    toast(S.sort === "name" ? "По имени" : "По активности");
    draw();
  };
  // «Карточки»: справа — состояние, под именем — IP и чипы, подробности, график по дням
  function kstatus(c) {
    if (c.blocked) return kchip(blockedWord(c), "bad");
    if (c.online) return kchip("онлайн", "ok");
    return kchip(c.handshake ? fmtDur(c.ago) + " назад" : "не подключался");
  }
  function kroute(c) {
    const r = (S.clients && S.clients.route) || {};
    if (r.kind === "xray" && c.xray !== false && c.xray_out) return kchip((isSubTag(c.xray_out) ? "📡 " : "Xray: ") + xrayName(r, c.xray_out), "ok", "network");
    if (r.kind === "warp" || r.kind === "xray" || r.kind === "tun2socks") return c[r.kind] !== false
      ? kchip({ warp: "WARP", xray: "Xray", tun2socks: "tun2socks" }[r.kind], "ok", "network")
      : kchip("напрямую", "", "network");
    if (r.kind !== "exits") return null;
    const v = c.exit_choice || "shared";
    return v === "off" ? kchip("мимо нод", "", "door-open") : kchip(v === "shared" ? "общий выход" : "нода " + v, "ok", "door-open");
  }
  function kclient(c) {
    const enc = encodeURIComponent(c.name), v = S.view, sel = S.select && S.select.has(c.name);
    const left = c.expires ? c.expires - Date.now() / 1000 : 0, pct = c.limit ? Math.min(999, Math.round((c.used || 0) * 100 / c.limit)) : 0;
    const days = daily ? daily[c.name] || daily[""] : null, chart = () => clientChart(c.name);
    const graph = !days ? h("div", { class: "kc-ch wait" }, h("div", { class: "kc-cap" }, h("span", {}, "14 дней"), h("b", {}, "…")))
      : v === "full" ? h("div", { class: "kc-ch", role: "button", title: "График", "aria-label": "График трафика " + c.name,
        onclick: (ev) => { ev.stopPropagation(); chart(); } },
      h("div", { class: "kc-cap" }, h("span", {}, "14 дней"), h("b", {}, fmtBytes(days.reduce((a, b) => a + b, 0)))), areaSvg(days, 300, 56))
        : h("div", { class: "kc-mini", role: "button", title: "График", "aria-label": "График трафика " + c.name,
          onclick: (ev) => { ev.stopPropagation(); chart(); } }, areaSvg(days, 120, 30), h("b", {}, "сегодня " + fmtBytes(c.today || 0)));
    return kcard({ view: v, state: clientState(c), cls: sel ? "sel" : "", name: c.name, iface: c.ip,
      attrs: { "data-name": c.name }, onopen: () => open(c), right: S.select ? mark(c) : kstatus(c),
      chips: [c.mimicry && c.mimicry !== "none" ? kchip(c.mimicry, "acc", "drama") : kchip("без I1-I5"),
        expLive(c) ? kchip(expShort(c.expires), left < 3 * 86400 ? "warn" : "", "hourglass") : null,
        c.limit ? kchip(`лимит ${pct}%`, c.used >= c.limit * 0.9 ? "warn" : "", "gauge") : null,
        badMetaText(c) ? kchip(badMetaText(c), "bad", "triangle-alert") : null,
        kroute(c), c.mon ? kchip("мониторинг", "", "bell") : null],
      kv: [["Рукопожатие", c.handshake ? fmtDur(c.ago) + " назад" : "не было"], ["Сегодня", fmtBytes(c.today || 0)],
        ["Срок", expLive(c) && left > 0 ? "ещё " + expShort(c.expires) : badMeta(c, "expires") ? "метка повреждена" : c.expires ? "истёк" : "бессрочно"],
        c.limit ? ["Лимит", `${pct}% · ${fmtBytes(c.used)} из ${fmtBytes(c.limit)}`] : null,
        v === "grid" ? ["Принято", "↓ " + fmtBytes(c.rx)] : null, v === "grid" ? ["Отдано", "↑ " + fmtBytes(c.tx)] : null,
        c.note ? ["Заметка", c.note] : null],
      extra: graph,
      acts: S.select ? null : [act("qr-code", "QR", () => go(`/client/${enc}/qr`)),
        act("square-pen", "Изменить", () => go(`/client/${enc}`)),
        act("trash-2", "Удалить", (b) => removeClients(b, [c.name], render), "bad")] });
  }
  function drawK() {
    const d = D(), rows = visible(), n = d.rows.length, on = count("online");
    const rx = d.rows.reduce((a, c) => a + (c.rx || 0), 0), tx = d.rows.reduce((a, c) => a + (c.tx || 0), 0);
    const today = d.rows.reduce((a, c) => a + (c.today || 0), 0);
    const lead = d.rows.filter((c) => c.today).sort((a, b) => b.today - a.today)[0];
    headBox.replaceChildren(khead("Клиенты"));
    tabs.replaceChildren(ktabs(FILTERS.map(([k, label]) => [k, label, count(k)]), S.filter, (k) => { S.filter = k; draw(); }),
      kline(`${n} ${plural(n, "конфиг", "конфига", "конфигов")} · ${on} в сети` + (count("blocked") ? ` · ${count("blocked")} заблок.` : ""),
        ktbtn(S.sort === "name" ? "arrow-down-a-z" : "activity", "Сортировка: " + (S.sort === "name" ? "по имени" : "по активности"), sortFlip),
        ktbtn("list-checks", "Выбрать несколько", () => { S.select = S.select ? null : new Set(); draw(); }, !!S.select)));
    if (toolbar.children.length === 1) toolbar.append(kseg, exportBtn(), createBtn("Создать"));
    kseg.replaceChildren(segBar(KV, S.view, (v) => { S.view = v; setPref(vkey, v); draw(); }));
    stats.replaceChildren(kstats([[`${on}/${n}`, "В сети", "клиентов сейчас"],
      [fmtBytes(today), "Сегодня", lead ? `больше всех — ${lead.name}` : "трафика нет"],
      daily && daily.$ ? [fmtBytes(daily.$.rx + daily.$.tx), "За 14 дней", rxtx(daily.$.rx, daily.$.tx)]
        : [fmtBytes(rx + tx), "С запуска awg0", rxtx(rx, tx)],
      [lead ? lead.name : "—", "Лидер", lead ? fmtBytes(lead.today) + " сегодня" : "за сегодня"]]));
    const noSrv = S.status && S.status.server && S.status.server.exists === false;
    const empty = h("div", { class: "kempty" }, d.rows.length ? "Никого не нашлось"
      : noSrv ? ["Сервер ещё не создан — ", linkTo("создать сервер", "/server/create")] : "Клиентов пока нет — создай первого");
    list.className = S.view === "table" ? "tscroll" : "klist";
    list.replaceChildren(...(!rows.length ? [empty] : S.view === "table" ? [table(rows)] : rows.map(kclient)));
    drawSel(rows);
  }
  function draw() {
    if (kskin) return drawK();
    const d = D(), rows = visible();
    const today = d.rows.reduce((a, c) => a + (c.today || 0), 0), n = d.rows.length;
    const net = S.status && S.status.server && S.status.server.net;
    headBox.replaceChildren(head(net ? `awg0 · ${net}` : "awg0", "Клиенты",
      `${n} ${plural(n, "конфиг", "конфига", "конфигов")} · ${count("online")} в сети` + (count("blocked") ? ` · ${count("blocked")} заблокировано` : "")
      + ` · сегодня ${fmtBytes(today)}`, [exportBtn(), createBtn()]));
    tabs.replaceChildren(tabsBar(FILTERS.map(([k, label]) => [k, label, count(k)]), S.filter, (k) => { S.filter = k; draw(); }));
    const views = wide ? [["table", "list", "Таблица"], ["cards", "layout-grid", "Карточки"]]
      : [["cards", "layout-list", "Карточки"], ["list", "list", "Список"]];
    while (toolbar.children.length > 1) toolbar.lastChild.remove();       // всё, кроме поиска
    toolbar.append(
      segBar(views, S.view, (v) => { S.view = v; setPref(vkey, v); draw(); }),
      h("button", { title: "Сортировка: " + (S.sort === "name" ? "по имени" : "по активности"), "aria-label": "Сортировка", onclick: () => {
        S.sort = S.sort === "name" ? "activity" : "name";
        post("/api/settings", { sort: S.sort }).catch(() => {});
        toast(S.sort === "name" ? "По имени" : "По активности");
        draw();
      } }, icon(S.sort === "name" ? "arrow-down-a-z" : "activity")),
      h("button", { class: S.select ? "btn-primary" : null, onclick: () => { S.select = S.select ? null : new Set(); draw(); } },
        icon("list-checks"), "Выбрать"));
    const noSrv = S.status && S.status.server && S.status.server.exists === false;
    const empty = h("div", { class: "card empty" }, d.rows.length ? "Никого не нашлось"
      : noSrv ? ["Сервер ещё не создан — ", linkTo("создать сервер", "/server/create")] : "Клиентов пока нет — создай первого");
    list.className = S.view === "cards" ? "clist" : S.view === "table" ? "tscroll" : "";
    list.replaceChildren(...(!rows.length ? [empty] : S.view === "table" ? [table(rows)] : S.view === "list"
      ? [h("div", { class: "card list" }, rows.map(row))] : rows.map(card)));
    drawSel(rows);
  }
  function drawSel(rows) {
    // Строка, чья карточка открыта справа, — подсвечена
    const cur = (curPath().match(/^\/client\/([^/]+)/) || [])[1];
    if (cur) list.querySelectorAll("[data-name]").forEach((el) => el.classList.toggle("cur", el.dataset.name === decodeURIComponent(cur)));
    const picked = S.select ? rows.filter((c) => S.select.has(c.name)).map((c) => c.name) : [];
    if (S.select) {
      bar.style.display = "";
      bar.replaceChildren(
        h("button", { onclick: () => { const all = rows.every((c) => S.select.has(c.name));
          rows.forEach((c) => (all ? S.select.delete(c.name) : S.select.add(c.name))); draw(); } }, "Все"),
        h("button", { class: "btn-danger", disabled: !picked.length || null,
          onclick: (ev) => removeClients(ev.currentTarget, picked, (here) => {
            S.select = null;
            if (here()) return render();
            // Поверх списка открыли карточку (ПК) — список за ней обновить, саму её не трогая
            if (S.listRedraw) loadClients().then(() => S.listRedraw && S.listRedraw()).catch(() => {});
          }) },
        icon("trash-2"), `Удалить ${picked.length || ""}`),
        h("button", { onclick: () => { S.select = null; draw(); } }, "Отмена"));
    } else {
      bar.style.display = "none";
    }
  }
  ctx.put(headBox, tabs, toolbar, kskin ? stats : null, list, bar);
  draw();
  // Список на месте — карточка клиента на ПК откроется поверх него, без новой загрузки
  if (ctx.live()) S.listShown = true;
  // Обнуляется, когда на место списка приходит другой экран (show в роутере)
  S.listRedraw = () => { if (S.clients) draw(); };
});

// Карточка клиента
route(/^\/client\/([^/]+)$/, async (ctx, name) => {
  await loadClients();
  const c = byName(name);
  if (!c) return ctx.put(h("div", { class: "empty" }, `Клиента ${name} нет`), h("button", { class: "btn-block", onclick: () => replace("/clients") }, "К списку"));
  const r = S.clients.route || {};
  const enc = encodeURIComponent(name);
  const chartBox = clientTraffic(name);
  // Точка входа (каскад) — выбор в карточке, если входы есть или клиент на входе
  const entryBox = h("div");
  call("entry", "list").then((ents) => {
    if (!ents || !(ents.some((e) => e.name) || c.entry)) return;
    const cur = c.entry || "";
    const at = ents.find((e) => e.name === cur);
    entryBox.replaceChildren(h("div", { class: "card rcard" }, h("div", { class: "eyebrow" }, "вход"),
      h("div", { class: "chips rchips" }, ents.map((e) => h("button", {
        class: e.name === cur ? "on" : !entryUsable(e) ? "locked" : null, "data-v": e.name,
        title: entryUsable(e) ? e.addr : ENTRY_LOCKED,
        onclick: (ev) => (e.name === cur ? null : !entryUsable(e) ? fail(new Error(ENTRY_LOCKED)) : busy(ev.currentTarget, async (here) => {
          await call("client", "entry", name, e.name || "direct");
          haptic(); toast(`Вход ${name}: ${e.name || "напрямую"} — отправь клиенту новый конфиг или QR`, 4500);
          if (here()) { S.clients = null; render(); }
        })) }, e.name || "Напрямую"))),
      h("div", { class: "muted small" }, "Endpoint в конфиге: ", h("span", { class: "mono" }, at ? at.addr : "—"), " · ",
        linkTo("Точки входа →", "/server/entries"))));
  }).catch(() => {});

  async function setExpire(btn) {
    const v = await sheet("Срок действия", [
      { label: c.expires ? "♾ Снять срок" + (c.blocked ? " и разблокировать" : "") : "♾ Бессрочно", value: "none" },
      ...EXPIRES.slice(1).map(([val, label]) => ({ label: "⏳ " + label, value: val })),
      { label: "📅 До даты…", value: "date" }]);
    if (!v) return;
    if (v === "date") return go(`/client/${enc}/date`);
    await busy(btn, async (here) => {
      await (v === "none" ? call("client", "unexpire", name) : call("client", "expire", name, v));
      haptic(); toast("Срок обновлён"); if (here()) render();
    });
  }
  async function setLimit(btn) {
    const v = await sheet("Лимит трафика · " + name, [
      ...["10", "50", "100", "300"].map((g) => ({ label: `📶 ${g} ГБ в месяц`, value: g + "G" })),
      { label: "✏️ Свой размер, «всего», при исчерпании…", value: "custom" },
      ...(c.limit ? [{ label: "🔄 Обнулить счётчик", value: "reset" }, { label: "♾ Снять лимит", value: "off" }] : [])]);
    if (!v) return;
    if (v === "custom") return go(`/client/${enc}/limit`);
    await busy(btn, async (here) => {
      await (v === "reset" ? call("client", "limit-reset", name) : call("client", "limit", name, v, "month"));
      haptic(); toast(v === "off" ? "Лимит снят" : v === "reset" ? "Счётчик обнулён" : "Лимит установлен"); if (here()) render();
    });
  }
  async function setSpeed(btn) {
    const v = await sheet("Скорость · " + name, [
      ...SPEEDS.map((n) => ({ label: `${c.speed === n ? "✅" : "🚀"} ${n} Мбит/с`, value: String(n) })),
      { label: "✏️ Своя…", value: "custom" },
      ...(c.speed ? [{ label: "♾ Без ограничения", value: "off" }] : [])]);
    if (!v) return;
    if (v === "custom") return go(`/client/${enc}/speed`);
    await busy(btn, async (here) => {
      await call("client", "speed", name, v);
      haptic(); toast(v === "off" ? "Скорость без ограничения" : `Скорость ${v} Мбит/с`); if (here()) render();
    });
  }
  const area = (a, ...el) => h("div", { class: "a-" + a }, el);
  ctx.put(
    ctx.drawer ? null : title(name, statusPill(c)),
    h("div", { class: "row", style: "flex-wrap:wrap;gap:6px;margin:-4px 2px 12px" }, ctx.drawer ? statusPill(c) : null, clientTags(c)),
    h("div", { class: "cgrid" }, area("stats", statGrid([
      [fmtBytes(c.rx), "Принято ↓", "от клиента"],
      [fmtBytes(c.tx), "Отдано ↑", "клиенту"],
      [c.handshake ? fmtDur(c.ago) : "—", "Рукопожатие", c.handshake ? (c.online ? "назад · онлайн" : "назад") : "не было"],
      [c.expires ? expShort(c.expires) : badMeta(c, "expires") ? "⚠" : "∞", "Срок", c.expires ? fmtTime(c.expires) : badMeta(c, "expires") ? "метка повреждена" : "бессрочно"],
    ])),
    area("info", h("div", { class: "card" },
      kv("IP", h("span", { class: "mono" }, c.ip)),
      c.endpoint ? kv("Адрес клиента", h("span", { class: "mono" }, c.endpoint.replace(/:\d+$/, ""))) : null,
      c.amnezia ? kv("Из Amnezia", (c.amnezia !== name ? `«${c.amnezia}» · ` : "") + "конфиг есть только у клиента")
        : kv("Мимикрия", h("span", { class: "mono" }, !c.mimicry || c.mimicry === "none" ? "без I1-I5" : c.mimicry)),
      c.note ? kv("Заметка", c.note) : null), routeCard(c, r, render), entryBox),
    area("traf", h("div", { class: "card" },
      kv("За месяц", fmtBytes(c.month)), kv("Сегодня", fmtBytes(c.today)),
      kv("Лимит", badMeta(c, "limit") ? "метка повреждена — клиент заблокирован, задай лимит заново"
        : (c.limit ? limitText(c) : "нет") + (badMeta(c, "limit_slow") ? " · режим: метка повреждена — при исчерпании блокировка"
          : c.limit && c.limit_slow ? ` · исчерпал — 🐢 до ${c.limit_slow} Мбит/с` : "")),
      c.limit ? meter(c.used, c.limit) : null,
      kv("Скорость", badMeta(c, "speed") ? "метка повреждена — не ограничивается, задай заново" : speedText(c) || "без ограничения"), chartBox)),
    // Сообщает Telegram-бот: в веб-панели без бота присылать некому — так и говорим
    area("mon", switchRow("Мониторинг активности", noBot() ? "уведомления присылает Telegram-бот — он не установлен"
      : "уведомления в чат, когда клиент пропал и вернулся", c.mon, async (on) => {
      await post("/api/client/mon", { name, on });
      toast(!on ? "🔕 Мониторинг выключен" : noBot() ? "🔔 Включено — но сообщать некому: Telegram-бот не установлен"
        : "🔔 Бот сообщит, когда клиент пропадёт и вернётся", 3500);
    })),
    area("acts", h("div", { class: "actions" },
      c.amnezia ? h("button", { class: "btn-primary", onclick: (ev) => reissue(ev.currentTarget, name) }, "🔁 Перевыпустить конфиг")
        : h("button", { class: "btn-primary", onclick: () => go(`/client/${enc}/qr`) }, icon("qr-code"), "Конфиг и QR"),
      h("button", { onclick: () => go(`/client/${enc}/rename`) }, "✏️ Имя"),
      h("button", { onclick: (ev) => setExpire(ev.currentTarget) }, "⏳ Срок"),
      h("button", { onclick: (ev) => setLimit(ev.currentTarget) }, "📶 Лимит"),
      h("button", { onclick: (ev) => setSpeed(ev.currentTarget) }, "🚀 Скорость"),
      c.amnezia ? null : h("button", { onclick: () => go(`/client/${enc}/mimicry`) }, "🎭 Мимикрия"),
      h("button", { onclick: () => go(`/client/${enc}/note`) }, "📝 Заметка"))),
    // После удаления — шаг назад к списку, а не второй список поверх первого
    area("del", h("button", { class: "btn-danger btn-block", onclick: (ev) => removeClients(ev.currentTarget, [name],
      () => backWith((p) => (/^\/client\//.test(p) ? "/clients" : null))) },
      "🗑 Удалить клиента"))));
});

// Конфиг файлом; в веб-панели рядом — тот же файл в ZIP: AmneziaWG на телефоне
// берёт .conf или .zip. В Telegram файл и так приходит в чат как «имя.conf»
const confBtns = (name, primary = true) => {
  const conf = h("button", { class: primary ? "btn-primary" : null, onclick: (ev) => busy(ev.currentTarget, async () => {
    await deliver({ what: "conf", name }, "Файл и QR — в чате с ботом");
  }) }, TO("✉️ Отправить файл в чат", "⬇️ Скачать .conf"));
  if (!WEB) { conf.classList.add("btn-block"); return conf; }
  return h("div", { class: "even2 confbtns" }, conf,
    h("button", { onclick: (ev) => busy(ev.currentTarget, () => deliver({ what: "conf_zip", name })) }, "🗜 Скачать ZIP"));
};

// Перенесён из Amnezia: приватный ключ только у клиента — конфиг Тулза перевыпускает
// (новый ключ; прежний конфиг перестаёт подключаться)
function reissue(btn, name) {
  return quickAsk(btn, `Перевыпустить конфиг ${name}? Клиенту — новый ключ и QR; адрес, сроки, лимиты и маршрут остаются, `
    + "а прежний конфиг перестанет подключаться — отправь клиенту новый.", "Новый конфиг готов", ["client", "reissue", name],
  () => { S.clients = null; replace(`/client/${encodeURIComponent(name)}/qr`); });
}

// Маршрут клиента: варианты работающего туннеля. В карточке и под QR (done —
// что сделать после выбора; diag — ссылка «Куда идёт адрес»)
function routeCard(c, r, done, diag = true) {
  const kind = r.kind, name = c.name;
  const chipOf = (cur, apply) => ([v, l]) => h("button", {
    class: v === cur ? "on" : null, "data-v": v, title: l, onclick: (ev) => (v === cur ? null : busy(ev.currentTarget, async () => {
      await apply(v); haptic(); toast(`Маршрут ${name}: ${l}`); await done();
    })) }, l);
  const pick = (opts, cur, apply) => h("div", { class: "chips rchips" }, opts.map(chipOf(cur, apply)));
  let body;
  if (!kind) body = h("div", { class: "muted small" }, "Туннели выключены — клиент идёт напрямую через сервер. ", linkTo("Туннели →", "/tunnels"));
  else if (kind === "exits") {
    body = [pick([["off", "Напрямую"], ["shared", "Общий выход"], ...(r.nodes || []).map((n) => [n, "Нода " + n])], c.exit_choice || "shared",
      (v) => call("exits", "client", name, v)),
    r.mode !== "peers" ? hint("Сейчас через exit-ноды идут все клиенты. Выбор переведёт их в режим «выбранные» — остальные останутся на общем выходе.") : null];
  } else if (kind === "xray" && r.per_client && (r.tags || []).length >= 2) {
    // Свой выход Xray клиенту; «по умолчанию» — общий выход или балансировщик.
    // Серверы подписки — свёрнутым списком по именам
    const main = r.main === "balancer" ? "балансировщик" : xrayName(r, r.main);
    const cur = c.xray === false ? "off" : c.xray_out ? "x:" + c.xray_out : "default";
    const apply = (v) => {
      if (v === "off") return call("tunnels", "client", "xray", name, "off");
      toast("Перенастраиваю Xray…", 4000);
      return call("xray", "client", name, v === "default" ? "default" : v.slice(2));
    };
    body = [pick([["default", "По умолчанию" + (main ? ` (${main})` : "")], ...r.tags.filter((t) => !isSubTag(t)).map((t) => ["x:" + t, xrayNameMs(r, t)]),
      ["off", "Напрямую"]], cur, apply),
    routeSubs(r).map((sb) => { const ts = r.tags.filter((t) => t.startsWith(sb.pfx));
      return ts.length ? subGroup(ts.map((t) => ["x:" + t, xrayNameMs(r, t)]), cur, chipOf(cur, apply), sb.name,
        (c.xray_out || "").startsWith(sb.pfx) && c.xray !== false ? xrayName(r, c.xray_out) : "") : null; })];
  } else {
    const t = { warp: "WARP", xray: "Xray", tun2socks: "tun2socks" }[kind] || kind;
    body = pick([["on", "Через " + t], ["off", "Напрямую"]], c[kind] !== false ? "on" : "off", (v) => call("tunnels", "client", kind, name, v));
  }
  return h("div", { class: "card rcard" }, h("div", { class: "eyebrow" }, "маршрут"), body,
    diag ? h("div", { class: "small", style: "margin-top:6px" }, linkTo("🧭 Куда идёт адрес →", `/diag/route/${encodeURIComponent(name)}`)) : null);
}

route(/^\/client\/([^/]+)\/qr$/, async (ctx, name) => {
  const c = await loadClients().then(() => byName(name)).catch(() => null);
  if (c && c.amnezia) {
    return ctx.put(title("📄 " + name),
      h("div", { class: "card" }, h("b", {}, "🐳 Перенесён из Amnezia"),
        h("div", { class: "muted small", style: "margin-top:6px" }, "Конфиг этого клиента есть только у него самого: "
          + "приватного ключа на сервере нет. Он подключается со своим прежним конфигом. Новое устройство или потерянный "
          + "конфиг — перевыпусти: новый ключ и QR, прежний конфиг перестанет работать.")),
      h("button", { class: "btn-primary btn-block", onclick: (ev) => reissue(ev.currentTarget, name) }, "🔁 Перевыпустить конфиг"));
  }
  const d = await post("/api/client/qr", { name });
  // Маршрут — тут же, под QR: новый клиент при туннеле «для выбранных» идёт напрямую,
  // выход выбирается сразу, без поиска в списке. Конфиг от маршрута не зависит — QR тот же
  const rbox = h("div", { "data-name": "route" });
  const drawRoute = () => {
    const cc = byName(name), r = (S.clients && S.clients.route) || {};
    rbox.replaceChildren(...(cc && r.kind
      ? [routeCard(cc, r, async () => { await loadClients(); if (rbox.isConnected) drawRoute(); }, false)] : []));
  };
  if (c) drawRoute();
  ctx.put(
    title("📄 " + name),
    d.png ? h("img", { class: "qr", src: "data:image/png;base64," + d.png, alt: "QR" })
      : h("div", { class: "card muted" }, "Конфиг длинный — в читаемый QR не влезает. Импортируй файлом."),
    h("div", { class: "muted small", style: "text-align:center;margin:6px 0 10px" }, "AmneziaVPN / AmneziaWG → добавить → QR или файл"),
    rbox,
    confBtns(name),
    copyBtn("Скопировать конфиг", d.text),
    shareBox(name),
    h("pre", { class: "small" }, d.text));
});

// Ссылка на конфиг на 5 минут: по ней — QR, текст и файл .conf. Адрес — тот, по
// которому открыта панель (без секретного пути веб-панели)
function shareBox(name) {
  const box = h("div", { "data-name": "share" });
  const idle = () => box.replaceChildren(h("button", { class: "btn-block", onclick: (ev) => busy(ev.currentTarget, make) },
    "🔗 Ссылка на 5 минут"));
  let timer = 0;
  async function make() {
    const d = await post("/api/client/share", { name });
    haptic();
    const left = h("span", {}), field = h("input", { readonly: "", value: d.url, "aria-label": "Ссылка на конфиг" });
    field.onfocus = () => field.select();
    // Остаток — от ответа сервера, а не по часам устройства: они могут спешить или отставать
    const end = Date.now() + (d.ttl || 0) * 1000;
    const tick = () => {
      if (!box.isConnected) return clearInterval(timer);
      const s = Math.max(0, Math.round((end - Date.now()) / 1000));
      left.textContent = s ? `действует ещё ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : "срок истёк";
      if (!s) { clearInterval(timer); idle(); }
    };
    clearInterval(timer); timer = setInterval(tick, 1000); tick();
    box.replaceChildren(h("div", { class: "card" },
      h("div", { class: "eyebrow" }, "ссылка на конфиг · ", left), field,
      h("div", { class: "even2", style: "margin-top:8px" },
        copyBtn("Скопировать", d.url, ""),
        // Открыть — в новой вкладке (в Mini App — в браузере): проверить, что видит человек.
        // Ссылка не одноразовая — открытие её не тратит
        h("button", { class: "btn-primary", "data-name": "share-open", onclick: () => openUrl(d.url) }, icon("external-link"), "Открыть")),
      !WEB && tg && tg.openTelegramLink
        ? h("button", { class: "btn-block", style: "margin-top:8px",
          onclick: () => tg.openTelegramLink("https://t.me/share/url?url=" + encodeURIComponent(d.url)) }, "✈️ Переслать")
        : null,
      h("button", { class: "btn-danger btn-block", onclick: (ev) => busy(ev.currentTarget, async () => {
        await post("/api/client/share/revoke", { id: d.id }); clearInterval(timer); haptic(); toast("Ссылка отозвана"); idle();
      }) }, "🚫 Отозвать"),
      hint("По ссылке — QR, текст и файл .conf, 5 минут. Это доступ к VPN: отправляй только тому, кому конфиг предназначен.")));
  }
  idle();
  return box;
}

route(/^\/client\/([^/]+)\/rename$/, async (ctx, name) => {
  const input = h("input", { value: name, maxlength: 32, autocapitalize: "off", autocomplete: "off" });
  ctx.put(title("✏️ Новое имя"), h("label", {}, "Латиница, цифры, _ и -, до 32"), input,
    enterTo(h("button", { class: "btn-primary btn-block", onclick: (ev) => busy(ev.currentTarget, async (here) => {
      const v = input.value.trim();
      if (!/^[A-Za-z0-9_-]{1,32}$/.test(v)) throw new Error("Имя: латиница, цифры, _ и -, до 32 символов");
      const r = v !== name ? await post("/api/client/rename", { old: name, new: v }) : {};
      if (r.warn) toast("⚠️ " + r.warn, 6000);
      // Карточка со старым именем в истории заменяется новой: «Назад» не ведёт на «Клиента bob нет»
      haptic(); renamedTo(here, `/client/${encodeURIComponent(name)}`, `/client/${encodeURIComponent(v)}`);
    }) }, "Сохранить"), input));
  input.focus();
});

route(/^\/client\/([^/]+)\/note$/, async (ctx, name) => {
  await loadClients();
  const c = byName(name) || {};
  const ta = h("textarea", { maxlength: 190 }, c.note || "");
  ctx.put(title("📝 Заметка · " + name), h("label", {}, "До 190 символов; пусто — удалить" + (WEB ? " · Ctrl+Enter — сохранить" : "")), ta,
    enterTo(h("button", { class: "btn-primary btn-block", onclick: (ev) => busy(ev.currentTarget, async (here) => {
      await post("/api/client/note", { name, text: ta.value.trim() });
      haptic(); toast("Заметка сохранена"); backTo(here, `/client/${encodeURIComponent(name)}`);
    }) }, "Сохранить"), ta));
  ta.focus();
});

// Лимит в поле — так, чтобы сохранение без правки дало те же байты (как
// parse_size в awg2: int(число × единица)); «1.3G» из fmtBytes менял лимит
const sizeText = (n) => {
  for (const [u, m] of [["T", 2 ** 40], ["G", 2 ** 30], ["M", 2 ** 20], ["K", 1024]]) {
    const s = String(+(n / m).toFixed(3));
    if (n >= m && s.split(".")[0].length <= 7 && Math.trunc(parseFloat(s) * m) === n) return s + u;
  }
  return String(+(n / 2 ** 30).toFixed(3)) + "G";
};

route(/^\/client\/([^/]+)\/limit$/, async (ctx, name) => {
  await loadClients();
  const c = byName(name) || {};
  let period = c.period || "month";
  const input = h("input", { placeholder: "50G", value: c.limit ? sizeText(c.limit) : "",
    autocapitalize: "off", autocomplete: "off" });
  const seg = h("div");
  const drawSeg = () => seg.replaceChildren(segText([["month", "В месяц"], ["total", "Всего"]], period, (p) => { period = p; drawSeg(); }));
  drawSeg();
  // Что делать при исчерпании — сразу, без «Сохранить»: работает и для уже стоящего лимита
  let mode = c.limit_slow ? String(c.limit_slow) : "block";
  const modes = h("div");
  const drawModes = () => modes.replaceChildren(h("div", { class: "chips", "data-name": "limit-mode" }, SLOW_MODES.map(([k, l]) =>
    h("button", { class: k === mode ? "on" : null, "data-v": k, onclick: (ev) => (k === mode ? null : busy(ev.currentTarget, async () => {
      await call("client", "limit-mode", name, k); mode = k; haptic(); drawModes();
      toast(k === "block" ? "Исчерпал — блокировать" : `Исчерпал — замедлять до ${k} Мбит/с`);
    })) }, l))));
  drawModes();
  ctx.put(title("📶 Лимит · " + name),
    h("label", {}, "Размер: 50G, 500MB, 1.5T; число без буквы — гигабайты"), input, seg,
    h("label", {}, "Исчерпал лимит"), modes,
    badMeta(c, "limit_slow") ? hint("Метка режима повреждена: сейчас при исчерпании — блокировка. Выбери режим заново.") : null,
    hint("«Блокировать» — клиент отключается, как истёкший; «замедлять» — остаётся на связи на малой скорости. "
      + "«В месяц» — счётчик обнуляется 1-го числа, и всё снимается само; «всего» — считается с этой минуты, без сброса."),
    enterTo(h("button", { class: "btn-primary btn-block", onclick: (ev) => busy(ev.currentTarget, async (here) => {
      const v = input.value.trim().replace(/\s+/g, "").toUpperCase().replace("ГБ", "G").replace("МБ", "M").replace("ТБ", "T").replace("КБ", "K");
      // Как parse_size в awg2: 50G, 50GB, 50GiB, 500M; число без буквы — гигабайты
      if (!/^\d{1,7}([.,]\d{1,3})?([KMGT](I?B)?)?$/.test(v)) throw new Error("Размер: например 50G или 500M");
      await call("client", "limit", name, v, period); haptic(); toast("Лимит установлен"); backTo(here, `/client/${encodeURIComponent(name)}`);
    }) }, "Сохранить"), input));
  input.focus();
});

route(/^\/client\/([^/]+)\/speed$/, async (ctx, name) => {
  await loadClients();
  const c = byName(name) || {};
  const input = h("input", { placeholder: "20", inputmode: "numeric", value: c.speed ? String(c.speed) : "", autocomplete: "off" });
  const save = (here, v) => call("client", "speed", name, v).then(() => {
    haptic(); toast(v === "off" ? "Скорость без ограничения" : `Скорость ${v} Мбит/с`); backTo(here, `/client/${encodeURIComponent(name)}`);
  });
  ctx.put(title("🚀 Скорость · " + name),
    h("label", {}, "Мбит/с — одна цифра на скачивание и отдачу"), input,
    h("div", { class: "chips" }, SPEEDS.map((n) => h("button", { class: c.speed === n ? "on" : null,
      onclick: () => { input.value = String(n); input.focus(); } }, `${n}`))),
    hint("Действует при любом маршруте — напрямую, WARP, Xray, exit-ноды. Если один конфиг стоит на нескольких "
      + "устройствах, они делят скорость. Исчерпал лимит трафика с «замедлять» — действует меньшая из двух."),
    enterTo(h("button", { class: "btn-primary btn-block", onclick: (ev) => busy(ev.currentTarget, async (here) => {
      const v = input.value.trim();
      if (!/^\d{1,5}$/.test(v) || +v < 1 || +v > 10000) throw new Error("Скорость: целое число Мбит/с от 1 до 10000");
      await save(here, String(+v));
    }) }, "Сохранить"), input),
    c.speed ? h("button", { class: "btn-block", onclick: (ev) => busy(ev.currentTarget, (here) => save(here, "off")) }, "♾ Без ограничения") : null);
  input.focus();
});

route(/^\/client\/([^/]+)\/date$/, async (ctx, name) => {
  const def = new Date(Date.now() + 30 * 86400e3);
  def.setMinutes(def.getMinutes() - def.getTimezoneOffset());
  const input = h("input", { type: "datetime-local", value: def.toISOString().slice(0, 16) });
  ctx.put(title("📅 Срок · " + name), h("label", {}, "Клиент заблокируется в это время (время этого устройства)"), input,
    enterTo(h("button", { class: "btn-primary btn-block", onclick: (ev) => busy(ev.currentTarget, async (here) => {
      const ts = Math.floor(new Date(input.value).getTime() / 1000);
      if (!ts || ts < Date.now() / 1000 + 60) throw new Error("Нужна дата в будущем");
      await call("client", "expire", name, ts); haptic(); toast("Срок обновлён"); backTo(here, `/client/${encodeURIComponent(name)}`);
    }) }, "Сохранить"), input));
});

// Мимикрия: профиль и уровень; новый конфиг — сразу на экран QR
// Сколько пакетов профиля войдёт в цепочку: у крупного QUIC под предел длины
// I1-I5 — один, и «цепочка» из него — тот же I1
const chainWord = (n) => !n || n >= 5 ? "" : n === 1 ? "в цепочку влезает только I1: пакет крупный" : `в цепочке ${n} пакета из 5`;
async function mimicryPicker(onPick) {
  const [profiles, srv] = await Promise.all([call("mimicry").then((x) => x || []), call("server", "info").catch(() => ({}))]);
  const srvMim = (srv && srv.mimicry) || "none", srvLevel = String((srv && srv.obf_level) || "1");
  const srvProf = profiles.find((p) => p.id === srvMim) || {};
  const srvLabel = srvProf.label || srvMim;
  // По умолчанию — уровень сервера; выбранный уровень действует и на «Как у сервера»
  let level = srvLevel === "2" ? "2" : "3";
  const lv = h("div", { class: "chips" });
  const list = h("div", { class: "card list" });
  const sub = (text, n) => [text, level === "3" && chainWord(n) ? h("div", { class: "sub warn" }, chainWord(n)) : null];
  const drawList = () => list.replaceChildren(
    h("div", { class: "item", onclick: () => onPick(srvMim === "none" || srvLevel === "1" ? "server" : `server:${level}`) },
      h("div", { class: "main" }, h("div", { class: "title" }, "Как у сервера"),
        srvMim === "none" || srvLevel === "1" ? h("div", { class: "sub" }, "у сервера без I1-I5")
          : sub(h("div", { class: "sub" }, `${srvLabel} — у сервера ${srvLevel === "2" ? "только I1" : "цепочка"}, уровень — выбранный выше`), srvProf.chain))),
    h("div", { class: "item", onclick: () => onPick("none") }, h("div", { class: "main" }, h("div", { class: "title" }, "Без I1-I5"))),
    ...profiles.map((p) => h("div", { class: "item", "data-name": "mim-" + p.id, onclick: () => onPick(`${p.id}:${level}`) },
      h("div", { class: "main" }, h("div", { class: "title" }, p.label), sub(h("div", { class: "sub" }, p.hint), p.chain)))));
  const drawLv = () => lv.replaceChildren(...[["3", "Цепочка I1-I5"], ["2", "Только I1"]].map(([v, l]) =>
    h("button", { class: "chip" + (level === v ? " on" : ""), onclick: () => { level = v; drawLv(); drawList(); } }, l)));
  drawLv(); drawList();
  return [
    h("div", { class: "muted small", style: "margin:0 4px 6px" }, "Пакеты I1-I5 перед рукопожатием — под какой протокол маскироваться. Keenetic читает только I1, WireSock — ни одного."),
    h("label", {}, "Уровень"), lv, list,
  ];
}

route(/^\/client\/([^/]+)\/mimicry$/, async (ctx, name) => {
  // Смена — с вопросом (старый конфиг перестанет подключаться) и одна за раз:
  // двойной тап не шлёт второй запрос, список на время запроса не нажимается
  const box = h("div");
  let running = false;
  box.append(...await mimicryPicker(async (spec) => {
    if (running) return;
    running = true;
    try {
      if (!await confirmTg(`Сменить мимикрию ${name}? Старый конфиг перестанет подключаться — понадобится новый (QR или файл).`)) return;
      box.classList.add("reloading");
      await busy(null, async (here) => {
        toast("Генерирую мимикрию…", 4000);
        const r = await call("client", "mimicry", name, spec) || {};
        const n = Number(r.packets) || 0;
        haptic(); toast(`Мимикрия обновлена${n ? (n === 1 ? ": только I1" : `: I1-I${n}`) : ""} — старый конфиг больше не подключится`, 3500);
        if (here()) replace(`/client/${encodeURIComponent(name)}/qr`);
      });
    } finally { running = false; box.classList.remove("reloading"); }
  }));
  ctx.put(title("🎭 Мимикрия · " + name), box);
});

// ── Новый клиент ──────────────────────────────────────────
// Случайное имя: 6 букв и цифра (qtrbka7), криптостойко, не из занятых
function randName(taken) {
  const pick = (abc) => { const b = new Uint32Array(1); let x;
    do { crypto.getRandomValues(b); x = b[0]; } while (x >= 4294967296 - 4294967296 % abc.length);
    return abc[x % abc.length]; };
  for (;;) {
    let n = "";
    for (let i = 0; i < 6; i++) n += pick("abcdefghijklmnopqrstuvwxyz");
    n += pick("0123456789");
    if (!taken.has(n)) return n;
  }
}
function expireField() {
  const sel = h("select", {}, EXPIRES.map(([v, l]) => h("option", { value: v }, l)), h("option", { value: "date" }, "📅 До даты…"));
  const date = h("input", { type: "datetime-local", style: "display:none;margin-top:8px" });
  sel.onchange = () => { date.style.display = sel.value === "date" ? "" : "none"; };
  const value = () => {
    if (sel.value !== "date") return sel.value;
    const ts = Math.floor(new Date(date.value).getTime() / 1000);
    if (!ts || ts < Date.now() / 1000 + 60) throw new Error("Нужна дата в будущем");
    return String(ts);
  };
  return { nodes: [h("label", {}, "Срок действия"), sel, date], value };
}

route(/^\/add$/, async (ctx) => {
  const d = await loadClients();
  const taken = new Set(d.rows.map((c) => c.name));
  const free = () => randName(taken);
  const name = h("input", { placeholder: "anna_phone", maxlength: 32, autocapitalize: "off", autocomplete: "off" });
  const exp = expireField();
  let spec = "server";
  const mimLabel = h("div", { class: "muted small" }, "Мимикрия: как у сервера");
  const pro = d.profile === "pro";
  ctx.put(title("➕ Новый клиент"),
    h("label", {}, "Имя — латиница, цифры, _ и -, до 32"),
    h("div", { class: "row" }, name, h("button", { "aria-label": "Случайное имя", title: "Случайное имя", onclick: () => { name.value = free(); } }, "🎲")),
    exp.nodes,
    pro ? h("div", { style: "margin-top:12px" }, mimLabel, h("button", { class: "btn-block", onclick: async () => {
      const box = h("div", { class: "sheet" }, h("h3", {}, "🎭 Мимикрия"));
      let close = null;
      box.append(...await mimicryPicker((s) => { spec = s; mimLabel.textContent = "Мимикрия: " + (s === "server" ? "как у сервера" : s === "none" ? "без I1-I5" : s); close(); }));
      if (ctx.live()) close = sheetOpen(box);
    } }, "🎭 Выбрать мимикрию")) : null,
    enterTo(h("button", { class: "btn-primary btn-block", onclick: (ev) => busy(ev.currentTarget, async (here) => {
      const v = name.value.trim() || free();
      if (!/^[A-Za-z0-9_-]{1,32}$/.test(v)) throw new Error("Имя: латиница, цифры, _ и -, до 32 символов");
      if (taken.has(v)) throw new Error(`Имя ${v} уже занято`);
      await post("/api/client/add", { name: v, expire: exp.value(), mimicry: spec });
      haptic(); toast("Клиент создан");
      if (here()) replace(`/client/${encodeURIComponent(v)}/qr`);
    }) }, "Создать"), name));
  if (WEB) name.focus();          // в Telegram клавиатура закрыла бы срок и «Создать», а имя необязательно
});

route(/^\/bulk$/, async (ctx) => {
  let mode = "prefix";
  const tabs = h("div", { class: "chips" });
  const prefix = h("input", { value: "user", maxlength: 27, autocapitalize: "off" });
  const count = h("input", { type: "number", min: 1, max: 200, value: 5 });
  const names = h("textarea", { placeholder: "anna, boris, vera" });
  const box = h("div");
  const exp = expireField();
  const draw = () => {
    tabs.replaceChildren(...[["prefix", "Префикс + номер"], ["names", "Имена списком"]].map(([v, l]) =>
      h("button", { class: "chip" + (mode === v ? " on" : ""), onclick: () => { mode = v; draw(); } }, l)));
    box.replaceChildren(...(mode === "prefix"
      ? [h("label", {}, "Префикс — получатся user-001, user-002…"), prefix, h("label", {}, "Сколько (1-200)"), count]
      : [h("label", {}, "Имена через запятую"), names]));
  };
  draw();
  const make = h("button", { class: "btn-primary btn-block", onclick: (ev) => busy(ev.currentTarget, async () => {
    let spec;
    if (mode === "prefix") {
      const p = prefix.value.trim(), n = Number(count.value);
      if (!/^[A-Za-z0-9_-]{1,27}$/.test(p)) throw new Error("Префикс: латиница, цифры, _ и -, до 27 символов");
      // Только целое: «2.5» awg2 не поймёт
      if (!/^\d{1,3}$/.test(count.value.trim()) || !(n >= 1 && n <= 200)) throw new Error("Количество — целое от 1 до 200");
      spec = `${p}:${n}`;
    } else {
      const list = names.value.split(",").map((s) => s.trim()).filter(Boolean);
      if (!list.length || !list.every((s) => /^[A-Za-z0-9_-]{1,32}$/.test(s))) throw new Error("Имена: латиница, цифры, _ и -, через запятую");
      spec = list.join(",");
    }
    const e = exp.value();
    await runJob(ctx, "Создание клиентов", ["clients", "bulk", spec, ...(e ? [`expire=${e}`] : [])], (created) => {
      const list = Array.isArray(created) ? created : [];
      return [
        h("div", { class: "card" }, h("b", {}, `Создано: ${list.length}`), h("div", { class: "muted small" }, list.join(", "))),
        list.length ? h("button", { class: "btn-primary btn-block", onclick: (ev2) => busy(ev2.currentTarget, async () => {
          await deliver({ what: "zip", names: list }, "Архив конфигов — в чате с ботом");
        }) }, TO("📦 Конфиги архивом в чат", "📦 Скачать конфиги архивом")) : null,
        h("button", { class: "btn-block", onclick: () => replace("/clients") }, "👥 К списку"),
      ];
    }, { onBack: back });
  }) }, "Создать");
  ctx.put(title("➕ Несколько клиентов"), tabs, box, exp.nodes, enterTo(make, prefix, count, names));
});

// ── Сервер ────────────────────────────────────────────────
const PROFILES = { lite: "AmneziaVPN", pro: "Мощный", standard: "Standard" };
// DNS в конфигах клиентов — тот же список, что CLIENT_DNS в awg2 и в боте; первый — по умолчанию
const DNS = [["Cloudflare", "1.1.1.1, 1.0.0.1"], ["Google", "8.8.8.8, 8.8.4.4"], ["Quad9", "9.9.9.9, 149.112.112.112"],
  ["DNS4EU", "86.54.11.1, 86.54.11.13"], ["OpenDNS", "208.67.222.222, 208.67.220.220"],
  ["AdGuard", "94.140.14.14, 94.140.15.15"], ["Control D", "76.76.2.0, 76.76.10.0"]];

route(/^\/server$/, async (ctx) => {
  const [r, amz] = await Promise.all([callR(["server", "info"]), call("amnezia", "status").catch(() => null)]);
  const amzOn = !!(amz && (amz.container || amz.migrated));
  // Подсказка о переходе на 3.1 — не предупреждение: сервер на 2.0 — обычный выбор,
  // а переход — в «Протоколе»; в карточке — только то, что правда требует внимания
  const d = r.data || {};
  const state = !d.exists ? "" : d.up ? "on" : "bad";
  forgetAlerts(r.data, d.reboot);
  ctx.put(title("Сервер"),
    d.reboot && !alertHidden(d.reboot) ? alertCard([[d.reboot, "/server/module", !/не (собран|загружен)/.test(d.reboot)]]) : null,
    d.exists ? ecard({ state, name: "awg0", attrs: { "data-name": "awg0" },
      right: pill(d.up ? "поднят" : "не поднят", d.up ? "ok" : "bad"),
      meta: [tag("AWG " + (d.proto || "?"), "accent"), tag(d.profile_label || PROFILES[d.profile] || d.profile || ""),
        tag("MTU " + d.mtu), tag(d.region === "ru" ? "Россия" : "мир", "", "globe")],
      lines: [h("span", { onclick: (ev) => { ev.stopPropagation(); copy(d.endpoint); }, style: "cursor:pointer" }, d.endpoint || "", " ", icon("copy"))],
      acts: [act("refresh-cw", "Рестарт", (b) => quickAsk(b, AWG0_RESTART, "awg0 перезапущен", ["server", "restart"])),
        act("shuffle", "Протокол", () => go("/server/proto")), act("globe", "Endpoint", () => go("/server/endpoint")),
        act("map-pin", "Входы", () => go("/server/entries"))] })
      : ecard({ name: "Сервер не создан", right: pill(d.installed ? "компоненты есть" : "нет компонентов", d.installed ? "ok" : "warn"),
        lines: ["Создай сервер — те же вопросы, что в меню awg2"] }),
    d.exists ? statGrid([
      [String(d.clients || 0), "Клиентов", "конфигов на сервере", () => go("/clients")],
      [String(d.port), "UDP-порт", d.domain ? "домен " + d.domain : "IP в конфигах"],
      [d.net || "—", "Подсеть", "адреса клиентов"],
      [d.mimicry && d.mimicry !== "none" ? d.mimicry : "нет", "Мимикрия", d.mimicry_domain || (d.mimicry && d.mimicry !== "none" ? "пакеты I1-I5" : "без I1-I5")],
    ]) : null,
    // Сервер Amnezia на этом VPS: перенос лучше создания — клиенты остаются со своими конфигами
    !d.exists && amz && amz.container && !amz.migrated ? ecard({ name: "Найден сервер Amnezia", attrs: { "data-name": "amnezia" },
      right: pill(amz.running ? "работает" : "остановлен", amz.running ? "ok" : "warn"),
      lines: ["Перенеси его в Тулзу — клиенты останутся со своими конфигами, перевыдавать не нужно"],
      acts: [act("arrow-left-right", "Перенос", () => go("/server/amnezia"))] }) : null,
    !d.exists ? btn("✨ Создать сервер", () => go("/server/create"), "btn-block" + (d.installed && !(amz && amz.container) ? " btn-primary" : "")) : null,
    h("h2", {}, "Обслуживание"),
    h("div", { class: "card list" },
      d.exists ? menuItem("🎛 Параметры AWG", "Jc, S1-S4, H1-H4 вручную", () => go("/server/params")) : null,
      menuItem("🧩 Модуль ядра", "версии, обновление, откат", () => go("/server/module")),
      menuItem("🛡 Антисканер", "сети сканеров РКН и госорганов — не до портов сервера", () => go("/server/antiscan")),
      menuItem("🚫 VK и Max мимо VPN", "клиенты VPN не ходят через сервер в сети VK", () => go("/server/vkblock")),
      menuItem("🇷🇺 РФ мимо VPN", "клиенты VPN не ходят через сервер в сети России", () => go("/server/rublock")),
      menuItem("✉️ Почта: порт 25", "клиенты VPN не шлют почту через сервер — спам не уйдёт", () => go("/server/smtp")),
      d.exists ? menuItem("📍 Точки входа", "клиенты через другой сервер (каскад) — свой Endpoint", () => go("/server/entries")) : null,
      amzOn ? menuItem("🐳 Перенос из Amnezia", amz.migrated ? "сделан — вернуть или удалить контейнер"
        : "сервер из Docker-контейнера, клиенты без перевыдачи", () => go("/server/amnezia")) : null,
      menuItem(d.installed ? "📦 Компоненты" : "📦 Установить компоненты", "пакеты, модуль, amneziawg-tools",
        () => jobAsk(ctx, "Пакеты, заголовки ядра, сборка модуля AmneziaWG и amneziawg-tools из исходников. Обычно 5-15 минут. "
          + "Если ядру нет заголовков, поставится свежее ядро — тогда понадобится перезагрузка.", "Установка компонентов", ["server", "install"])),
      menuItem("🛠 Починить", "конфиги, правила, службы", () => runJob(ctx, "Проверка и ремонт", ["server", "repair"],
        (res) => (res ? h("div", { class: "card" }, kv("Найдено проблем", res.issues || 0), kv("Исправлено", res.fixed || 0)) : null))),
      menuItem("♻️ Перезагрузка", "панель и бот вернутся сами", () => quickAsk(null,
        "Перезагрузить сервер? Панель и бот вернутся сами через минуту-две.", "Сервер перезагружается", ["server", "reboot"], () => {}))),
    d.exists ? h("button", { class: "btn-danger btn-block", onclick: (ev) => quickAsk(ev.currentTarget,
      "Сброс сервера: awg0 и все клиенты будут удалены, туннели выключены. Перед сбросом делается авто-бэкап, "
      + "компоненты остаются. Сбросить?", "Сервер сброшен", ["server", "reset"]) }, "⚠️ Сбросить сервер") : null);
});

// Антисканер: новые подключения из сетей сканеров РКН, СКИПА и госорганов
// отбрасываются до служб сервера. Списки качает и проверяет awg2
const num = (n) => String(Math.round(+n || 0)).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
route(/^\/server\/antiscan$/, async (ctx) => {
  const d = (await call("antiscan", "status")) || {};
  const on = !!d.enabled, lists = d.lists || [], allow = d.allow || [], top = d.top || [];
  const ip = h("input", { placeholder: "1.2.3.4 или 1.2.3.0/24", autocapitalize: "off", autocomplete: "off",
    "aria-label": "Адрес или подсеть", style: "flex:1;min-width:0" });
  function setList(b, id) {
    const want = lists.filter((x) => !!x.on !== (x.id === id)).map((x) => x.id);
    if (!want.length) return fail(new Error("Нужен хотя бы один список"));
    return quick(b, "Списки применены", ["antiscan", "lists", want.join(",")]);
  }
  const add = btn("➕ Добавить", (b) => {
    const v = ip.value.trim();
    if (!/^[0-9A-Fa-f.:]+(\/\d{1,3})?$/.test(v)) return fail(new Error("Нужен IPv4 или IPv6 адрес, можно с маской"));
    return quick(b, "Исключение добавлено", ["antiscan", "allow", "add", v]);
  });
  add.style.flex = "none"; add.style.whiteSpace = "nowrap";
  ctx.put(title("🛡 Антисканер"),
    hint("Новые подключения из сетей сканеров РКН и госорганов отбрасываются до SSH, Xray и панелей. "
      + "VPN-трафик клиентов не трогается."),
    h("div", { class: "card" },
      kv("Статус", !on ? h("span", { class: "muted" }, "○ выключен") : d.active ? h("span", { class: "ok" }, "● включён")
        : h("span", { class: "warn" }, "▲ правило не на месте")),
      on ? kv("Подсетей", num((d.v4 || 0) + (d.v6 || 0))) : null,
      on ? kv("Отбито", num(d.dropped) + " подключений") : null,
      d.updated ? kv("Списки", fmtTime(d.updated)) : null,
      d.error ? h("div", { class: "small warn" }, "▲ " + d.error) : null),
    h("div", { class: "actions" },
      on ? btn("⏹ Выключить", (b) => quickAsk(b, "Выключить антисканер? Правило и наборы снимаются, сканеры снова "
        + "увидят порты сервера.", "Антисканер выключен", ["antiscan", "off"]))
        : btn("✅ Включить", (b) => quickAsk(b, "Включить антисканер? Новые подключения из сетей списков не пройдут — "
          + "в том числе клиенты VPN и, возможно, ты сам с другого адреса. Твой текущий адрес и SSH — в исключения сами. "
          + "Выключить можно здесь или в боте.", "Антисканер включён", ["antiscan", "on"]), "btn-primary"),
      on ? btn("🔄 Обновить списки", (b) => quick(b, "Списки обновлены", ["antiscan", "update"])) : null,
      btn("📜 Журнал", () => go("/log/antiscan"))),
    top.length ? [h("h2", {}, "Чаще всего стучались"), h("div", { class: "card" }, top.map((t) =>
      h("div", { style: "padding:5px 0" }, h("div", {}, h("b", {}, num(t.packets)), " · ", t.net),
        t.org ? h("div", { class: "muted small" }, t.org) : null)))] : null,
    h("h2", {}, "Списки"),
    h("div", { class: "card list" }, lists.map((x) => h("div", { class: "item", onclick: (ev) => setList(ev.currentTarget, x.id) },
      h("div", { class: "check" + (x.on ? " on" : "") }, x.on ? icon("check") : null),
      h("div", { class: "main" }, h("div", { class: "title" }, x.name),
        h("div", { class: "sub" }, x.entries ? num(x.entries) + " подсетей" : "скачается при включении"))))),
    h("h2", {}, "Исключения"),
    hint("Адрес или подсеть из исключений не блокируется. Адреса сервера и открытых SSH-сессий — в исключениях всегда."
      + (d.ssh && d.ssh.length ? " Твой SSH: " + d.ssh.join(", ") + "." : "")),
    allow.length ? h("div", { class: "card list" }, allow.map((a) => h("div", { class: "item", onclick: (ev) =>
      quickAsk(ev.currentTarget, `Убрать исключение ${a}?`, "Исключение убрано", ["antiscan", "allow", "del", a]) },
    h("div", { class: "main" }, h("div", { class: "title mono wrap" }, a)), h("div", { class: "side bad" }, icon("x"))))) : null,
    h("div", { class: "row", style: "gap:8px;margin-top:8px" }, ip, enterTo(add, ip)),
    hint("Клиенты VPN, которые подключаются из этих сетей, тоже не подключатся — для них есть исключения."));
});

// VK и Max мимо VPN: трафик клиентов VPN в сети VK сервер отбрасывает — приложения
// VK не видят его адрес. Список качает и проверяет awg2
route(/^\/server\/vkblock$/, async (ctx) => {
  const d = (await call("vkblock", "status")) || {};
  const on = !!d.enabled;
  ctx.put(title("🚫 VK и Max мимо VPN"),
    hint("Клиенты VPN не ходят через сервер в сети VK: ВКонтакте, Max, Одноклассники. Приложения VK не видят адрес "
      + "сервера и не могут сдать его как VPN."),
    h("div", { class: "card", "data-name": "vkblock-status" },
      kv("Статус", !on ? h("span", { class: "muted" }, "○ выключено") : d.active ? h("span", { class: "ok" }, "● включено")
        : h("span", { class: "warn" }, "▲ правило не на месте")),
      on ? kv("Подсетей", num((d.v4 || 0) + (d.v6 || 0))) : null,
      on ? kv("Отбито", num(d.dropped) + " пакетов") : null,
      d.updated ? kv("Список", fmtTime(d.updated)) : null,
      d.error ? h("div", { class: "small warn" }, "▲ " + d.error) : null),
    h("div", { class: "actions" },
      on ? btn("⏹ Выключить", (b) => quickAsk(b, "Выключить? Правило и наборы снимаются — клиенты VPN снова пойдут "
        + "в VK через сервер.", "VK и Max снова через VPN", ["vkblock", "off"]))
        : btn("✅ Включить", (b) => quickAsk(b, "Включить? ВКонтакте, Max и другие сервисы VK у клиентов через VPN "
          + "перестанут открываться — в приложении VPN их надо пустить мимо туннеля. Выключить можно здесь или в боте.",
        "VK и Max мимо VPN включено", ["vkblock", "on"]), "btn-primary"),
      on ? btn("🔄 Обновить список", (b) => quick(b, "Список обновлён", ["vkblock", "update"])) : null,
      btn("📜 Журнал", () => go("/log/vkblock"))),
    hint("Сервисы VK у клиентов через VPN не откроются — в приложении VPN их пускают мимо туннеля. Список сетей VK — "
      + "C24Be/AS_Network_List, обновляется раз в сутки. Трафик самого сервера не трогается."));
});

// РФ мимо VPN: трафик клиентов VPN в сети России сервер не пускает — сразу отказ.
// Российские сайты не видят адрес зарубежного сервера. Противоположно «РФ напрямую»
route(/^\/server\/rublock$/, async (ctx) => {
  const d = (await call("rublock", "status")) || {};
  const on = !!d.enabled;
  ctx.put(title("🇷🇺 РФ мимо VPN"),
    hint("Клиенты VPN не ходят через сервер в сети России. Российские сайты и приложения не видят адрес сервера и не "
      + "могут сдать его как VPN — для зарубежного сервера."),
    h("div", { class: "card", "data-name": "rublock-status" },
      kv("Статус", !on ? h("span", { class: "muted" }, "○ выключено") : d.active ? h("span", { class: "ok" }, "● включено")
        : h("span", { class: "warn" }, "▲ правило не на месте")),
      on ? kv("Сетей России", num(d.nets)) : null,
      on ? kv("Отказано", num(d.blocked) + " пакетов") : null,
      d.updated ? kv("Список", fmtTime(d.updated) + (d.src ? " · " + d.src : "")) : null,
      d.error ? h("div", { class: "small warn" }, "▲ " + d.error) : null,
      on && d.home ? h("div", { class: "small warn" }, "▲ Сервер в России: российские сайты и так видят российский адрес. "
        + "«РФ мимо VPN» нужен зарубежному серверу; серверу в России — «РФ напрямую» (Туннели).") : null,
      !on && d.rudirect ? h("div", { class: "small muted" }, "Сейчас включено «РФ напрямую» (Туннели) — противоположный "
        + "режим. Сначала выключи его.") : null),
    h("div", { class: "actions" },
      on ? btn("⏹ Выключить", (b) => quickAsk(b, "Выключить? Правило и набор снимаются — клиенты VPN снова пойдут "
        + "в сети России через сервер.", "РФ мимо VPN выключено", ["rublock", "off"]))
        : btn("✅ Включить", (b) => quickAsk(b, "Включить? Российские сайты и приложения у клиентов через VPN перестанут "
          + "открываться — в приложении VPN их надо пустить мимо туннеля. Выключить можно здесь или в боте.",
        "РФ мимо VPN включено", ["rublock", "on"]), "btn-primary"),
      on ? btn("🔄 Обновить список", (b) => quick(b, "Список обновлён", ["rublock", "update"])) : null,
      btn("📜 Журнал", () => go("/log/rublock"))),
    hint("Российские сервисы у клиентов через VPN сразу получат отказ — в приложении VPN их пускают мимо туннеля. "
      + "Список сетей России — ipverse (данные RIPE), обновляется раз в сутки. Трафик самого сервера не трогается."));
});

// Почта: порт 25 — клиенты VPN не отправляют почту через сервер напрямую почтовым
// серверам: спам с сервера не уйдёт, хостер не заблокирует сервер
route(/^\/server\/smtp$/, async (ctx) => {
  const d = (await call("smtpblock", "status")) || {};
  const on = !!d.enabled;
  ctx.put(title("✉️ Почта: порт 25"),
    hint("Клиенты VPN не отправляют почту через сервер на порт 25 — спам с сервера не уйдёт, хостер не заблокирует "
      + "сервер. Почтовые приложения шлют письма через 465 и 587 — они работают."),
    h("div", { class: "card", "data-name": "smtpblock-status" },
      kv("Порт 25", !on ? h("span", { class: "muted" }, "○ открыт") : d.active ? h("span", { class: "ok" }, "● закрыт для клиентов")
        : h("span", { class: "warn" }, "▲ правила не на месте")),
      on ? kv("Отбито", num(d.dropped) + " попыток") : null),
    h("div", { class: "actions" },
      on ? btn("🔓 Открыть порт 25", (b) => quickAsk(b, "Открыть порт 25? Клиенты VPN снова смогут слать почту через "
        + "сервер напрямую почтовым серверам — и спам тоже.", "Порт 25 открыт", ["smtpblock", "off"]))
        : btn("🔒 Закрыть порт 25", (b) => quick(b, "Порт 25 закрыт", ["smtpblock", "on"]), "btn-primary")),
    hint("Соединения к самому серверу и его собственная почта не трогаются. Счётчик сбрасывается при перезагрузке."));
});

// Перенос из Amnezia (Docker): сервер AWG из контейнера приложения AmneziaVPN — в awg0
// Тулзы с теми же ключами и параметрами. Читает и переносит awg2, здесь — экран
const AMZ_BLOCK = { server: "Сервер Тулзы уже создан — перенос только на сервер без своего awg0 (Сбросить сервер).",
  components: "Сначала установи компоненты.", proto: "Модуль ядра не умеет эту версию AWG — обнови модуль." };
route(/^\/server\/amnezia$/, async (ctx) => {
  const d = (await call("amnezia", "scan")) || {};
  if (d.migrated) {
    return ctx.put(title("🐳 Перенос из Amnezia"),
      h("div", { class: "card" }, kv("Статус", h("span", { class: "ok" }, "● перенос сделан")),
        kv("Контейнер", h("span", { class: "mono" }, (d.container || "") + " — остановлен, не удалён"))),
      hint("«Вернуть Amnezia» снимает awg0 Тулзы (перед этим — бэкап) и запускает контейнер. Клиенты, созданные в Тулзе "
        + "после переноса, в Amnezia не попадут. Когда всё работает — контейнер можно удалить."),
      h("div", { class: "actions" },
        btn("↩️ Вернуть Amnezia", () => jobAsk(ctx, "Вернуть Amnezia? awg0 Тулзы будет снят, контейнер запустится снова.",
          "Возврат Amnezia", ["amnezia", "revert"])),
        btn("🗑 Удалить контейнер", (b) => quickAsk(b, "Удалить контейнер Amnezia навсегда? Вернуть Amnezia будет нельзя. "
          + "Сервер и клиенты в Тулзе остаются.", "Контейнер удалён", ["amnezia", "remove"], () => replace("/server")))));
  }
  if (!d.container) return ctx.put(title("🐳 Перенос из Amnezia"), h("div", { class: "empty" }, "Контейнер Amnezia на сервере не найден"));
  if (d.error) return ctx.put(title("🐳 Перенос из Amnezia"), h("div", { class: "card bad" }, "❌ " + d.error));
  const cl = d.clients || [], blockers = d.blockers || [], errors = d.errors || [];
  const ok = !blockers.length && !errors.length;
  ctx.put(title("🐳 Перенос из Amnezia"),
    h("div", { class: "card" },
      kv("Контейнер", h("span", {}, h("span", { class: "mono" }, d.container), " · ", d.running ? "работает" : "остановлен")),
      kv("Протокол", "AWG " + (d.proto || "?")), kv("Порт", d.port + "/udp"), kv("Подсеть", h("span", { class: "mono" }, d.net || "")),
      kv("Клиентов", String(cl.length))),
    [...(d.warnings || []).map((w) => h("div", { class: "small warn" }, "▲ " + w)),
      ...errors.map((e) => h("div", { class: "small bad" }, "✖ " + e)),
      ...blockers.map((b) => h("div", { class: "small bad" }, "✖ " + (AMZ_BLOCK[b] || b)))],
    cl.length ? [h("h2", {}, "Клиенты"), h("div", { class: "card list" }, cl.map((c) => h("div", { class: "item" },
      h("div", { class: "main" }, h("div", { class: "title" }, c.name),
        h("div", { class: "sub mono" }, c.ip + (c.orig && c.orig !== c.name ? " · " + c.orig : ""))))))] : null,
    hint("Ключи, порт и параметры — те же: клиенты подключаются со своими конфигами, перевыдавать не нужно. "
      + "Приватных ключей клиентов на сервере нет — конфиг и QR им Тулза перевыпустит по просьбе. Приложение AmneziaVPN "
      + "после переноса этим сервером не управляет (как клиент — работает)."),
    ok ? btn("🚚 Перенести", () => jobAsk(ctx, "Перенести? Контейнер будет остановлен (не удалён), awg0 Тулзы поднимется с теми же "
      + "ключами и портом. Клиенты на пару секунд потеряют связь и переподключатся сами. Не поднимется — Amnezia вернётся "
      + "автоматически.", "Перенос из Amnezia", ["amnezia", "migrate"]), "btn-primary btn-block")
      : blockers.includes("components") ? btn("📦 Установить компоненты", () => jobAsk(ctx, "Установить компоненты? Обычно 5-15 минут.",
        "Установка компонентов", ["server", "install"]), "btn-block") : null);
});

// Создание сервера — те же вопросы, что задают меню awg2 и бот, одной формой
route(/^\/server\/create$/, async (ctx) => {
  const [info, profiles] = await Promise.all([call("server", "info"), call("mimicry")]);
  if (info.exists) {
    return ctx.put(h("div", { class: "empty" }, "Сервер уже создан"),
      h("button", { class: "btn-block", onclick: () => replace("/server") }, "🖥 К серверу"));
  }
  // Без компонентов форма упёрлась бы в «не установлены» — сначала они; «Назад» после задачи вернёт сюда же
  if (!info.installed) {
    return ctx.put(title("Создание сервера"),
      h("div", { class: "card" }, "Сначала нужны компоненты: пакеты, заголовки ядра, модуль AmneziaWG и amneziawg-tools — "
        + "сборка из исходников, обычно 5-15 минут. Когда закончится — вернёшься к созданию сервера."),
      btn("📦 Установить компоненты", () => runJob(ctx, "Установка компонентов", ["server", "install"]), "btn-block btn-primary"));
  }
  const why31 = { tools: "▲ amneziawg-tools не умеют 3.1 — обнови модуль и tools (5-10 минут), затем вернёшься сюда",
    module: "▲ Модуль ядра собран без 3.1 — обнови модуль и tools (5-10 минут), затем вернёшься сюда" }[info.proto31_why]
    || "▲ 3.1 не прошла проверку на сервере" + (info.reboot ? ": " + info.reboot : " — Сервер → Модуль ядра");
  const mims = profiles || [];
  const f = { region: "world", profile: "lite", lite: "none", level: "3", proto: info.proto31 ? "3.1" : "2.0" };
  const box = h("div");
  const chips = (key, opts) => h("div", { class: "chips" }, opts.map(([v, l]) =>
    h("button", { class: "chip" + (f[key] === v ? " on" : ""), onclick: () => { f[key] = v; draw(); } }, l)));
  const mimSel = h("select", { onchange: () => draw() }, mims.map((p) => h("option", { value: p.id }, p.label)));
  if (mims.some((p) => p.id === "dns")) mimSel.value = "dns";
  const dnsSel = h("select", { onchange: () => draw() }, DNS.map(([l, ips], i) => h("option", { value: i }, `${l} — ${ips}`)),
    h("option", { value: "manual" }, "Вручную…"));
  const dnsIn = h("input", { placeholder: "1.1.1.1, 8.8.8.8", inputmode: "decimal" });
  const mtu = h("input", { type: "number", min: 1280, max: 1500 });
  const net = h("input", { placeholder: "случайная 10.x.y.0/24", autocapitalize: "off", autocomplete: "off" });
  const port = h("input", { type: "number", min: 443, max: 65535, placeholder: "случайный" });
  const ep = h("input", { placeholder: "vpn.example.com", autocapitalize: "off", autocomplete: "off" });
  const first = h("input", { placeholder: "случайное", maxlength: 32, autocapitalize: "off", autocomplete: "off" });

  function draw() {
    const pro = f.profile === "pro", rec = pro ? "1320" : "1280";
    const mim = mims.find((p) => p.id === mimSel.value);
    mtu.placeholder = rec;
    box.replaceChildren(...[
      h("label", {}, "Где стоит сервер — от этого зависят домены мимикрии"),
      chips("region", [["world", "🌍 Мир / Европа"], ["ru", "🇷🇺 Россия"]]),
      h("label", {}, "Профиль"),
      chips("profile", [["lite", "AmneziaVPN"], ["pro", "Мощный"]]),
      hint(pro ? "Широкие диапазоны и I1-I5 — сильнее против DPI"
        : "Как официальный клиент: MTU 1280, без I1-I5 (рекомендуется)"),
      h("label", {}, "Мимикрия"),
      pro ? chips("level", [["3", "Цепочка I1-I5"], ["2", "Только I1"], ["none", "Без I1-I5"]])
        : chips("lite", [["none", "Без I1-I5"], ["dns:2", "Пакет I1 (DNS)"]]),
      pro && f.level !== "none" ? [mimSel, mim ? hint(mim.hint) : null] : null,
      hint(pro ? "Цепочка — полная; только I1 — для Keenetic; без I1-I5 — для WireSock"
        : "У официального клиента AmneziaVPN строк I нет; пакет I1 — один компактный DNS-запрос"),
      h("label", {}, "Версия протокола — на весь сервер"),
      chips("proto", info.proto31 ? [["3.1", "AWG 3.1"], ["2.0", "AWG 2.0"]] : [["2.0", "AWG 2.0"]]),
      hint(info.proto31 ? "3.1 — быстрее, заголовки под шифром; клиентам нужен AmneziaVPN 5.0.1.5+ или AmneziaWG с 3.1. "
        + "2.0 — подключится любой клиент AmneziaWG" : why31),
      !info.proto31 && ["tools", "module"].includes(info.proto31_why)
        ? btn("⬆️ Обновить модуль и tools", () => jobAsk(ctx, "Собрать и поставить последние модуль ядра и amneziawg-tools? "
          + "Обычно 5-10 минут; модуль перезагрузится.", "Обновление модуля и tools", ["module", "all"]), "btn-block") : null,
      h("label", {}, "DNS для клиентов"), dnsSel, dnsSel.value === "manual" ? dnsIn : null,
      h("label", {}, `MTU — рекомендуется ${rec}`), mtu,
      h("label", {}, "Подсеть клиентов"), net,
      hint("Случайная — меньше шансов совпасть с домашней сетью клиента"),
      h("label", {}, "UDP-порт — 443 или 1024-65535"), port,
      info.ipv6 ? switchRow("Клиенты — по IPv6", `адрес ${info.ipv6}; у кого в сети IPv6 нет — вход «напрямую» в карточке клиента`,
        !!f.v6, (on) => { f.v6 = on; draw(); }) : null,
      f.v6 ? null : [h("label", {}, "Домен для конфигов (необязательно)"), ep,
        hint("С доменом сервер можно перенести без перевыдачи конфигов. A-запись должна указывать сюда")],
      h("label", {}, "Имя первого клиента"), first,
    ].flat(Infinity).filter((n) => n != null));
  }
  draw();

  function args() {
    const pro = f.profile === "pro", a = [`profile=${f.profile}`, `proto=${f.proto}`, `region=${f.region}`];
    let dns = dnsSel.value === "manual" ? dnsIn.value : DNS[+dnsSel.value][1];
    const ips = dns.split(",").map((x) => x.trim()).filter(Boolean);
    if (!ips.length || !ips.every(validIp)) throw new Error("DNS: IPv4-адреса через запятую");
    dns = ips.join(", ");
    const m = mtu.value.trim() || (pro ? "1320" : "1280");
    if (!/^\d+$/.test(m) || +m < 1280 || +m > 1500) throw new Error("MTU — число 1280-1500");
    const mimicry = !pro ? f.lite : f.level === "none" ? "none" : `${mimSel.value}:${f.level}`;
    a.push(`dns=${dns}`, `mtu=${m}`, `mimicry=${mimicry}`);
    const n = net.value.trim();
    if (n) {
      const g = n.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.\d{1,3}\/24$/);
      if (!g || g.slice(1).some((x) => +x > 255)) throw new Error("Подсеть — сеть /24, например 10.8.0.0/24");
      a.push(`net=${g[1]}.${g[2]}.${g[3]}.0/24`);
    }
    const p = port.value.trim();
    if (p) {
      if (!awgPortOk(p)) throw new Error("Порт — 443 или число 1024-65535");
      a.push(`port=${+p}`);
    }
    const e = ep.value.trim().toLowerCase();
    if (f.v6 && info.ipv6) a.push("endpoint=ipv6");
    else if (e) {
      if (!DOMAIN_RE.test(e)) throw new Error("Домен — имя вида vpn.example.com");
      a.push(`endpoint=${e}`);
    }
    const c = first.value.trim();
    if (c) {
      if (!/^[A-Za-z0-9_-]{1,32}$/.test(c)) throw new Error("Имя клиента: латиница, цифры, _ и -, до 32");
      a.push(`client=${c}`);
    }
    return a;
  }
  const createBtn = h("button", { class: "btn-primary btn-block", onclick: (ev) => busy(ev.currentTarget, async () => {
    const a = args();
    await runJob(ctx, "Создание сервера", ["server", "create", ...a], (res) => {
      const name = res && res.client;
      return name ? [
        h("div", { class: "card" }, kv("Первый клиент", name)),
        h("button", { class: "btn-primary btn-block", onclick: () => replace(`/client/${encodeURIComponent(name)}/qr`) }, "📄 Конфиг и QR"),
        confBtns(name, false),
      ] : null;
    // Не вышло — «Назад» к той же форме с введёнными полями, а не к пустой
    }, { onBack: (ok) => (ok ? replace("/server") : showForm()) });
  }) }, "✨ Создать сервер");
  const showForm = () => { ctx.put(title("✨ Создание сервера"), box, createBtn); window.scrollTo(0, 0); };
  showForm();
});

route(/^\/server\/proto$/, async (ctx) => {
  const d = (await call("server", "info")) || {};
  const cur = d.proto || "2.0", n = d.clients || 0;
  const doIt = async (target) => {
    if (!await confirmTg(`Перегенерировать параметры на AWG ${target}? Все клиенты потеряют связь до получения нового конфига.`)) return;
    await runJob(ctx, `Переход на AWG ${target}`, ["server", "proto", target], () => [
      h("button", { class: "btn-primary btn-block", onclick: (ev) => busy(ev.currentTarget, async () => {
        await deliver({ what: "export" }, "Архив всех конфигов — в чате с ботом");
      }) }, TO("📦 Все конфиги архивом в чат", "📦 Скачать все конфиги архивом")),
      h("button", { class: "btn-block", onclick: () => go("/clients") }, "👥 Клиенты"),
    ], { onBack: () => replace("/server") });
  };
  ctx.put(title("🔀 Протокол"),
    h("div", { class: "card" }, kv("Сейчас", `AWG ${cur}`), kv("Клиентов", n)),
    h("div", { class: "card small" },
      h("div", {}, "• 3.1 — быстрее, заголовки под шифром; 2.0 — для старых клиентов"),
      h("div", {}, "• 🔁 — новые параметры той же версии"),
      h("div", { class: "muted", style: "margin-top:6px" }, "Ключи, адреса, имена и сроки сохраняются. Все клиенты получают "
        + "новые конфиги и до их замены не подключатся."),
      d.proto31 ? null : h("div", { class: "warn", style: "margin-top:6px" }, "▲ Модуль не умеет 3.1 — при переходе он обновится (долго)")),
    btn(cur === "3.1" ? "🔁 Новые параметры 3.1" : "⬆️ Перейти на 3.1", () => doIt("3.1"), "btn-primary btn-block"),
    btn(cur === "2.0" ? "🔁 Новые параметры 2.0" : "⬇️ Вернуть 2.0", () => doIt("2.0"), "btn-block"),
    btn("🎛 Изменить параметры вручную", () => go("/server/params"), "btn-block"));
});

// Параметры AWG вручную: поля с текущими значениями, проверка в awg2 на лету
// (server params check), запись одним вызовом (server params set force)
const PARAM_GROUPS = [
  ["Мусорные пакеты", 3, [["Jc", "Jc", "сколько"], ["Jmin", "Jmin", "байт"], ["Jmax", "Jmax", "байт"]]],
  ["Паддинг", 4, [["S1", "S1", "запрос"], ["S2", "S2", "ответ"], ["S3", "S3", "cookie"], ["S4", "S4", "данные"]]],
  ["Заголовки", 1, [["H1", "H1", "запрос"], ["H2", "H2", "ответ"], ["H3", "H3", "cookie"], ["H4", "H4", "данные"]]],
  ["AWG 3.x", 2, [["ContentPaddingAddition", "Паддинг данных", "байт, a-b"], ["RekeyAfterTime", "RekeyAfter", "с"],
    ["RekeyTimeout", "RekeyTimeout", "с"], ["RejectAfterTime", "RejectAfter", "с"], ["KeepaliveTimeout", "Keepalive", "с"],
    ["MaxHandshakeAttempts", "MaxHandshake", "попыток"]]],
];
// Не обязаны совпадать у клиентов: случайные значения для них не ломают старые конфиги
const PARAM_FREE = ["Мусорные пакеты", "AWG 3.x"];
const PARAM_SWITCHES = [["RandomTrailers", "RandomTrailers", "хвосты случайной длины — обязаны совпадать у клиентов"],
  ["DisableCookies", "DisableCookies", "сервер не отвечает cookie под нагрузкой — только на сервере"]];

route(/^\/server\/params$/, async (ctx) => {
  const d = await call("server", "params");
  const orig = d.values || {}, cur = Object.assign({}, orig), inputs = {};
  const msgs = h("div"), applyBtn = h("button", { class: "btn-primary", disabled: true }, "✅ Применить");
  const edits = () => Object.keys(orig).filter((k) => cur[k] !== orig[k]).map((k) => `${k}=${cur[k]}`);
  let seq = 0, timer = null, last = null;
  async function check() {
    const my = ++seq;
    const r = await call("server", "params", "check", ...edits()).catch((e) => ({ errors: [e.message] }));
    if (my !== seq || !ctx.live()) return;
    last = r;
    const changed = new Set(r.changed || []);
    for (const [k, inp] of Object.entries(inputs)) inp.classList.toggle("chg", changed.has(k));
    msgs.replaceChildren(...[
      (r.errors || []).length ? h("div", { class: "card bad small" }, r.errors.map((e) => h("div", {}, "❌ " + e))) : null,
      (r.warnings || []).length ? h("div", { class: "card warn small" }, r.warnings.map((w) => h("div", {}, "▲ " + w))) : null,
    ].filter(Boolean));
    applyBtn.disabled = !changed.size || (r.errors || []).length > 0;
  }
  const recheck = () => { clearTimeout(timer); timer = setTimeout(() => busy(null, check), 350); };
  // Кубик: случайные значения от awg2 (server params gen — те же пределы, что при
  // создании сервера) — только в поля формы; применяет, как и ручную правку, «Применить»
  const roll = (keys, btn) => busy(btn, async () => {
    const v = ((await call("server", "params", "gen")) || {}).values || {};
    keys.forEach((k) => { if (inputs[k] && v[k] != null) { inputs[k].value = v[k]; cur[k] = String(v[k]); } });
    haptic(); recheck();
  });
  const groupKeys = (names) => PARAM_GROUPS.filter(([n]) => names.indexOf(n) >= 0)
    .reduce((a, [, , keys]) => a.concat(keys.map(([k]) => k)), []).filter((k) => k in orig);
  const field = ([k, label, sub]) => {
    const inp = inputs[k] = h("input", { value: orig[k] || "", autocomplete: "off", autocapitalize: "off", spellcheck: "false",
      inputmode: /^(Jc|Jmin|Jmax|S\d)$/.test(k) ? "numeric" : null, "data-key": k,
      oninput: () => { cur[k] = inp.value.replace(/\s+/g, ""); recheck(); } });
    return h("div", { class: "pf" }, h("label", {}, h("b", {}, label), " ", h("span", {}, sub)), inp);
  };
  applyBtn.onclick = () => busy(applyBtn, async (here) => {
    await check();
    const r = last || {};
    if (!here() || (r.errors || []).length || !(r.changed || []).length) return;
    const breaking = r.breaking || [];
    // Главное — сразу после списка: длинный текст в Telegram режется с середины (предупреждения)
    const text = [`Меняются: ${r.changed.join(", ")}.`,
      breaking.length ? `${breaking.join(", ")} обязаны совпадать у клиентов: все клиенты (${d.clients || 0}) потеряют связь `
        + "до получения нового конфига." : "Старые конфиги продолжат работать.",
      ...(r.warnings || []).map((w) => "▲ " + w),
      "Перед записью — авто-бэкап; не поднимется awg0 — вернутся прежние. Применить?"].join("\n");
    if (!await confirmTg(text)) return;
    const res = await callR(["server", "params", "set", "force", ...edits()]);
    const resend = !!((res.data || {}).breaking && res.data.breaking.length && d.clients);
    haptic(); toast("✅ Параметры AWG обновлены" + (resend && !here() ? " — клиентам нужны новые конфиги" : ""), resend ? 6000 : 3000);
    if (!here()) return;
    if (resend) {
      const pick = await sheet("Клиентам нужны новые конфиги", [{ label: TO("📦 Все конфиги архивом в чат", "📦 Скачать все конфиги архивом"), value: "zip" },
        { label: "👥 К клиентам", value: "cl" }]);
      if (pick === "zip") await busy(null, () => deliver({ what: "export" }, "Архив всех конфигов — в чате с ботом"));
      if (!here()) return;
      if (pick === "cl") return go("/clients");
    }
    render();
  });
  const is3 = String(d.proto || "").startsWith("3");
  ctx.put(title("🎛 Параметры AWG", pill("AWG " + (d.proto || "?"), "accent")),
    h("div", { class: "card small muted" }, "S и H обязаны совпадать у сервера и клиентов — после их правки старые конфиги "
      + "не подключатся. Jc/Jmin/Jmax" + (is3 ? ", паддинг данных и таймеры" : "") + " — не обязаны."),
    h("div", { class: "even2 prand" },
      h("button", { title: "Jc/Jmin/Jmax" + (is3 ? ", паддинг данных, таймеры" : "") + " — старые конфиги продолжат работать",
        onclick: (ev) => roll(groupKeys(PARAM_FREE), ev.currentTarget) }, "🎲 Кроме S и H"),
      h("button", { title: "Все поля — S и H тоже: клиентам понадобятся новые конфиги",
        onclick: (ev) => roll(groupKeys(PARAM_GROUPS.map(([n]) => n)), ev.currentTarget) }, "🎲 Все поля")),
    PARAM_GROUPS.filter(([, , keys]) => keys.some(([k]) => k in orig)).map(([name, cols, keys]) => [
      // На 3.x заголовки H — всегда 1-4 (под шифром), кубик им ни к чему
      h("h2", { class: "pgh" }, name, name === "Заголовки" && is3 ? null : h("button", { class: "pdice", title: "Случайные значения",
        "aria-label": "Случайно: " + name, onclick: (ev) => roll(groupKeys([name]), ev.currentTarget) }, icon("dices"))),
      h("div", { class: "pgrid", style: `--c:${cols}` }, keys.filter(([k]) => k in orig).map(field))]),
    PARAM_SWITCHES.filter(([k]) => k in orig).map(([k, label, sub]) => switchRow(label, sub, orig[k] === "on", async (on) => {
      cur[k] = on ? "on" : "off"; recheck();
    })),
    msgs,
    h("div", { class: "bar" }, h("button", { onclick: () => render() }, "↩️ Сбросить"), applyBtn));
});

route(/^\/server\/endpoint$/, async (ctx) => {
  const d = (await call("server", "info")) || {};
  let all = true;
  const dom = h("input", { value: d.domain || "", placeholder: "vpn.example.com", autocapitalize: "off", autocomplete: "off" });
  const save = (b, value) => quick(b, "Endpoint изменён", ["server", "endpoint", value, ...(all ? [] : ["keep"])], () => back());
  ctx.put(title("🌍 Endpoint"),
    h("div", { class: "card" }, kv("В конфигах", d.endpoint || ""),
      h("div", { class: "muted small" }, d.domain ? "Домен задан — сервер можно переносить без перевыдачи конфигов."
        : "Сейчас IP. С доменом переезд сервера не требует новых конфигов.")),
    h("label", {}, "Домен — A-запись должна указывать на этот сервер"), dom,
    switchRow("Переписать в выданных конфигах", "иначе — только для новых клиентов", all, (on) => { all = on; }),
    btn("💾 Сохранить домен", (b) => {
      const v = dom.value.trim().toLowerCase();
      if (!DOMAIN_RE.test(v)) return fail(new Error("Нужно имя вида vpn.example.com"));
      return save(b, v);
    }, "btn-primary btn-block"),
    d.domain ? btn("🔢 Вернуть публичный IP", (b) => save(b, "ip"), "btn-block") : null,
    h("div", { class: "muted small", style: "margin:8px 4px" }, "Клиентам через другой сервер (каскад) — ",
      linkTo("📍 Точки входа", "/server/entries"), ": у них в конфиге адрес входа, смена Endpoint их не трогает."));
});

// Выдать вход выбранным клиентам: отметка, «Все», затем конфиги архивом
route(/^\/server\/entries\/([^/]+)\/clients$/, async (ctx, key) => {
  const ename = key === "-" ? "" : key;
  const [ents] = await Promise.all([call("entry", "list"), loadClients()]);
  const e = (ents || []).find((r) => r.name === ename);
  const label = ename || "Напрямую";
  if (!e) return ctx.put(title("📍 " + label), h("div", { class: "card empty" }, "Такой точки входа уже нет"));
  if (!entryUsable(e)) {
    return ctx.put(title("📍 " + label), h("div", { class: "card" }, h("b", {}, "🔒 Вход не прошёл проверку"),
      h("div", { class: "muted small", style: "margin-top:6px" }, ENTRY_LOCKED)),
    btn("🩺 Проверить", (b) => quick(b, "Вход работает", ["entry", "check", e.name]), "btn-primary btn-block"));
  }
  const rows = sortRows((S.clients.rows || []).filter((c) => c.name && !c.amnezia), "name");
  const sel = new Set();
  const list = h("div"), bar = h("div", { class: "bar" });
  function draw() {
    list.replaceChildren(...rows.map((c) => ecard({ cls: sel.has(c.name) ? "sel" : "", name: c.name, attrs: { "data-name": c.name },
      onopen: () => { sel.has(c.name) ? sel.delete(c.name) : sel.add(c.name); draw(); },
      right: h("div", { class: "check" + (sel.has(c.name) ? " on" : "") }, sel.has(c.name) ? icon("check") : null),
      meta: [(c.entry || "") === ename ? tag("уже здесь", "accent", "map-pin") : tag(c.entry ? "вход " + c.entry : "напрямую")],
      lines: [c.ip] })));
    bar.replaceChildren(
      h("button", { onclick: () => { const all = rows.every((c) => sel.has(c.name));
        rows.forEach((c) => (all ? sel.delete(c.name) : sel.add(c.name))); draw(); } }, "Все"),
      h("button", { class: "btn-primary", disabled: !sel.size || null, onclick: (ev) => give(ev.currentTarget) },
        icon("map-pin"), `Выдать ${sel.size || ""}`));
  }
  async function give(b) {
    const picked = rows.filter((c) => sel.has(c.name)).map((c) => c.name);
    if (!picked.length || !await confirmTg(`Вход «${label}» — клиентам: ${picked.length}. Endpoint в их конфигах станет ${e.addr}; `
      + "в старых конфигах прежний адрес — клиентам нужны новые.")) return;
    await busy(b, async () => {
      const r = await callR(["entry", "clients", e.name || "direct", picked.join(",")], { timeout: 300 });
      const done = Array.isArray(r.data) ? r.data : picked;
      haptic(); S.clients = null;
      ctx.put(title("📍 " + label),
        h("div", { class: "card" }, h("b", {}, `✅ Вход «${label}»: ${done.length}`),
          h("div", { class: "muted small", style: "margin-top:6px" }, done.join(", ")),
          kv("Endpoint", h("span", { class: "mono" }, e.addr))),
        hint("В старых конфигах прежний адрес — отправь клиентам новые конфиги или QR."),
        h("button", { class: "btn-primary btn-block", onclick: (ev) => busy(ev.currentTarget,
          () => deliver({ what: "zip", names: done }, "Архив конфигов — в чате с ботом")) },
        TO("📦 Конфиги архивом в чат", "📦 Скачать конфиги архивом")),
        h("button", { class: "btn-block", onclick: () => replace("/server/entries") }, "📍 К точкам входа"));
    });
  }
  ctx.put(title("📍 " + label),
    hint(`Отметь клиентов: им выдаётся ${e.name ? "адрес входа" : "адрес сервера"} ${e.addr}, затем — новые конфиги и QR.`),
    rows.length ? list : h("div", { class: "card empty" }, "Клиентов нет"), rows.length ? bar : null);
  draw();
});

route(/^\/server\/entries\/([^/]+)$/, async (ctx, name) => {
  const e = ((await call("entry", "list")) || []).find((r) => r.name === name);
  if (!e) return ctx.put(title("📍 " + name), h("div", { class: "card empty" }, "Такой точки входа уже нет"));
  const addr = h("input", { value: e.addr, placeholder: "203.0.113.5:443", autocapitalize: "off", autocomplete: "off", inputmode: "url" });
  ctx.put(title("📍 " + name),
    h("div", { class: "card" }, kv("Адрес", h("span", { class: "mono" }, e.addr)), kv("Клиентов", String(e.clients || 0))),
    h("label", {}, "Новый адрес: хост:порт, проброшенный на этот сервер"), addr,
    btn("💾 Сохранить", (b) => {
      const a = addr.value.replace(/\s/g, "");
      if (!ENTRY_ADDR_RE.test(a)) return fail(new Error("Нужен хост:порт, например 203.0.113.5:443"));
      return quick(b, "Адрес изменён", ["entry", "set", name, a], () => back());
    }, "btn-primary btn-block"),
    e.clients ? hint(`Endpoint перепишется в конфигах ${e.clients} клиентов — им нужен новый конфиг или QR.`) : null);
});

// Точки входа (каскад): клиент подключается через сервер-вход — любой сервер,
// где UDP-порт проброшен на этот. Первая строка списка — «напрямую» (имя пустое)
const ENTRY_ADDR_RE = /^(\[[0-9a-f:.]+\]|[a-z0-9.-]+):\d{1,5}$/i;
// Выдавать вход клиентам можно, если проверка прошла или проверить нельзя;
// не прошёл или не проверялся — кнопки выдачи заперты (awg2 и сам проверит)
const entryUsable = (e) => !e.name || e.check === "ok" || e.check === "unknown";
const ENTRY_LOCKED = "Вход не прошёл проверку: через него пакеты не доходят до сервера. Проверь проброс на сервере-входе и нажми «Проверить».";
function entryStatus(e) {
  if (!e.name) return null;
  const ago = Math.floor(Date.now() / 1000) - (e.checked || 0);
  const when = !e.checked ? "" : ago < 3600 ? ` · ${Math.floor(ago / 60)} мин назад` : ago < 172800 ? ` · ${Math.floor(ago / 3600)} ч назад` : "";
  return { ok: ["работает" + when, "ok"], fail: ["пакеты не доходят" + when, "bad"], unknown: ["проверить нельзя", "warn"] }[e.check]
    || ["не проверялся", "warn"];
}
// Кнопка выдачи входа: заперта — серая, по нажатию объясняет почему
function entryAct(e, ic, label, fn) {
  if (entryUsable(e)) return act(ic, label, fn);
  const b = act("lock", label, () => fail(new Error(ENTRY_LOCKED)));
  b.classList.add("locked");
  b.title = ENTRY_LOCKED;
  return b;
}
route(/^\/server\/entries$/, async (ctx) => {
  const [list, info] = await Promise.all([call("entry", "list"), call("server", "info").catch(() => ({}))]);
  const rows = list || [];
  // IPv6 этого сервера — входом в одно нажатие, если его ещё нет
  const v6 = (info && info.ipv6) || "";
  const v6New = !!v6 && !rows.some((e) => String(e.addr || "").startsWith(`[${v6}]`));
  const name = h("input", { placeholder: "Каскад NL", maxlength: 24, autocomplete: "off" });
  const addr = h("input", { placeholder: "203.0.113.5:443", autocapitalize: "off", autocomplete: "off", inputmode: "url" });
  const label = (e) => e.name || "Напрямую";
  const arg = (e) => e.name || "direct";
  const card = (e) => {
    const st = entryStatus(e);
    return ecard({ state: !entryUsable(e) ? "bad" : e.clients ? "on" : "", name: label(e), attrs: { "data-name": e.name },
    right: e.default ? pill("для новых", "ok") : null,
    meta: [tag("клиентов " + (e.clients || 0), "", "users"), st ? tag(st[0], st[1], entryUsable(e) ? "circle-check" : "lock") : null],
    lines: [h("span", { class: "mono" }, e.addr || ""), e.name ? null : "этот сервер: IP или домен из «Endpoint»",
      entryUsable(e) ? null : "🔒 Выдать клиентам нельзя, пока вход не пройдёт проверку"],
    acts: [
      e.name ? act("stethoscope", "Проверить", (b) => quick(b, "Вход работает", ["entry", "check", e.name])) : null,
      e.name ? act("pencil", "Адрес", () => go("/server/entries/" + encodeURIComponent(e.name))) : null,
      entryAct(e, "list-checks", "Выбрать", () => go(`/server/entries/${e.name ? encodeURIComponent(e.name) : "-"}/clients`)),
      e.default ? null : entryAct(e, "user-plus", "Для новых", (b) => quick(b, `Новые клиенты — ${e.name ? "через «" + e.name + "»" : "напрямую"}`,
        ["entry", "default", arg(e)])),
      entryAct(e, "users", "Всех сюда", (b) => quickAsk(b, `Перевести всех клиентов на «${label(e)}»? Endpoint перепишется во всех конфигах `
        + `на ${e.addr} — каждому клиенту нужен новый конфиг или QR.`, "Клиенты переведены", ["entry", "all", arg(e)])),
      e.name ? act("trash-2", "Удалить", (b) => quickAsk(b, `Удалить точку входа «${e.name}»?`
        + (e.clients ? ` Её клиенты (${e.clients}) перейдут на «напрямую» — им нужен новый конфиг.` : ""),
      "Точка входа удалена", ["entry", "del", e.name]), "bad") : null].filter(Boolean) });
  };
  ctx.put(title("📍 Точки входа"),
    hint("Клиент подключается через сервер-вход — любой сервер, где UDP-порт проброшен на этот (каскад Тулзы, iptables, "
      + "nginx stream). В конфиге и QR такого клиента Endpoint — адрес входа, остальное как у всех. Вход клиенту — в его "
      + "карточке, всем новым — «Для новых»."),
    rows.map(card),
    v6New && rows.length <= 20 ? [h("div", { class: "card" }, h("b", {}, "🌐 У сервера есть IPv6"),
      h("div", { class: "muted small", style: "margin-top:6px" }, h("span", { class: "mono" }, v6),
        " — клиентов можно подключать по нему. У кого в сети IPv6 нет — оставь им «напрямую» (IPv4).")),
    btn("🌐 IPv6 этого сервера", (b) => quick(b, "IPv6 сервера добавлен", ["entry", "add-ipv6"]), "btn-block")] : null,
    rows.length <= 20 ? [h("h2", {}, "Новая точка входа"),
      h("label", {}, "Название — до 24 символов"), name,
      h("label", {}, "Адрес входа: хост:порт, проброшенный на этот сервер ([IPv6]:порт — тоже)"), addr,
      btn("➕ Добавить", (b) => {
        const n = name.value.trim().replace(/\s+/g, " ");
        const a = addr.value.replace(/\s/g, "");
        if (!n || n.length > 24 || /[|,=#]/.test(n)) return fail(new Error("Название — до 24 символов: буквы, цифры, пробел, точка, _ и -"));
        if (!ENTRY_ADDR_RE.test(a)) return fail(new Error("Нужен хост:порт, например 203.0.113.5:443"));
        return quick(b, "Точка входа добавлена", ["entry", "add", n, a]);
      }, "btn-primary btn-block")] : null);
});

route(/^\/server\/module$/, async (ctx) => {
  const r = await callR(["module", "report"]);
  const d = r.data || {};
  const upd = (v) => (v ? h("span", { class: "ok" }, " · ⬆️ есть " + v) : null);
  async function pickTag(b) {
    const tags = await busy(b, () => call("module", "tags"));
    if (!tags) return;
    const tag = await sheet("📋 Версия модуля — сверху новые", tags.map((t) => ({ label: t, value: t })));
    if (tag) await jobAsk(ctx, `Собрать и поставить модуль ${tag}?`, `Модуль ${tag}`, ["module", "update", tag, "force"]);
  }
  async function rollback(b) {
    const rows = await busy(b, () => call("module", "backups"));
    if (!rows) return;
    const path = await sheet("⏪ Копии исходников — сверху новые", rows.map((x) => ({ label: `${fmtTime(x.time)} · ${x.name}`, value: x.path })));
    if (path) await jobAsk(ctx, `Вернуть модуль из ${path.split("/").pop()}?`, "Откат модуля", ["module", "rollback", path]);
  }
  ctx.put(title("🧩 Модуль ядра"),
    d.reboot || d.secure_boot ? h("div", { class: "card warn small" }, d.reboot ? h("div", {}, "▲ " + d.reboot) : null,
      d.secure_boot ? h("div", {}, "▲ Secure Boot включён — неподписанный модуль ядро не загрузит") : null) : null,
    h("div", { class: "card" },
      kv("Ядро", d.kernel || ""),
      kv("Установлены", (d.kernels || []).join(", ") || "—"),
      kv("Модуль", h("span", {}, d.module || "не установлен", " ", d.loaded ? h("span", { class: "ok" }, "● загружен")
        : h("span", { class: "bad" }, "● не загружен"), upd(d.module_update))),
      kv("tools", h("span", {}, d.tools || "не установлены", upd(d.tools_update)))),
    h("div", { class: "actions" },
      btn("⬆️ Модуль", () => jobAsk(ctx, "Собрать и поставить последнюю версию модуля? Туннели лягут на несколько секунд "
        + "при перезагрузке модуля.", "Обновление модуля", ["module", "update"]), d.module_update ? "btn-primary" : null),
      btn("⬆️ Tools", () => runJob(ctx, "Обновление amneziawg-tools", ["module", "tools"]), d.tools_update ? "btn-primary" : null),
      btn("📋 Версия модуля", pickTag),
      btn("🔁 Перезагрузить", () => jobAsk(ctx, "Перезагрузить модуль? Туннели лягут на несколько секунд, клиенты "
        + "переподключатся сами.", "Перезагрузка модуля", ["module", "reload"])),
      btn("🧱 Под все ядра", () => jobAsk(ctx, "Собрать модуль под все установленные ядра? Несколько минут: заголовки ядер и сборка DKMS.",
        "Сборка модуля под все ядра", ["module", "rebuild"])),
      d.backups ? btn("⏪ Откат", rollback) : null,
      btn("🔎 Проверить", (b) => quick(b, "Версии проверены", ["module", "check"])),
      btn("📜 Журнал сборки", () => go("/log/module"))),
    hint("«Модуль» и «Tools» — до последней версии · «Перезагрузить» — модуль без ребута · «Под все ядра» — собрать под все установленные"),
    h("details", { class: "card" }, h("summary", {}, "Полный отчёт"), h("pre", {}, plainLog(r.log))));
});

// ── Туннели и DNS ─────────────────────────────────────────
const STATE_WORD = { up: "включён", off: "выключен", none: "не настроен" };
const TUNNELS = [["warp", "☁️", "WARP", "Cloudflare"], ["xray", "🛰", "Xray", "VLESS, VMess, Trojan, SS"],
  ["tun2socks", "🧦", "tun2socks", "внешний SOCKS5"], ["exits", "🚪", "Exit-ноды WG", "другие AWG/WG-серверы"]];
const tunnelDown = (t) => `Выключить ${t}? Клиенты, идущие через него, пойдут напрямую через сервер; настройки сохранятся.`;
// Туннели в стиле «Карточки»: вкладки «Туннели», «Exit-ноды», «Xray» со счётчиками,
// панель 2×2, сводка и карточка на каждый туннель, exit-ноду и выход Xray
const TUN_NAME = { warp: "WARP", xray: "Xray", tun2socks: "tun2socks", exits: "Exit-ноды WG" };
const TUN_SHORT = { warp: "WARP", xray: "Xray", tun2socks: "tun2socks", exits: "Exit-ноды" };
const TUN_DOWN = { warp: ["warp", "down"], xray: ["xray", "down"], tun2socks: ["t2s", "down"], exits: ["exits", "down"] };
const TUN_DEL = {
  warp: ["Удалить WARP: аккаунт, профиль, службы?", "WARP удалён", ["warp", "remove"]],
  xray: ["Удалить Xray: бинарь, конфиг с выходами, службы?", "Xray удалён", ["xray", "remove"]],
  tun2socks: ["Удалить tun2socks (служба, бинарь, адрес прокси)?", "tun2socks удалён", ["t2s", "remove"]] };
const TTABS = ["tun", "nodes", "xray"];
async function tunnelsCards(ctx) {
  const d = (await call("tunnels", "status")) || {};
  const has = (k) => !!d[k] && d[k] !== "none", soft = (p) => p.catch(() => null);
  const [wr, xr, tr, er] = await Promise.all([
    has("warp") ? soft(callR(["warp", "status"])) : null, has("xray") ? soft(callR(["xray", "status"])) : null,
    has("tun2socks") ? soft(call("t2s", "status")) : null, has("exits") ? soft(callR(["exits", "status"])) : null]);
  const W = (wr && wr.data) || {}, X = (xr && xr.data) || {}, T = tr || {}, E = (er && er.data) || {};
  const nodes = E.nodes || [], outs = X.outs || [], ifs = {};
  (d.ifs || []).forEach((i) => { ifs[i.iface] = i; });
  const keys = TUNNELS.map(([k]) => k), active = keys.filter((k) => d[k] === "up"), configured = keys.filter(has).length;
  const exitsUp = d.exits === "up", upN = nodes.filter((n) => n.up).length;
  let tab = pref("ttab", "tun"), view = kviewOf("tview"), q = "";
  if (TTABS.indexOf(tab) < 0) tab = "tun";

  // Включить: работает другой туннель — спросить и сначала выключить его (одновременно — только один)
  async function turnOn(k, b, start) {
    const other = active.filter((x) => x !== k);
    if (other.length) {
      if (!await confirmTg(`Сейчас работает ${other.map((x) => TUN_NAME[x]).join(", ")}, а одновременно — только один туннель. `
        + `Выключить и включить ${TUN_NAME[k]}?`)) return;
      if (!await busy(b, async () => { for (const x of other) await callR(TUN_DOWN[x]); return true; })) return;
    }
    await start(b);
  }
  const turnOff = (k, b) => quickAsk(b, tunnelDown(TUN_NAME[k]), TUN_NAME[k] + " выключен", TUN_DOWN[k]);
  const START = {
    warp: () => runJob(ctx, "Включение WARP", ["warp", "up"]),
    xray: () => runJob(ctx, "Включение Xray", ["xray", "up"]),
    tun2socks: () => runJob(ctx, "Включение tun2socks", ["t2s", "up"]),
    exits: (b) => busy(b, async (here) => {
      const res = await callR(["exits", "up", E.mode === "peers" ? "peers" : "all"]);
      haptic(); toast("✅ " + outcome(res.log, "Exit-ноды включены"), 3500); if (here()) render();
    }),
  };
  const trafficKv = (rx, tx) => (view === "grid" ? [["Принято с запуска", "↓ " + fmtBytes(rx)], ["Отдано с запуска", "↑ " + fmtBytes(tx)]] : []);

  // Карточка туннеля: состояние, переключатель, что внутри, трафик интерфейса
  function engine(k) {
    // Включён, но лежит (сторож пробует вернуть) — переключатель включён: его можно выключить
    const down = d[k] !== "up" && !!d[k + "_failed"];
    const on = d[k] === "up" || down, conf = has(k), lock = on ? "Сначала выключи туннель" : null;
    let iface, chips = [], kv = [], rx = 0, tx = 0, install, clients = null, canOn = conf, why = null;
    if (k === "warp") {
      iface = W.iface || "warp0";
      chips = [kchip("Cloudflare", "", "cloud"), conf ? kchip(W.backend || "wg") : null, W.health ? kchip("health-check", "ok") : null,
        W.failed || down ? kchip("сбой", "bad") : null];
      kv = [["Сервер", masked(W.endpoint || "")], W.backend === "usque" ? ["Протокол", "MASQUE (HTTP/3)"] : ["Рукопожатие", on ? agoText(W.hs) : "—"]];
      rx = W.rx || 0; tx = W.tx || 0;
      install = () => runJob(ctx, "Установка WARP", ["warp", "install"]);
      clients = "/tunnels/warp/clients";
    } else if (k === "xray") {
      const own = (X.clients || []).length, i = ifs.xray0 || {};
      iface = "xray0";
      chips = [kchip(`${outs.length} ${plural(outs.length, "выход", "выхода", "выходов")}`, outs.length ? "acc" : ""),
        X.balancer && X.balancer !== "off" ? kchip(X.balancer, "", "scale") : null, X.ru ? kchip("РФ напрямую") : null,
        X.fail ? kchip(X.fail === "down" ? "не запущен" : "трафик не идёт", "bad") : null];
      kv = [["По умолчанию", X.main || "—"], ["Свой выход", own ? `у ${own} ${plural(own, "клиента", "клиентов", "клиентов")}` : "ни у кого"]];
      rx = i.rx || 0; tx = i.tx || 0;
      install = () => runJob(ctx, "Установка Xray", ["xray", "install"]);
      clients = "/tunnels/xray/clients";
      canOn = conf && outs.length > 0; why = conf && !outs.length ? "Сначала добавь выход" : null;
    } else if (k === "tun2socks") {
      const i = ifs.tun0 || {};
      iface = "tun0";
      chips = [kchip("SOCKS5", "", "waypoints")];
      kv = [["Прокси", masked(T.proxy || "")]];
      rx = i.rx || 0; tx = i.tx || 0;
      install = () => go("/tunnels/tun2socks");
      clients = "/tunnels/tun2socks/clients";
      canOn = conf && !!T.proxy; why = conf && !T.proxy ? "Сначала укажи прокси" : null;
    } else {
      iface = "awg-exit-*";
      chips = [kchip(`${nodes.length} ${plural(nodes.length, "нода", "ноды", "нод")}`, nodes.length ? "acc" : ""),
        nodes.length ? kchip(E.mode === "peers" ? "выбранные клиенты" : "все клиенты", "", "users") : null,
        E.balancer === "ecmp" ? kchip("ECMP", "", "scale") : E.single ? kchip("нода " + E.single) : null];
      kv = [["Поднято", `${upN} из ${nodes.length}`], ["Кого ведёт", E.mode === "peers" ? "выбранных" : "всех"]];
      nodes.forEach((n) => { rx += n.rx || 0; tx += n.tx || 0; });
      install = () => go("/tunnels/exits/add");
      clients = "/tunnels/exits";
      canOn = nodes.length > 0; why = !nodes.length ? "Сначала добавь ноду" : null;
    }
    const open = () => go("/tunnels/" + k);
    const state = down || (k === "xray" && X.fail) || (W.failed && k === "warp") ? "bad" : on ? "on" : !conf ? "none" : "";
    const del = TUN_DEL[k];
    return kcard({ view, state, name: TUN_NAME[k], iface, chips, attrs: { "data-name": TUN_NAME[k], "data-tunnel": k }, onopen: open,
      right: [on && del ? klock("Работает — удалить можно после выключения") : null,
        conf || k === "exits" ? kswitch(on, (on ? "Выключить " : "Включить ") + TUN_NAME[k],
          (b) => (on ? turnOff(k, b) : turnOn(k, b, START[k])), !on && !canOn ? why || "Не настроен" : null) : null,
        kgear("Настройки " + TUN_NAME[k], open)],
      kv: conf ? kv.concat(trafficKv(rx, tx)) : [], extra: conf ? kTraffic(rx, tx) : null,
      acts: !conf && k !== "exits" ? [kact(k === "tun2socks" ? "settings" : "package", k === "tun2socks" ? "Настроить" : "Установить", install, "pri"),
        kact("info", "Подробнее", open)]
        : [kact("square-pen", "Настроить", open),
          clients ? kact("users", "Клиенты", () => go(clients)) : kact("file-text", "Журнал", () => go("/log/tun2socks")),
          del ? kact("trash-2", "Удалить", (b) => quickAsk(b, ...del), "bad", lock)
            : kact("plus", "Нода", () => go("/tunnels/exits/add"))] });
  }
  const nodeCard = (n) => kcard({ view, state: n.health === "down" ? "bad" : n.up ? "on" : exitsUp ? "bad" : "", name: n.name, iface: "awg-exit-" + n.name,
    attrs: { "data-name": "node-" + n.name }, onopen: () => go("/tunnels/exits"),
    chips: [kchip(n.proto === "awg" ? "AWG" : "WG", n.proto === "awg" ? "acc" : ""),
      E.balancer === "ecmp" ? kchip("ECMP", "", "scale") : E.single === n.name ? kchip("основная", "ok") : null,
      n.health === "down" ? kchip("не отвечает", "bad") : n.up ? null : kchip(exitsUp ? "лежит" : "выключена", exitsUp ? "bad" : "")],
    kv: [["Сервер", masked(n.endpoint || "")], ["Рукопожатие", n.up ? agoText(n.hs) : "—"]].concat(trafficKv(n.rx || 0, n.tx || 0)),
    extra: kTraffic(n.rx || 0, n.tx || 0),
    acts: [kact("users", "Клиенты", () => go("/tunnels/exits")), kact("file-text", "Журнал", () => go("/log/exits")),
      kact("trash-2", "Удалить", (b) => quickAsk(b, `Удалить ноду ${n.name}? Её клиенты перейдут на общий выход.`,
        `Нода ${n.name} удалена`, ["exits", "del", n.name]), "bad")] });
  const ownOut = (t) => (X.clients || []).filter((c) => c.out === t).length;
  function outCard(o) {
    const main = X.main === o.tag, bal = !!X.balancer && X.balancer !== "off", own = ownOut(o.tag);
    const last = main && d.xray === "up" && outs.length === 1 ? "Единственный выход работающего Xray — сначала выключи Xray" : null;
    return kcard({ view, state: d.xray === "up" && (main || bal || own) ? "on" : "", name: o.tag, iface: "xray0 · " + o.proto,
      attrs: { "data-name": "xo-" + o.tag }, onopen: () => go("/tunnels/xray"),
      chips: [kchip(String(o.proto).toUpperCase(), "acc"), o.sec && o.sec !== "none" ? kchip(String(o.sec).toUpperCase()) : null,
        o.net ? kchip(String(o.net).toUpperCase()) : null, main ? kchip("по умолчанию", "ok") : null],
      right: last ? [klock(last)] : null,
      kv: [["Сервер", masked(o.host ? o.host + (o.port ? ":" + o.port : "") : "")],
        ["Свой выход", own ? `у ${own} ${plural(own, "клиента", "клиентов", "клиентов")}` : "ни у кого"]],
      acts: [main ? kact("circle-check", "Основной", () => {}, null, "Уже выход по умолчанию")
        : kact("circle-check", "Основным", (b) => quick(b, "Выход по умолчанию: " + o.tag, ["xray", "main", o.tag])),
      kact("users", "Клиенты", () => go("/tunnels/xray/clients")),
      kact("trash-2", "Удалить", (b) => quickAsk(b, `Удалить выход ${o.tag}?`, "Выход удалён", ["xray", "del", o.tag]), "bad", last)] });
  }
  // Каскад портов и шифрованный DNS — коротко, под туннелями
  const extraCards = () => [
    kcard({ view: "list", state: d.cascade ? "on" : "none", name: "Каскад портов", iface: "порт → другой сервер",
      attrs: { "data-name": "Каскад портов" }, onopen: () => go("/tunnels/cascade"),
      chips: [kchip(d.cascade ? `правил: ${d.cascade}` : "правил нет", d.cascade ? "acc" : "", "shuffle")],
      right: [kgear("Каскад портов", () => go("/tunnels/cascade"))] }),
    kcard({ view: "list", state: d.dns === "up" ? "on" : d.dns === "off" ? "warn" : "none", name: "Шифрованный DNS", iface: "dnscrypt-proxy",
      attrs: { "data-name": "Шифрованный DNS" }, onopen: () => go("/tunnels/dns"),
      chips: [kchip("DoH", "", "lock-keyhole"), kchip(STATE_WORD[d.dns] || "—", d.dns === "up" ? "ok" : d.dns === "off" ? "warn" : "")],
      right: [kgear("Шифрованный DNS", () => go("/tunnels/dns"))] }),
    kcard({ view: "list", state: d.rudirect ? "on" : "none", name: "РФ напрямую", iface: "сайты России мимо туннеля",
      attrs: { "data-name": "РФ напрямую" }, onopen: () => go("/tunnels/rudirect"),
      chips: [kchip(d.rudirect ? "включено" : "выключено", d.rudirect ? "ok" : "", "map-pin")],
      right: [kgear("РФ напрямую", () => go("/tunnels/rudirect"))] }),
    kcard({ view: "list", state: d.held ? "bad" : d.fail_block ? "on" : "none", name: "Если туннель упал", iface: "напрямую или блокировать",
      attrs: { "data-name": "Если туннель упал" }, onopen: () => go("/tunnels/fail"),
      chips: [kchip(d.held ? "удерживает: " + d.held : d.fail_block ? "где-то «блокировать»" : "напрямую",
        d.held ? "bad" : d.fail_block ? "acc" : "", d.fail_block ? "shield" : "shield-off")],
      right: [kgear("Если туннель упал", () => go("/tunnels/fail"))] })];

  async function add() {
    if (tab === "nodes") return go("/tunnels/exits/add");
    if (tab === "xray") return has("xray") ? go("/tunnels/xray/add") : runJob(ctx, "Установка Xray", ["xray", "install"]);
    const v = await sheet("Добавить", [
      { label: "🚪 Exit-нода WG — другой AWG/WG-сервер", value: "/tunnels/exits/add" },
      has("xray") ? { label: "🛰 Выход Xray — ссылкой", value: "/tunnels/xray/add" } : { label: "🛰 Установить Xray", value: "xray" },
      has("warp") ? null : { label: "☁️ Установить WARP", value: "warp" },
      has("tun2socks") ? null : { label: "🧦 tun2socks — внешний SOCKS5", value: "/tunnels/tun2socks" }].filter(Boolean));
    if (v === "xray") runJob(ctx, "Установка Xray", ["xray", "install"]);
    else if (v === "warp") runJob(ctx, "Установка WARP", ["warp", "install"]);
    else if (v) go(v);
  }
  const panic = (b) => quickAsk(b, "Выключить все туннели (WARP, Xray, tun2socks, exit-ноды)? Клиенты пойдут напрямую через сервер, "
    + "настройки сохранятся.", "Туннели выключены", ["tunnels", "panic"]);

  const total = (o) => (o.rx || 0) + (o.tx || 0);
  const flows = [["WARP", W], ["Xray", ifs.xray0 || {}], ["tun2socks", ifs.tun0 || {}]].concat(nodes.map((n) => ["нода " + n.name, n]));
  const sumRx = flows.reduce((a, f) => a + (f[1].rx || 0), 0), sumTx = flows.reduce((a, f) => a + (f[1].tx || 0), 0);
  const lead = flows.filter((f) => total(f[1]) > 0).sort((a, b) => total(b[1]) - total(a[1]))[0];

  const tabsBox = h("div"), lineBox = h("div"), segBox = h("div"), listBox = h("div");
  const search = h("input", { type: "search", placeholder: "Поиск", "aria-label": "Поиск", autocomplete: "off",
    oninput: () => { q = search.value.trim().toLowerCase(); drawList(); } });
  const addBtn = h("button", { class: "btn-primary", onclick: add }, icon("plus"), "Добавить");
  function drawList() {
    // Карточка — [текст для поиска, построитель]: ищем по имени, интерфейсу, протоколу, адресу
    const rank = (k) => (d[k] === "up" ? 0 : has(k) || (k === "exits" && nodes.length) ? 1 : 2);
    const items = tab === "tun" ? keys.slice().sort((a, b) => rank(a) - rank(b)).map((k) => [`${TUN_NAME[k]} ${k}`, () => engine(k), rank(k)])
      : tab === "nodes" ? nodes.map((n) => [`${n.name} awg-exit-${n.name} ${n.proto} ${n.endpoint || ""}`, () => nodeCard(n)])
        : outs.map((o) => [`${o.tag} ${o.proto} ${o.sec} ${o.net} ${o.host}`, () => outCard(o)]);
    const vis = items.filter(([t]) => !q || t.toLowerCase().indexOf(q) >= 0);
    const empty = (text, btn) => h("div", { class: "kempty" }, h("div", {}, text), btn || null);
    let cards = vis.map((it) => it[1]());
    // Высокие карточки (строки, трафик) — на две строки сетки, низкие заполняют
    // место рядом с ними; осталась одна пустая клетка — последняя низкая во всю
    // ширину двух колонок. В строчном виде карточки одной высоты — не нужно.
    const tall = (c) => !!c.querySelector(".kc-kv, .kc-tr");
    const mas = tab === "tun" && view !== "list" && cards.some(tall) && !cards.every(tall);
    if (mas) {
      cards = cards.filter(tall).concat(cards.filter((c) => !tall(c)));
      cards.forEach((c) => { if (tall(c)) c.classList.add("ktall"); });
      const dims = cards.map((c) => [1, tall(c) ? 2 : 1]), last = cards[cards.length - 1];
      [2, 3].forEach((n) => { if (gridHoles(dims.slice(0, -1).concat([[2, 1]]), n) < gridHoles(dims, n)) last.classList.add("kw" + n); });
    }
    listBox.replaceChildren(...[
      cards.length ? h("div", { class: "klist" + (mas ? " kmas" : "") }, cards)
        : q ? empty("Ничего не нашлось")
          : tab === "nodes" ? empty("Нод нет — клиенты могут выходить в интернет через другие AWG/WG-серверы",
            h("button", { class: "btn-primary", onclick: () => go("/tunnels/exits/add") }, icon("plus"), "Добавить ноду"))
            : !has("xray") ? empty("Xray не установлен — выходы VLESS, VMess, Trojan, Shadowsocks, Hysteria2",
              h("button", { class: "btn-primary", onclick: () => runJob(ctx, "Установка Xray", ["xray", "install"]) }, icon("package"), "Установить Xray"))
              : empty("Выходов нет — добавь ссылкой", h("button", { class: "btn-primary", onclick: () => go("/tunnels/xray/add") }, icon("plus"), "Добавить выход")),
      tab === "tun" && !q ? [h("div", { class: "ksec" }, h("h2", {}, "Ещё")), h("div", { class: "klist kpair" }, extraCards()),
        hint("Одновременно работает один туннель: включишь другой — текущий выключится.")] : null,
      tab === "xray" && outs.length > 1 && !q ? hint(X.per_client ? "Клиенту можно закрепить свой выход: Клиенты → клиент → Маршрут."
        : "Свой выход клиенту — только с inbound tun в самом Xray: обнови Xray.") : null].flat(Infinity).filter(Boolean));
  }
  function draw() {
    tabsBox.replaceChildren(ktabs([["tun", "Туннели", configured], ["nodes", "Exit-ноды", nodes.length], ["xray", "Xray", outs.length]], tab,
      (k) => { tab = k; setPref("ttab", k); draw(); }));
    lineBox.replaceChildren(kline(tab === "tun" ? `${configured} из ${keys.length} настроено · ${active.length ? "работает " + active.map((k) => TUN_SHORT[k]).join(", ") : "все напрямую"}`
      : tab === "nodes" ? `${nodes.length} ${plural(nodes.length, "нода", "ноды", "нод")} · поднято ${upN}`
        : `${outs.length} ${plural(outs.length, "выход", "выхода", "выходов")}` + (X.balancer && X.balancer !== "off" ? ` · балансировщик ${X.balancer}` : "")));
    segBox.replaceChildren(segBar(KVIEWS, view, (v) => { view = v; setPref("tview", v); draw(); }));
    addBtn.lastChild.textContent = tab === "nodes" ? "Нода" : tab === "xray" ? (has("xray") ? "Выход" : "Установить") : "Добавить";
    drawList();
  }
  ctx.put(khead("Туннели"), tabsBox, lineBox,
    h("div", { class: "ktools" }, h("div", { class: "search" }, icon("search"), search), segBox,
      h("button", { class: "btn-danger", disabled: active.length ? null : true, title: active.length ? null : "Все и так напрямую", onclick: (ev) => panic(ev.currentTarget) },
        icon("siren"), "Всё напрямую"), addBtn),
    kstats([
      [active.length ? active.map((k) => TUN_SHORT[k]).join(", ") : "напрямую", "Выход клиентов", "один туннель за раз"],
      [`${configured}/${keys.length}`, "Настроено", `каскад ${d.cascade || 0} · DNS ${{ up: "вкл", off: "выкл" }[d.dns] || "нет"}`],
      [fmtBytes(sumRx + sumTx), "Обмен с запуска", rxtx(sumRx, sumTx)],
      [lead ? lead[0] : "—", "Лидер", lead ? fmtBytes(total(lead[1])) : "трафика нет"]]),
    listBox);
  draw();
}
route(/^\/tunnels$/, (ctx) => tunnelsCards(ctx));

// Кто из клиентов идёт через туннель (WARP, Xray, tun2socks)
route(/^\/tunnels\/(warp|xray|tun2socks)\/clients$/, async (ctx, kind) => {
  const t = { warp: "WARP", xray: "Xray", tun2socks: "tun2socks" }[kind] || kind;
  const rows = (await call("tunnels", "clients", kind)) || [];
  const list = h("div", { class: "card list" });
  // Строка на время запроса не нажимается (двойной тап — один запрос), итог —
  // то, что отправили, а не «наоборот от того, что было»
  const flip = (c, row) => {
    if (c.busy) return;
    const next = !c.on;
    c.busy = true; row.classList.add("reloading");
    busy(null, async () => {
      await call("tunnels", "client", kind, c.name, next ? "on" : "off");
      c.on = next; haptic();
    }).then(() => { c.busy = false; draw(); });
  };
  const draw = () => list.replaceChildren(...(rows.length ? rows.map((c) => {
    const row = h("div", { class: "item" + (c.busy ? " reloading" : ""), "data-name": c.name, onclick: () => flip(c, row) },
      h("div", { class: "main" }, h("div", { class: "title" }, c.name), h("div", { class: "sub" }, `${c.ip} · ${c.on ? "через " + t : "напрямую"}`)),
      h("div", { class: "switch" + (c.on ? " on" : "") }));
    return row;
  }) : [h("div", { class: "empty" }, "Клиентов нет")]));
  draw();
  ctx.put(title(`👥 Клиенты в ${t}`), hint(`Включено — клиент выходит через ${t}, выключено — напрямую через сервер.`), list,
    rows.length ? h("div", { class: "bar" },
      btn("✅ Все через " + t, (b) => quick(b, "Все через " + t, ["tunnels", "client", kind, "all"])),
      btn("➖ Все напрямую", (b) => quick(b, "Все напрямую", ["tunnels", "client", kind, "none"]))) : null);
});

// WARP
route(/^\/tunnels\/warp$/, async (ctx) => {
  const r = await callR(["warp", "status"]);
  const d = r.data || {}, wg = d.backend === "wg", conf = d.configured;
  async function backend(b) {
    const opts = [["wg", "wg — WireGuard ядра, быстрее", d.wg_possible], ["usque", "usque — MASQUE (HTTP/3), когда WireGuard к Cloudflare режут", d.usque_possible]]
      .filter(([v, , ok]) => v !== d.backend && ok).map(([v, label]) => ({ label, value: v }));
    if (!opts.length) return toast("Другой бэкенд здесь недоступен");
    const v = await sheet(`🔀 Бэкенд WARP — сейчас ${d.backend || "?"}`, opts);
    if (v) await runJob(ctx, `WARP: бэкенд ${v}`, ["warp", "backend", v]);
  }
  ctx.put(title("☁️ WARP"), logCard(r.log),
    conf ? switchRow("🩺 Health-check", "WARP не отвечает — клиенты напрямую, а WARP он вернёт сам", d.health,
      async (on, here) => { await call("warp", "health", on ? "on" : "off"); if (!on && d.autopilot && here()) render(); }) : null,
    // Автопилот живёт в health-check: включение тянет его за собой, выключение health-check гасит автопилот
    wg && conf ? h("div", { "data-name": "warp-autopilot" }, switchRow("🛩 Автопилот",
      "WARP замолчал — клиенты напрямую, а он ищет другой узел" + (d.country ? ` в стране ${countryName(d.country)}` : "")
        + " и возвращает WARP. Включает и health-check", d.autopilot,
      async (on, here) => { await call("warp", "autopilot", on ? "on" : "off"); if (on && !d.health && here()) render(); })) : null,
    h("div", { class: "actions" },
      conf && !d.up ? btn("▶️ Включить", () => runJob(ctx, "Включение WARP", ["warp", "up"]), "btn-primary") : null,
      d.up || d.enabled ? btn("⏹ Выключить", (b) => quickAsk(b, tunnelDown("WARP"), "WARP выключен", ["warp", "down"])) : null,
      conf ? btn("👥 Клиенты", () => go("/tunnels/warp/clients")) : null,
      btn(conf ? "📦 Переустановить" : "📦 Установить", () => runJob(ctx, conf ? "Переустановка WARP" : "Установка WARP", ["warp", "install"]),
        conf ? null : "btn-primary"),
      wg && conf ? btn("🔑 Ключ Warp+", () => go("/tunnels/warp/key")) : null,
      wg ? btn("📥 Импорт", () => go("/tunnels/warp/import")) : null,
      wg && conf ? btn("🔎 Endpoint и обфускация", () => go("/tunnels/warp/endpoint")) : null,
      btn("🔀 Бэкенд", backend),
      btn("📜 Журнал", () => go(d.backend === "usque" ? "/log/usque" : "/log/warp")),
      conf ? btn("🗑 Удалить", (b) => quickAsk(b, "Удалить WARP: аккаунт, профиль, службы?", "WARP удалён", ["warp", "remove"]), "btn-danger") : null,
      // Справа от «Удалить»: сканер endpoint (warpscout) Тулза ставит один раз — обновить можно здесь
      wg && conf ? btn("🔄 Обновить скаут", () => runJob(ctx, "Обновление warpscout", ["warp", "scout-update"])) : null),
    hint(`«${conf ? "Переустановить" : "Установить"}» — зарегистрироваться в Cloudflare заново (бэкенд ${d.backend || "?"})`
      + (wg ? " · «Импорт» — свой wgcf-profile.conf, если регистрация отсюда не проходит" : "")
      + (wg && conf ? ` · «Обновить скаут» — последняя версия warpscout для поиска endpoint${d.scout ? ` (сейчас ${d.scout})` : ""}` : "")));
});

route(/^\/tunnels\/warp\/key$/, async (ctx) => {
  const key = h("input", { placeholder: "xxxxxxxx-xxxxxxxx-xxxxxxxx", autocapitalize: "off", autocomplete: "off" });
  ctx.put(title("🔑 Ключ Warp+"), h("label", {}, "В приложении 1.1.1.1: Аккаунт → Ключ"), key,
    btn("Сохранить", (b) => {
      const v = key.value.trim();
      if (!/^[A-Za-z0-9]+-[A-Za-z0-9]+-[A-Za-z0-9]+$/.test(v)) return fail(new Error("Неверный формат ключа"));
      return quick(b, "Ключ Warp+ применён", ["warp", "license", v], () => back());
    }, "btn-primary btn-block"));
});

route(/^\/tunnels\/warp\/import$/, async (ctx) => {
  const ta = h("textarea", { placeholder: "[Interface]\nPrivateKey = …\n\n[Peer]\n…", style: "min-height:160px" });
  ctx.put(title("📥 Профиль WARP"),
    h("div", { class: "card small" }, "Зарегистрируй профиль там, где Cloudflare доступен (например, shell.cloud.google.com):",
      h("pre", { style: "margin:8px 0 0" }, "./wgcf register --accept-tos && ./wgcf generate")),
    hint("Подойдёт и профиль с параметрами AmneziaWG (Jc, Jmin, Jmax): с российских серверов чистый WireGuard "
      + "к Cloudflare часто режут, а с ними WARP поднимается через AmneziaWG."),
    h("label", {}, "wgcf-profile.conf"), fileField(ta), ta,
    btn("📥 Импортировать", (b) => {
      const text = ta.value.trim();
      if (!text.includes("PrivateKey") || !text.includes("PublicKey")) return fail(new Error("Это не похоже на wgcf-profile.conf"));
      return busy(b, async (here) => {
        const r = await callR(["warp", "import"], { stdin: text + "\n" });
        haptic(); toast("✅ " + outcome(r.log, "Профиль импортирован"), 3500); if (here()) back();
      });
    }, "btn-primary btn-block"));
});

// Страны с дата-центрами Cloudflare (awg2: warp countries) — один раз за сессию
async function cfCountries() {
  if (!S.cfCountries) S.cfCountries = (await call("warp", "countries")) || [];
  return S.cfCountries;
}
// Поиск как в awg2 (colo-find): код целиком — только эта страна; иначе начало слова в
// названии или городе; регистр, ё/е и диакритика не важны, кириллица — ещё и транслитом
// (города латиницей: «франкф» → Frankfurt)
const RU_LAT = Object.fromEntries([..."абвгдежзиклмнопрстуфхцчшщъыьэюя"].map((ch, i) => [ch,
  ["a", "b", "v", "g", "d", "e", "zh", "z", "i", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u", "f", "h", "ts", "ch", "sh",
    "sch", "", "y", "", "e", "yu", "ya"][i]]));
const foldText = (t) => String(t).toLowerCase().replace(/ё/g, "е").normalize("NFKD").replace(/[\u0300-\u036f]/g, "");
function cfSearch(rows, query) {
  const q = foldText(query).trim();
  if (!q) return rows;
  const exact = rows.filter((r) => r.cc.toLowerCase() === q);
  if (exact.length) return exact;
  const qs = [q, [...q].map((ch) => (ch in RU_LAT ? RU_LAT[ch] : ch)).join("")];
  const words = (t) => foldText(t).split(/[\s\-'.]+/);
  return rows.filter((r) => [r.name, ...r.cities].some((t) => words(t).some((w) => qs.some((x) => w.startsWith(x)))));
}
// Страна поиска узла WARP: лист с поиском по названию, коду и городам дата-центров.
// Итог — код страны или null (закрыли)
function pickCfCountry(cur) {
  return new Promise((done) => {
    let close = null, rows = [];
    const list = h("div", { class: "cpick" }, h("div", { class: "muted small", style: "padding:8px 4px" }, "Загружаю страны…"));
    const q = h("input", { type: "search", placeholder: "Страна, город или код: Германия, Frankfurt, DE", autocomplete: "off",
      "aria-label": "Поиск страны" });
    const draw = () => {
      const hits = cfSearch(rows, q.value);
      list.replaceChildren(...hits.map((r) => h("button", { class: "cpi" + (r.cc === cur ? " on" : ""), "data-cc": r.cc,
        onclick: () => { done(r.cc); close(); } },
      flagEl(r.cc, 24) || icon("globe"),
      h("span", {}, h("b", {}, r.name), h("small", { class: "muted" }, " · " + r.cities.slice(0, 4).join(", ")
        + (r.cities.length > 4 ? ` и ещё ${r.cities.length - 4}` : ""))),
      r.cc === cur ? icon("check") : null)),
      ...(hits.length ? [] : [h("div", { class: "muted small", style: "padding:8px 4px" }, "Ничего не нашлось")]));
    };
    q.oninput = draw;
    const box = h("div", { class: "sheet cpicker", "aria-label": "Страна WARP", "data-name": "cf-country-pick" },
      h("h3", {}, "Страна выхода WARP"),
      h("div", { class: "muted small", style: "margin:0 4px 10px" }, "Страны, где у Cloudflare есть дата-центры"),
      q, list, h("button", { class: "muted", onclick: () => close() }, "Отмена"));
    close = sheetOpen(box, () => done(null));
    cfCountries().then((r) => { rows = r; if (box.isConnected) draw(); })
      .catch((e) => { list.replaceChildren(h("div", { class: "bad small", style: "padding:8px 4px" }, "❌ " + e.message)); });
    if (WEB) q.focus();
  });
}

route(/^\/tunnels\/warp\/endpoint$/, async (ctx) => {
  const find = (code) => runJob(ctx, `Поиск endpoint WARP${code ? ` (${countryName(code)})` : ""}`, ["warp", "endpoint", ...(code ? [code] : [])],
    null, { onBack: back });
  const st = (await call("warp", "status").catch(() => null)) || {};
  // Страна — та, что в прошлый раз (её держит и автопилот); выбирается из списка
  let sel = /^[A-Z]{2}$/.test(st.country || "") ? st.country : "";
  const selBtn = h("button", { class: "btn-block cfsel", "data-name": "warp-country", "aria-haspopup": "dialog" });
  const drawSel = () => selBtn.replaceChildren(...(sel ? [flagEl(sel, 22) || icon("globe"), h("span", {}, countryName(sel))]
    : [icon("globe"), h("span", {}, "Выбрать страну")]), icon("chevron-down"));
  selBtn.onclick = async () => {
    const v = await pickCfCountry(sel);
    if (v && ctx.live()) { sel = v; drawSel(); }
  };
  drawSel();
  // Подбор обфускации: выбранная страна, иначе та, что в прошлый раз (auto)
  const obfs = () => runJob(ctx, `Подбор обфускации WARP${sel ? ` (${countryName(sel)})` : ""}`, ["warp", "obfs", sel || "auto"], null,
    { onBack: back });
  ctx.put(title("🔎 Endpoint WARP"),
    h("div", { class: "card small", "data-name": "warp-obfs" }, st.obfs ? `Обфускация AmneziaWG: ${st.obfs}` : "Обфускации нет — чистый WireGuard"),
    hint("Перебирает адреса Cloudflare и ставит тот, что отвечает быстрее всех, вместе с обфускацией AmneziaWG, "
      + "с которой он прошёл. Узлы, которые DPI рвёт посреди сессии, отсеиваются."),
    btn("🌍 Любая страна", () => find(""), "btn-primary btn-block"),
    h("label", {}, "Или страна выхода"), selBtn,
    btn("🔎 Искать в этой стране", () => (sel ? find(sel) : selBtn.click()), "btn-block"),
    h("h2", {}, "WARP режут"),
    hint("Подбирает первый пакет (QUIC, DNS, STUN, SIP) и, если не прошёл ни один, — мусорные пакеты перебором. "
      + "До 15 минут; найденное — в профиль сразу."),
    btn("🎭 Подобрать обфускацию", obfs, "btn-block"));
});

// Xray
const BALANCERS = [["random", "случайный выход"], ["roundRobin", "по очереди"], ["leastPing", "наименьший пинг"],
  ["leastLoad", "наименьшая нагрузка"], ["off", "выключить"]];
const OBS_URLS = [["Google", "https://www.google.com/generate_204"],
  ["Gstatic", "https://www.gstatic.com/generate_204"],
  ["Cloudflare", "http://cp.cloudflare.com/generate_204"]];
const OBS_INTERVALS = ["10s", "15s", "30s", "1m", "2m"];

// Выходы Xray списком: выход по умолчанию, свои, потом серверы подписки. Их бывает
// под сотню — показаны первые XO_MAX, «Показать все» раскрывает (запоминается, пока открыта панель)
const XO_MAX = 5;
// Когда выходы проверялись последний раз: « · 12 мин назад»
const xrayCheckedAgo = (outs) => { const at = Math.max(0, ...(outs || []).map((o) => +o.at || 0));
  return at ? ` · ${fmtDur(Math.max(0, Date.now() / 1000 - at))} назад` : ""; };
function xrayOuts(d, tags, item) {
  const order = [...tags].sort((a, b) => ((b === d.main) - (a === d.main)) || (isSubTag(a) - isSubTag(b)));
  const box = h("div", { class: "card list", "data-name": "xray-outs" });
  const draw = () => {
    const all = S.xoAll || order.length <= XO_MAX;
    // replaceChildren(null) вывел бы «null» — пустых узлов в списке нет
    box.replaceChildren(...[...(order.length ? (all ? order : order.slice(0, XO_MAX)).map(item)
      : [h("div", { class: "empty" }, "Выходов нет — добавь ссылкой или подпиской")]),
    order.length > XO_MAX ? h("div", { class: "item", "data-name": "xo-more", role: "button",
      onclick: () => { S.xoAll = !S.xoAll; draw(); } },
    h("div", { class: "main" }, h("div", { class: "title" }, S.xoAll ? "Свернуть" : `Показать все (${order.length})`),
      S.xoAll ? null : h("div", { class: "sub" }, `ещё ${order.length - XO_MAX}`)),
    h("div", { class: "side" }, icon("chevron-down"))) : null].filter(Boolean));
  };
  draw();
  return box;
}

route(/^\/tunnels\/xray$/, async (ctx) => {
  const r = await callR(["xray", "status"]);
  const d = r.data || {}, inst = d.installed, tags = d.tags || [];
  const obs = d.obs && typeof d.obs === "object" ? d.obs : {};
  const obsOn = obs.on && (d.balancer === "leastPing" || d.balancer === "leastLoad");
  const on = d.up || d.enabled;          // включён, но лежит — выключить и перезапустить всё равно можно
  async function outbound(t) {
    const v = await sheet("Выход " + t, [
      ...(d.main !== t ? [{ label: "⭐ Сделать выходом по умолчанию", value: "main" }] : []),
      { label: "🗑 Удалить выход", value: "del" }]);
    if (v === "main") await quick(null, "Выход по умолчанию: " + t, ["xray", "main", t]);
    if (v === "del") await quickAsk(null, `Удалить выход ${t}?`, "Выход удалён", ["xray", "del", t]);
  }
  async function balancer(b) {
    const v = await sheet("⚖️ Как делить трафик между выходами", BALANCERS.map(([k, l]) =>
      ({ label: `${d.balancer === k ? "🔘" : "⚪️"} ${k} — ${l}`, value: k })));
    if (v) await quick(b, "Балансировщик: " + v, ["xray", "balancer", v]);
  }
  ctx.put(title("🛰 Xray"), logCard(r.log),
    d.fail === "notraffic" ? h("div", { class: "card warn", "data-name": "xray-fail" },
      h("b", {}, "▲ Через выход трафик не идёт"), " — клиенты Xray не в туннеле. Проверь ссылку выхода: она могла устареть "
      + "или сервер выхода недоступен. «🩺 Диагностика» ниже покажет, какой выход не отвечает; устарела — добавь новую "
      + "ссылку, старую удали и перезапусти Xray. Подробности — «📜 Журнал». Не нужен — «⏹ Выключить».") : null,
    inst ? switchRow("🇷🇺 РФ напрямую", "российские сайты мимо Xray", d.ru,
      (on) => runJob(ctx, `РФ-сайты напрямую: ${on ? "вкл" : "выкл"}`, ["xray", "ru", on ? "on" : "off"])) : null,
    inst ? [h("h2", {}, "Выходы"), xrayOuts(d, tags, (t) => {
        const own = (d.clients || []).filter((c) => c.out === t).map((c) => c.name);
        // Сервер подписки — с именем из неё, тег — строкой ниже
        const o = (d.outs || []).find((x) => x.tag === t) || {}, name = o.name || "";
        // Итог последней проверки: задержка через выход или «не отвечает»
        const chk = o.at ? h("span", { class: o.ms > 0 ? "ok" : "bad" }, o.ms > 0 ? `● ${o.ms} мс` : "✕ не отвечает") : null;
        return h("div", { class: "item", "data-name": "xo-" + t, onclick: () => outbound(t) },
          h("div", { class: "main" }, h("div", { class: "title" }, name || t, d.main === t ? " " : null, d.main === t ? pill("по умолчанию", "ok") : null),
            isSubTag(t) || name || chk ? h("div", { class: "sub" }, chk, chk ? " · " : null,
              isSubTag(t) ? "📡 из подписки · " + t : name ? t : null) : null,
            own.length ? h("div", { class: "sub" }, "свой выход: " + own.join(", ")) : null),
          h("div", { class: "side" }, icon("chevron-right")));
      }),
      tags.length > 1 ? hint(d.per_client ? "Клиенту можно закрепить свой выход: Клиенты → клиент → Маршрут. "
        + "Остальные идут через выход по умолчанию или балансировщик."
        : "Свой выход клиенту — только с inbound tun в самом Xray: обнови Xray.") : null,
      tags.length ? btn("🩺 Проверить выходы" + xrayCheckedAgo(d.outs), () => runJob(ctx, "Проверка выходов Xray", ["xray", "check"]), "btn-block") : null,
      btn("➕ Добавить выход", () => go("/tunnels/xray/add"), "btn-block" + (tags.length ? "" : " btn-primary")),
      btn((d.subs || []).length ? `📡 Подписки (${d.subs.length})` : "📡 Подписка", () => go("/tunnels/xray/sub"), "btn-block"),
      tags.length > 1 ? btn(`⚖️ Балансировщик: ${d.balancer || "off"}`, balancer, "btn-block") : null,
      obsOn ? btn(`🔭 Проверка: ${obs.probeInterval || "1m"}`
        + (obs.enableConcurrency ? " · параллельно" : ""), () => go("/tunnels/xray/observatory"), "btn-block") : null,
      h("h2", {}, "Управление")] : null,
    inst ? null : [hint("Клиенты выходят в интернет через твой сервер VLESS, VMess, Trojan, Shadowsocks или Hysteria2 — "
      + "выходы добавляются ссылками. Можно несколько, с балансировкой."),
    btn("📦 Установить Xray", () => runJob(ctx, "Установка Xray", ["xray", "install"]), "btn-primary btn-block")],
    inst ? h("div", { class: "actions" },
      btn("📦 Обновить", () => runJob(ctx, "Обновление Xray", ["xray", "install"])),
      tags.length && !on ? btn("▶️ Включить", () => runJob(ctx, "Включение Xray", ["xray", "up"]), "btn-primary") : null,
      on ? btn("⏹ Выключить", (b) => quickAsk(b, tunnelDown("Xray"), "Xray выключен", ["xray", "down"])) : null,
      on ? btn("🔄 Перезапустить", () => jobAsk(ctx, "Перезапустить Xray? Клиенты, идущие через него, на несколько секунд "
        + "потеряют связь.", "Перезапуск Xray", ["xray", "restart"])) : null,
      btn("👥 Клиенты", () => go("/tunnels/xray/clients")),
      btn("🩺 Диагностика", () => runJob(ctx, "Диагностика Xray", ["xray", "diag"])),
      btn("🛠 Починить", (b) => busy(b, async () => {
        const res = await callR(["xray", "fix"], { timeout: 300 });
        haptic(); logSheet("🛠 Исправление конфига Xray", res.log);
      })),
      btn("📜 Журнал", () => go("/log/xray")),
      btn("🗑 Удалить", (b) => quickAsk(b, "Удалить Xray: бинарь, конфиг с выходами, службы?", "Xray удалён", ["xray", "remove"]), "btn-danger")) : null);
});

route(/^\/tunnels\/xray\/add$/, async (ctx) => {
  const link = h("textarea", { placeholder: "vless://…", style: "min-height:110px", autocapitalize: "off" });
  ctx.put(title("➕ Выход Xray"), h("label", {}, "Ссылка на сервер: vless://, vmess://, trojan://, ss:// или hysteria2://"), link,
    btn("Добавить", (b) => {
      const v = link.value.trim();
      if (!/^(vless|vmess|trojan|ss|hysteria2|hy2):\/\//.test(v)) return fail(new Error("Это не ссылка Xray"));
      return quick(b, "Выход добавлен", ["xray", "add", v], () => back());
    }, "btn-primary btn-block"));
});

// Проверка выходов (observatory): URL / интервал / параллельно при leastPing или leastLoad
route(/^\/tunnels\/xray\/observatory$/, async (ctx) => {
  const r = await callR(["xray", "status"]);
  const d = r.data || {}, obs = d.obs && typeof d.obs === "object" ? d.obs : {};
  if (d.balancer !== "leastPing" && d.balancer !== "leastLoad") {
    ctx.put(title("🔭 Проверка выходов"),
      hint("Только при балансировщике leastPing или leastLoad."),
      btn("⚖️ К балансировщику", () => go("/tunnels/xray"), "btn-block"));
    return;
  }
  async function pickUrl(b) {
    const v = await sheet("🔗 URL проверки выходов", [
      ...OBS_URLS.map(([n, u]) => ({ label: `${obs.probeUrl === u ? "🔘" : "⚪️"} ${n} — ${u}`, value: u })),
      { label: "✏️ Свой URL…", value: "custom" }]);
    if (!v) return;
    if (v === "custom") return go("/tunnels/xray/observatory/url");
    await quick(b, "URL проверки: " + v, ["xray", "observatory", "url", v]);
  }
  async function pickInterval(b) {
    const v = await sheet("⏱ Интервал проверки", OBS_INTERVALS.map((i) =>
      ({ label: `${obs.probeInterval === i ? "🔘" : "⚪️"} ${i}`, value: i })));
    if (v) await quick(b, "Интервал: " + v, ["xray", "observatory", "interval", v]);
  }
  ctx.put(title("🔭 Проверка выходов"),
    hint("Для leastPing / leastLoad. Слишком частый интервал — лишний трафик."),
    h("div", { class: "card list" },
      h("div", { class: "item", onclick: (e) => pickUrl(e.currentTarget) },
        h("div", { class: "main" }, h("div", { class: "title" }, "URL проверки"),
          h("div", { class: "sub" }, obs.probeUrl || "—")),
        h("div", { class: "side" }, icon("chevron-right"))),
      h("div", { class: "item", onclick: (e) => pickInterval(e.currentTarget) },
        h("div", { class: "main" }, h("div", { class: "title" }, "Интервал"),
          h("div", { class: "sub" }, obs.probeInterval || "1m")),
        h("div", { class: "side" }, icon("chevron-right")))),
    // Ошибка awg2 — исключением: переключатель остаётся как был (quick её проглотил бы)
    switchRow("Параллельная проверка", "все выходы сразу", !!obs.enableConcurrency,
      async (on) => { await call("xray", "observatory", "concurrency", on ? "on" : "off"); toast("Параллельно: " + (on ? "вкл" : "выкл")); }));
});

route(/^\/tunnels\/xray\/observatory\/url$/, async (ctx) => {
  const url = h("input", { placeholder: "https://www.google.com/generate_204", autocapitalize: "off",
    autocomplete: "off", inputmode: "url" });
  ctx.put(title("✏️ Свой URL проверки"),
    hint("http:// или https://, без пробелов."),
    h("label", {}, "URL"), url,
    btn("Сохранить", (b) => {
      const v = url.value.trim();
      if (!/^https?:\/\/\S{3,500}$/.test(v)) return fail(new Error("Нужен http(s)://… без пробелов"));
      return quick(b, "URL проверки: " + v, ["xray", "observatory", "url", v], () => go("/tunnels/xray/observatory"));
    }, "btn-primary btn-block"));
});

// Подписка Xray: серверы по адресу подписки провайдера — выходы, обновляются сами.
// Адрес — секрет (в нём ключ доступа): уходит в awg2 через stdin, на экране — только сайт.
// Приложение: провайдер отдаёт серверы только «своим» приложениям — Тулза представляется
// v2rayN, Happ, INCY или своими заголовками (тоже через stdin); «Авто» подбирает
const SUB_EVERY = [["auto", "🤖 Авто"], ["1", "1 ч"], ["3", "3 ч"], ["6", "6 ч"], ["12", "12 ч"], ["24", "24 ч"], ["0", "✋ Вручную"]];
const SUB_APPS = [["auto", "🤖 Авто"], ["v2rayn", "v2rayN"], ["happ", "Happ"], ["incy", "INCY"], ["v2raytun", "v2RayTun"],
  ["custom", "✍️ Свои заголовки"]];
const SUB_APP_LABELS = { auto: "Авто", v2rayn: "v2rayN", happ: "Happ iOS", incy: "INCY Android", v2raytun: "v2RayTun Android",
  custom: "свои заголовки" };
// Подписки Xray списком: название, сайт, серверов, ошибка; «➕ Добавить» — экран новой
// (номер — первый свободный). Ни одной — сразу экран новой
route(/^\/tunnels\/xray\/sub$/, async (ctx) => {
  const L = (await call("xray", "sub", "list")) || {}, subs = L.subs || [];
  if (!subs.length) return replace(`/tunnels/xray/sub/${L.next || 1}`);
  ctx.put(title("📡 Подписки Xray"),
    hint("Серверы подписок провайдеров становятся выходами Xray и обновляются сами. У каждой подписки — свой адрес, "
      + "приложение, название и серверы; в Обзоре и выборе выхода клиенту — своя группа «📡»."),
    h("div", { class: "card list", "data-name": "xray-subs" }, subs.map((x) => h("div", { class: "item", "data-name": "xsub-" + x.id,
      onclick: () => go(`/tunnels/xray/sub/${x.id}`) },
    h("div", { class: "main" }, h("div", { class: "title" }, "📡 " + (x.name || x.site)),
      h("div", { class: "sub" }, [x.site !== x.name ? x.site : null, `серверов ${x.count || 0}` + (x.excluded ? ` (исключено ${x.excluded})` : ""),
        x.app_label].filter(Boolean).join(" · ")),
      x.error ? h("div", { class: "sub warn" }, "▲ " + x.error) : null),
    h("div", { class: "side" }, icon("chevron-right"))))),
    L.next ? btn("➕ Добавить подписку", () => go(`/tunnels/xray/sub/${L.next}`), "btn-primary btn-block") : null);
});

route(/^\/tunnels\/xray\/sub\/([1-9])$/, async (ctx, id) => {
  const s = (await call("xray", "sub", id, "status")) || {};
  const url = h("input", { type: "url", autocomplete: "off", autocapitalize: "off", spellcheck: "false",
    placeholder: "https://…", "aria-label": "Адрес подписки" });
  // Название — необязательное: уходит в awg2 второй строкой stdin после адреса
  const nameIn = h("input", { maxlength: 32, autocomplete: "off", placeholder: s.set ? "как сейчас" : "как в подписке",
    "aria-label": "Название подписки" });
  // «Назад» из задачи — этот же экран заново (replace на тот же адрес не перерисовывал)
  const here = { onBack: () => render() };
  const save = btn(s.set ? "✏️ Сменить адрес" : "📡 Задать подписку", async () => {
    const v = url.value.replace(/\s+/g, ""), nm = nameIn.value.trim();
    // Ссылки приложений (happ://add/https://…) awg2 разбирает сам
    if (!/^[a-z][a-z0-9+.-]*:\/\/./i.test(v) || v.length > 2048 || /["\\]/.test(v)) return fail(new Error("Нужен адрес подписки: https://…"));
    let extra = [];
    if (/^http:\/\//i.test(v)) {
      if (!await confirmTg("Адрес по http: подписку могут подменить по дороге и подсунуть свои серверы. Лучше адрес "
        + "https. Всё равно использовать?")) return;
      extra = ["insecure"];
    }
    url.value = "";
    await runJob(ctx, "Подписка Xray", ["xray", "sub", id, "set", ...extra], null,
      Object.assign({ stdin: (nm ? v + "\n" + nm : v) + "\n" }, here));
  }, "btn-primary btn-block");
  const used = (+s.up || 0) + (+s.down || 0), left = (+s.expire || 0) - Date.now() / 1000;
  const curApp = s.app || "auto", appTitle = "Подписка: приложение";
  const hdrTa = h("textarea", { rows: 6, autocapitalize: "off", autocomplete: "off", spellcheck: "false",
    "aria-label": "Свои заголовки", placeholder: "User-Agent: Happ/5.5.0/ios/1797000000\nX-HWID: 0123456789abcdef" });
  const hdrSave = btn("✍️ Применить заголовки", async (b) => {
    const v = hdrTa.value.trim();
    if (!v.includes(":") || v.length > 8000) return fail(new Error("Нужны строки «Имя: значение»"));
    if (!s.set) {
      return busy(b, async () => {
        await callR(["xray", "sub", id, "app", "custom"], { stdin: v + "\n" });
        hdrTa.value = ""; hdrBox.replaceChildren(); appPicked("custom");
      });
    }
    hdrTa.value = "";
    await runJob(ctx, appTitle, ["xray", "sub", id, "app", "custom"], null, Object.assign({ stdin: v + "\n" }, here));
  }, "btn-primary btn-block");
  const hdrBox = h("div");
  const nameSave = btn("✏️ Сохранить название", (b) => busy(b, async (at) => {
    await call("xray", "sub", id, "name", nameIn.value.trim()); haptic(); toast("Название сохранено"); if (at()) replace(`/tunnels/xray/sub/${id}`);
  }));
  // Подписка не задана: приложение только запоминается — сразу, на этом же экране
  // (без задачи и ухода с экрана: введённый адрес остаётся в поле)
  const appVal = h("span", {}, s.app_label || "Авто");
  const appRow = kv("Приложение", appVal);
  if (!s.set && curApp === "auto") appRow.style.display = "none";
  const appPicked = (k) => {
    appChips.querySelectorAll(".chip").forEach((c) => c.classList.toggle("on", c.dataset.app === k));
    appVal.textContent = SUB_APP_LABELS[k] || k;
    appRow.style.display = k === "auto" ? "none" : "";
    haptic(); toast("Приложение: " + (SUB_APP_LABELS[k] || k));
  };
  const appChips = h("div", { class: "chips", "data-name": "xray-sub-app" }, SUB_APPS.map(([k, l]) =>
    h("button", { class: "chip" + (curApp === k ? " on" : ""), "data-app": k, onclick: (ev) => {
      if (k === "custom") return hdrBox.replaceChildren(hdrTa, h("div", { style: "margin-top:8px" }, hdrSave));
      if (!s.set) return busy(ev.currentTarget, async () => { await call("xray", "sub", id, "app", k); hdrBox.replaceChildren(); appPicked(k); });
      runJob(ctx, appTitle, ["xray", "sub", id, "app", k], null, here);
    } }, l)));
  const hdrs = (s.headers || []).filter(Boolean);
  // Серверы подписки: снять галочку — сервер не выход; фильтр — части имени через запятую.
  // Применяется задачей: подписка скачивается заново сохранёнными заголовками
  const srvs = s.servers || [];
  const skipSet = new Set(srvs.filter((x) => x.skip).map((x) => x.tag));
  const fltIn = h("input", { value: s.filter || "", maxlength: 200, autocomplete: "off",
    placeholder: "скрыть по имени: Белые списки, торрент", "aria-label": "Фильтр серверов подписки" });
  const srvList = h("div", { class: "card list", "data-name": "xray-sub-servers" });
  const drawSrv = () => srvList.replaceChildren(...srvs.map((x) => {
    const on = !skipSet.has(x.tag) && !x.filt;
    return h("div", { class: "item", "data-name": "xs-" + x.tag,
      onclick: x.filt ? null : () => { if (skipSet.has(x.tag)) skipSet.delete(x.tag); else skipSet.add(x.tag); drawSrv(); } },
    h("div", { class: "check" + (on ? " on" : "") }, on ? icon("check") : null),
    h("div", { class: "main" }, h("div", { class: "title" }, x.name || x.tag),
      x.filt ? h("div", { class: "sub" }, "скрыт фильтром") : null));
  }));
  drawSrv();
  const srvSave = btn("💾 Применить", () => runJob(ctx, "Подписка: серверы", ["xray", "sub", id, "skip"], null,
    Object.assign({ stdin: fltIn.value.trim() + "\n" + [...skipSet].map((t) => t + "\n").join("") }, here)), "btn-primary btn-block");
  const kept = srvs.filter((x) => !x.skip && !x.filt).length;
  const addrBlock = [h("h2", {}, s.set ? "Сменить адрес" : "Адрес подписки"), url,
    s.set ? null : h("label", {}, "Название — его видно в Обзоре и в выборе выхода клиенту"), s.set ? null : nameIn,
    h("div", { style: "margin-top:8px" }, enterTo(save, url)),
    hint("Ссылка «для приложения» из панели провайдера; подойдёт и ссылка приложения вида happ://add/https://…. "
      + "Адрес — секрет (в нём ключ доступа): Тулза хранит его только на сервере, на экранах показывает только сайт.")];
  const appBlock = [h("h2", {}, "Приложение"),
    hint("Провайдер отдаёт серверы только «своим» приложениям, остальным — заглушки или ошибку. Тулза представится "
      + "выбранным приложением; «Авто» перебирает v2rayN, Happ (iOS), INCY и v2RayTun (Android), пока не придут серверы."),
    appChips, hdrBox,
    hdrs.length ? h("pre", { class: "small", "data-name": "xray-sub-headers" }, hdrs.join("\n")) : null,
    s.hwid_id ? h("div", { class: "small muted", "data-name": "xray-sub-hwid" }, `HWID: ${s.hwid_id}`) : null,
    hint("Happ, INCY и v2RayTun — с HWID, как настоящие: у каждого свой и постоянный, удаление подписки его не "
      + "сбрасывает — провайдер видит одно устройство.")];
  ctx.put(title("📡 Подписка Xray" + (id === "1" ? "" : " №" + id)),
    hint("Серверы из подписки провайдера (3x-ui, Marzban, Remnawave…) становятся выходами Xray и обновляются сами. "
      + "Свои выходы (ссылкой) не трогаются; клиенту можно закрепить сервер подписки, как обычный выход."),
    h("div", { class: "card", "data-name": "xray-sub" },
      kv("Подписка", s.set ? h("span", { class: "ok" }, "● " + (s.name || s.site) + (s.site && s.site !== s.name ? " · " + s.site : ""))
        : h("span", { class: "muted" }, "○ не задана")),
      s.set ? kv("Серверов", String(s.count || 0) + (s.skipped ? ` (пропущено ${s.skipped})` : "")) : null,
      appRow,
      s.set && s.updated ? kv("Обновлена", fmtTime(s.updated) + (s.every ? ` · сама — раз в ${s.every} ч` : " · только вручную")) : null,
      s.set && s.total ? kv("Трафик", h("span", { class: used >= 0.9 * s.total ? "warn" : "" }, fmtBytes(used) + " из " + fmtBytes(s.total))) : null,
      s.set && s.expire ? kv("Действует до", h("span", { class: left < 3 * 86400 ? "warn" : "" },
        new Date(s.expire * 1000).toLocaleDateString("ru-RU") + (left <= 0 ? " — истекла" : ""))) : null,
      s.set && s.insecure ? h("div", { class: "small warn" }, "▲ По http — подписку могут подменить по дороге") : null,
      s.error ? h("div", { class: "small warn" }, "▲ " + s.error) : null),
    s.set ? h("div", { class: "actions" },
      btn("🔄 Обновить сейчас", () => runJob(ctx, "Обновление подписки", ["xray", "sub", id, "update"], null, here)),
      btn("🗑 Убрать", () => (s.only
        ? jobAsk(ctx, "Убрать подписку? Туннель Xray держится только на её серверах — он выключится, клиенты пойдут "
          + "напрямую. Включить снова — со своим выходом (ссылкой) или новой подпиской.", "Подписка убирается", ["xray", "sub", id, "off", "down"])
        : jobAsk(ctx, "Убрать подписку? Её серверы уйдут из выходов Xray, клиенты, закреплённые за ними, — "
          + "на выход по умолчанию. Свои выходы останутся.", "Подписка убирается", ["xray", "sub", id, "off"])), "btn-danger")) : null,
    s.set && srvs.length ? [h("h2", {}, `Серверы подписки · ${kept} из ${srvs.length}`),
      hint("Снятые и скрытые фильтром серверы не становятся выходами и не возвращаются при обновлении; клиенты на них — "
        + "на выход по умолчанию. Фильтр — части имени через запятую, без регистра."),
      fltIn, h("details", { class: "subgrp" }, h("summary", {}, "Выбрать вручную"), srvList),
      h("div", { style: "margin-top:8px" }, srvSave)] : null,
    s.set ? [h("h2", {}, "Обновление"),
      h("div", { class: "chips", "data-name": "xray-sub-every" }, SUB_EVERY.map(([k, l]) => h("button", {
        class: "chip" + ((s.every_set || "auto") === k ? " on" : ""), onclick: (ev) => busy(ev.currentTarget, async (at) => {
          await call("xray", "sub", id, "every", k); haptic(); toast("Обновление: " + l); if (at()) render(); }) }, l))),
      hint("«Авто» — как велит сама подписка, без этого — раз в 6 ч. «Вручную» — только кнопкой «Обновить сейчас».")] : null,
    s.set ? h("h2", {}, "Название") : null,
    s.set ? nameIn : null, s.set ? h("div", { style: "margin-top:8px" }, nameSave) : null,
    // Новая подписка: сначала приложение (им и скачается), потом адрес
    s.set ? [addrBlock, appBlock] : [appBlock, addrBlock]);
});

// tun2socks
const t2sProxyOk = (v) => {
  if (!v || /[\s\x00-\x1f]/.test(v)) return false;
  let hp = v;
  if (v.includes("@")) {
    const parts = v.split("@");
    if (parts.length !== 2) return false;
    const creds = parts[0]; hp = parts[1];
    const ci = creds.indexOf(":");
    if (ci <= 0 || /[/?#\\';"]/.test(creds)) return false;
  }
  const m = /^[A-Za-z0-9._-]+:([1-9]\d{0,4})$/.exec(hp);
  return !!m && +m[1] >= 1 && +m[1] <= 65535;
};
route(/^\/tunnels\/tun2socks$/, async (ctx) => {
  const d = (await call("t2s", "status")) || {};
  const maskedAuth = !!(d.proxy && d.proxy.includes("@"));
  const proxy = h("input", {
    value: maskedAuth ? "" : (d.proxy || ""),
    placeholder: maskedAuth ? `прежний (${d.proxy}) или новый адрес` : "5.6.7.8:1080 или user:pass@5.6.7.8:1080",
    autocapitalize: "off", autocomplete: "off"
  });
  ctx.put(title("🧦 tun2socks"),
    h("div", { class: "card" }, h("div", { class: "muted small" }, "Выбранные клиенты выходят через внешний SOCKS5-прокси."),
      kv("Статус", d.up ? h("span", { class: "ok" }, "● включён") : h("span", { class: "muted" }, "○ выключен")),
      d.proxy ? kv("Прокси", d.proxy) : null),
    d.up ? null : [h("label", {}, "Адрес SOCKS5-прокси: [логин:пароль@]IP:ПОРТ"), proxy,
      maskedAuth ? hint("Оставь пустым, чтобы включить с прежним прокси.") : null,
      btn("▶️ Включить", () => {
        const v = proxy.value.trim().replace(/^socks5h?:\/\//i, "");
        if (!v && d.proxy) return runJob(ctx, "Включение tun2socks", ["t2s", "up"]);
        if (!t2sProxyOk(v)) return fail(new Error("Нужен адрес вида [логин:пароль@]IP:ПОРТ"));
        return runJob(ctx, "Включение tun2socks", ["t2s", "up", v]);
      }, "btn-primary btn-block")],
    h("div", { class: "actions" },
      d.up ? btn("⏹ Выключить", (b) => quickAsk(b, tunnelDown("tun2socks"), "tun2socks выключен", ["t2s", "down"])) : null,
      (d.proxy || d.up) ? btn("👥 Клиенты", () => go("/tunnels/tun2socks/clients")) : null,
      btn("📜 Журнал", () => go("/log/tun2socks")),
      d.proxy ? btn("🗑 Удалить", (b) => quickAsk(b, "Удалить tun2socks (служба, бинарь, адрес прокси)?", "tun2socks удалён",
        ["t2s", "remove"]), "btn-danger") : null));
});

// Ноды в порядке общего выхода (основная, запасные) и их состояние у сторожа
const exOrder = (d) => {
  const by = Object.fromEntries((d.nodes || []).map((n) => [n.name, n]));
  const names = (d.order || []).filter((n) => by[n]);
  return names.concat((d.nodes || []).map((n) => n.name).filter((n) => !names.includes(n))).map((n) => by[n]);
};
const EX_WHY = { silent: "не отвечает", nonet: "на связи, но выхода в интернет нет", link: "интерфейс не поднят" };
const exNodeState = (n) => (n.health === "down" ? `▲ ${EX_WHY[n.why] || "не отвечает"} с ${fmtTime(n.since)} — выпала из общего выхода`
  : n.up ? "работает" + (n.hs ? " · рукопожатие " + agoText(n.hs) : "") : "лежит");

// AWG exit-ноды: туннель вкл/выкл, кого вести (все или выбранные), выбор клиентов
// и ноды каждому — на одном экране
route(/^\/tunnels\/exits$/, async (ctx) => {
  const [r, cl] = await Promise.all([callR(["exits", "status"]), loadClients().catch(() => ({ rows: [] }))]);
  const d = r.data || {}, nodes = d.nodes || [], up = !!d.up, mode = d.mode === "peers" ? "peers" : "all";
  // Журнал — сразу, а проверка выхода в интернет через ноды (до 5 с на ноду) дописывает его следом
  let logBox = logCard(r.log);
  if (nodes.some((n) => n.up)) {
    callR(["exits", "status", "check"]).then((c) => {
      if (!ctx.live() || !logBox.isConnected) return;
      const next = logCard(c.log);
      logBox.replaceWith(next); logBox = next;
    }).catch(() => {});
  }
  // Выход каждого клиента в режиме «выбранные»: off — напрямую, shared — общий выход, иначе нода
  const rows = (cl.rows || []).map((c) => ({ name: c.name, ip: c.ip, online: c.online, exit: c.exit == null ? "shared" : c.exit }));
  const label = (v) => (v === "shared" ? "общий выход" : "нода " + v);
  const onCount = () => rows.filter((c) => c.exit !== "off").length;
  async function balance(b) {
    const cur = d.balancer === "ecmp" ? "ecmp" : d.single || "";
    const v = await sheet("⚖️ Балансировка: одна нода — весь общий трафик через неё; ECMP — поровну между поднятыми",
      [...nodes.map((n) => ({ label: `${cur === n.name ? "🔘" : "⚪️"} Нода ${n.name}`, value: "single|" + n.name })),
        { label: `${cur === "ecmp" ? "🔘" : "⚪️"} ECMP`, value: "ecmp|" }]);
    if (!v) return;
    const [m, node] = v.split("|");
    await quick(b, "Балансировка", ["exits", "balance", m, ...(node ? [node] : [])]);
  }
  // Сам туннель: включить (в выбранном режиме) или выключить — все клиенты напрямую
  const tunSub = h("div", { class: "sub wrap" });
  const subText = () => (!nodes.length ? "сначала добавь ноду ниже" : !up ? "выключен — все клиенты идут напрямую"
    : mode === "all" ? "включён · все клиенты" : `включён · через ноды ${onCount()} из ${rows.length}`);
  const tunnel = h("div", { class: "card item" + (nodes.length ? "" : " dis"), "data-tunnel": up ? "on" : "off",
    onclick: nodes.length ? () => busy(null, async (here) => {
      const res = await callR(up ? ["exits", "down"] : ["exits", "up", mode]);
      haptic(); toast("✅ " + outcome(res.log, up ? "Exit-ноды выключены" : "Exit-ноды включены"), 3500); if (here()) render();
    }) : null },
  h("div", { class: "main" }, h("div", { class: "title" }, "Туннель через exit-ноды WG"), tunSub),
  h("div", { class: "switch" + (up ? " on" : "") }));
  // Выбранные клиенты: переключатель у каждого, нода (если их несколько), поиск, все / никого
  let q = "";
  const count = h("span", { class: "muted small" }), list = h("div", { class: "card list exl" });
  const search = h("input", { type: "search", placeholder: "Поиск клиента", autocomplete: "off",
    oninput: () => { q = search.value.trim().toLowerCase(); draw(); } });
  const setExit = (c, v) => busy(null, async () => {
    await call("exits", "client", c.name, v);
    c.exit = v; haptic(); draw();
  });
  async function pickNode(c) {
    const v = await sheet(`🚪 Выход: ${c.name}`, [["shared", "Общий выход"], ...nodes.map((n) => [n.name, "Нода " + n.name])]
      .map(([val, l]) => ({ label: `${c.exit === val ? "🔘" : "⚪️"} ${l}`, value: val })));
    if (v && v !== c.exit) { await setExit(c, v); toast(`${c.name} → ${label(v)}`); }
  }
  const bulk = (all) => (b) => busy(b, async () => {
    await call("exits", "client", all ? "all" : "none");
    rows.forEach((c) => { if (!all) c.exit = "off"; else if (c.exit === "off") c.exit = "shared"; });
    haptic(); toast(all ? "Все клиенты — через exit-ноды" : "Никого через exit-ноды — все напрямую", 3000); draw();
  });
  function draw() {
    tunSub.textContent = subText();
    count.textContent = `через ноды: ${onCount()} из ${rows.length}`;
    const vis = rows.filter((c) => !q || c.name.toLowerCase().includes(q) || (c.ip || "").includes(q));
    list.replaceChildren(...(vis.length ? vis.map((c) => {
      const on = c.exit !== "off", flip = () => setExit(c, on ? "off" : "shared");
      return h("div", { class: "item", "data-name": c.name },
        h("div", { class: "dot" + (c.online ? " on" : "") }),
        h("div", { class: "main", onclick: flip }, h("div", { class: "title" }, c.name),
          h("div", { class: "sub" }, `${c.ip} · ${on ? label(c.exit) : "напрямую"}`)),
        on && nodes.length > 1 ? h("button", { class: "chip", title: "Выбрать ноду", onclick: () => pickNode(c) }, label(c.exit), " ▾") : null,
        h("div", { class: "switch" + (on ? " on" : ""), role: "switch", "aria-checked": String(on), "aria-label": c.name, onclick: flip }));
    }) : [h("div", { class: "empty" }, q ? "Никого не нашлось" : "Клиентов нет")]));
  }
  draw();
  // Выход новых клиентов в режиме «выбранные»: напрямую (как раньше) или сразу на общий выход —
  // без поиска каждого нового в списке
  const exNew = switchRow("Новых клиентов — сразу на общий выход", "выключено — новые идут напрямую, их отмечают в списке",
    d.new === "shared", async (on) => {
      await call("exits", "new", on ? "shared" : "off");
      toast(on ? "Новые клиенты — через общий выход" : "Новые клиенты — напрямую");
    });
  exNew.dataset.name = "ex-new";
  exNew.style.marginTop = "12px";
  const seg = h("div", { class: "seg exmode" }, [["all", "Все клиенты"], ["peers", "Выбранные"]].map(([k, t]) =>
    h("button", { class: mode === k ? "on" : null, onclick: (ev) => (mode === k ? null
      : quick(ev.currentTarget, k === "all" ? "Через ноды — все клиенты" : "Через ноды — выбранные", ["exits", "mode", k])) }, t)));
  ctx.put(title("🚪 Exit-ноды WG"), hint("Клиенты выходят в интернет через другие AWG/WG-серверы."),
    tunnel,
    nodes.length ? [h("h2", {}, "Кого вести через ноды"), seg,
      mode === "peers" ? [exNew,
        h("div", { class: "ctools", style: "margin-top:12px" }, h("div", { class: "search" }, icon("search"), search),
          btn("✅ Все", bulk(true)), btn("➖ Никого", bulk(false))),
        h("div", { class: "row", style: "margin:0 4px 8px" }, count), list,
        hint(up ? "Включено — клиент идёт через ноды, выключено — напрямую через сервер."
          : "Туннель выключен — выбор сохранится и сработает, когда его включишь.")]
        : hint("Все клиенты идут через ноды. «Выбранные» — отметить, кого вести; остальные — напрямую.")] : null,
    h("h2", {}, "Ноды"),
    up && d.active ? hint("Общий выход сейчас: " + String(d.active).replace(/\+/g, " + ") + ". Упавшая нода выпадает, "
      + "основная снова отвечает — выход возвращается на неё.") : null,
    up && d.watch === false ? h("div", { class: "small warn", style: "margin:0 4px 8px" },
      "▲ Сторож exit-нод не запущен — автопереключения нет. Выключи и включи туннель.") : null,
    h("div", { class: "card list", "data-name": "ex-nodes" }, nodes.length ? exOrder(d).map((n, i) => h("div", { class: "item", "data-node": n.name },
      h("div", { class: "dot" + (n.health === "down" ? " bad" : n.up ? " on" : " bad") }),
      h("div", { class: "main" }, h("div", { class: "title" }, n.name + " ",
        h("span", { class: "small muted" }, d.balancer === "ecmp" ? "" : i === 0 ? "· основная" : `· запасная ${i}`)),
      h("div", { class: "sub wrap" + (n.health === "down" ? " bad" : "") }, exNodeState(n))),
      i > 0 && d.balancer !== "ecmp" ? h("button", { class: "chip", title: "Выше по порядку", "aria-label": "Выше: " + n.name,
        onclick: (ev) => quick(ev.currentTarget, `${n.name} — ${i === 1 ? "основная" : "запасная " + (i - 1)}`,
          ["exits", "order", ...exOrder(d).map((x) => x.name).map((x, j, a) => (j === i - 1 ? a[i] : j === i ? a[i - 1] : x))]) }, "⬆") : null,
      h("div", { class: "side bad", role: "button", tabindex: "0", title: "Удалить ноду", "aria-label": "Удалить: " + n.name, onclick: () =>
        quickAsk(null, `Удалить ноду ${n.name}? Её клиенты перейдут на общий выход.`, `Нода ${n.name} удалена`, ["exits", "del", n.name]) },
      icon("trash-2")))) : h("div", { class: "empty" }, "Нод нет")),
    btn("➕ Добавить ноду", () => go("/tunnels/exits/add"), "btn-block" + (nodes.length ? "" : " btn-primary")),
    h("div", { class: "actions" },
      nodes.length ? btn("⚖️ Балансировка", balance) : null,
      btn("📜 Журнал", () => go("/log/exits"))),
    logBox);
});

route(/^\/tunnels\/exits\/add$/, async (ctx) => {
  const name = h("input", { placeholder: "de1", maxlength: 6, autocapitalize: "off", autocomplete: "off" });
  const ta = h("textarea", { placeholder: "[Interface]\n…\n\n[Peer]\nEndpoint = …", style: "min-height:160px" });
  ctx.put(title("➕ Exit-нода WG"),
    h("label", {}, "Имя: латиница, цифры, _, до 6 символов"), name,
    h("label", {}, "Клиентский конфиг AWG/WG этой ноды"), fileField(ta), ta,
    hint("Маршрут всего сервера конфиг не заберёт: awg2 ставит Table = off."),
    btn("Добавить", (b) => {
      const n = name.value.trim(), text = ta.value.trim();
      if (!/^[A-Za-z0-9_]{1,6}$/.test(n)) return fail(new Error("Имя: латиница, цифры, _, до 6 символов"));
      if (!text.includes("[Interface]") || !text.includes("Endpoint")) return fail(new Error("Нужен клиентский конфиг с [Interface] и Endpoint"));
      return runJob(ctx, "Exit-нода " + n, ["exits", "add", n], null, { stdin: text + "\n", onBack: back });
    }, "btn-primary btn-block"));
});

// Выбор клиентов и нод теперь на экране exit-нод
route(/^\/tunnels\/exits\/clients$/, async () => replace("/tunnels/exits"));

// Каскад портов
route(/^\/tunnels\/cascade$/, async (ctx) => {
  const rows = (await call("cascade", "list")) || [];
  ctx.put(title("🔀 Каскад портов"), hint("Трафик на порт этого сервера уходит на другой сервер."),
    h("div", { class: "card list" }, rows.length ? rows.map((x) => h("div", { class: "item", onclick: () =>
      quickAsk(null, `Удалить правило ${x.proto.toUpperCase()} ${x.in} → ${x.dst}:${x.out}?`, "Правило удалено", ["cascade", "del", x.proto, String(x.in)]) },
    h("div", { class: "dot" + (x.applied ? " on" : " bad") }),
    h("div", { class: "main" }, h("div", { class: "title" }, `${x.proto.toUpperCase()} ${x.in} → ${x.dst}:${x.out}`),
      h("div", { class: "sub" }, [x.applied ? "применено" : "записано, но в iptables нет", x.comment].filter(Boolean).join(" · "))),
    h("div", { class: "side bad" }, icon("trash-2")))) : h("div", { class: "empty" }, "Правил нет")),
    btn("➕ Добавить правило", () => go("/tunnels/cascade/add"), "btn-primary btn-block"),
    h("div", { class: "actions" },
      rows.length ? btn("🔁 Переприменить", (b) => quick(b, "Правила переприменены", ["cascade", "reapply"])) : null,
      btn("🩺 Диагностика", (b) => busy(b, async () => logSheet("🩺 Каскад", (await callR(["cascade", "diag"])).log))),
      btn("📜 Журнал", () => go("/log/cascade")),
      rows.length ? btn("🧹 Удалить все", (b) => quickAsk(b, "Удалить все правила каскада?", "Правила удалены", ["cascade", "clear"])) : null,
      btn("🗑 Удалить каскад", (b) => quickAsk(b, "Удалить каскад полностью: правила и службу?", "Каскад удалён", ["cascade", "remove"]), "btn-danger")));
});

route(/^\/tunnels\/cascade\/add$/, async (ctx) => {
  let proto = "udp";
  const protoBox = h("div", { class: "chips" });
  const drawP = () => protoBox.replaceChildren(...[["udp", "UDP"], ["tcp", "TCP"], ["both", "UDP и TCP"]].map(([v, l]) =>
    h("button", { class: "chip" + (proto === v ? " on" : ""), onclick: () => { proto = v; drawP(); } }, l)));
  drawP();
  const pin = h("input", { type: "number", min: 1, max: 65535, placeholder: "51820" });
  const dst = h("input", { placeholder: "5.6.7.8", inputmode: "decimal", autocomplete: "off" });
  const pout = h("input", { type: "number", min: 1, max: 65535, placeholder: "тот же" });
  const cm = h("input", { maxlength: 60, placeholder: "например, имя сервера" });
  ctx.put(title("➕ Правило каскада"),
    h("label", {}, "Протокол — UDP для AWG и WireGuard"), protoBox,
    h("label", {}, "Порт на этом сервере"), pin,
    h("label", {}, "Публичный IPv4 сервера назначения"), dst,
    h("label", {}, "Порт на сервере назначения"), pout,
    h("label", {}, "Комментарий (необязательно)"), cm,
    btn("Добавить", (b) => {
      const a = pin.value.trim(), ip = dst.value.trim(), o = pout.value.trim() || a, c = cm.value.trim();
      if (!validPort(a)) return fail(new Error("Порт на этом сервере — число 1-65535"));
      if (!validIp(ip)) return fail(new Error("Нужен IPv4, например 5.6.7.8"));
      if (!validPort(o)) return fail(new Error("Порт назначения — число 1-65535"));
      return quick(b, "Правило добавлено", ["cascade", "add", proto, a, ip, o, ...(c ? [c] : [])], () => back());
    }, "btn-primary btn-block"));
});

// Шифрованный DNS
route(/^\/tunnels\/dns$/, async (ctx) => {
  const r = await callR(["dns", "status"]);
  const d = r.data || {}, inst = d.installed;
  const norm = (s) => (s || "").split(/[\s,]+/).filter(Boolean).join(" ");
  const cur = norm(d.upstream);
  const manual = !!cur && !(d.presets || []).some((p) => norm(p.names) === cur);
  async function off(b) {
    const v = await sheet("Выключить шифрованный DNS? Клиенты вернутся к DNS из своих конфигов.",
      [{ label: "⏹ Выключить", value: "off" }, { label: "🗑 Удалить совсем, с dnscrypt-proxy", value: "purge", cls: "bad" }]);
    if (v) await quick(b, "DNS выключен", ["dns", "remove", ...(v === "purge" ? ["purge"] : [])]);
  }
  ctx.put(title("🔐 Шифрованный DNS"), hint("Запросы клиентов AWG и WG + обфускатора идут через dnscrypt-proxy по DoH, DoT (853) закрыт."),
    logCard(r.log),
    inst ? [h("h2", {}, "Резолверы"),
      h("div", { class: "card list" }, (d.presets || []).map((p) => h("div", { class: "item", onclick: () =>
        (norm(p.names) === cur ? null : quick(null, "Резолверы изменены", ["dns", "upstream", p.names])) },
      h("div", { class: "radio" + (norm(p.names) === cur ? " on" : "") }),
      h("div", { class: "main" }, h("div", { class: "title" }, p.label), h("div", { class: "sub" }, p.names)))),
      h("div", { class: "item", onclick: () => go("/tunnels/dns/manual") }, h("div", { class: "radio" + (manual ? " on" : "") }),
        h("div", { class: "main" }, h("div", { class: "title" }, "✏️ Вручную…"),
          h("div", { class: "sub" }, manual ? cur : "имена из public-resolvers"))))] : null,
    h("div", { class: "actions" },
      !inst ? btn("▶️ Включить", () => runJob(ctx, "Шифрованный DNS", ["dns", "install"]), "btn-primary") : null,
      !inst ? btn("⚠️ Принудительно", () => jobAsk(ctx, "Если на сервере работает свой DNS (Pi-hole, Unbound, bind), "
        + "перехват уведёт клиентов мимо него. Включить всё равно?", "Шифрованный DNS", ["dns", "install", "force"])) : null,
      inst ? btn("🔄 Перезапустить", (b) => quick(b, "DNS перезапущен", ["dns", "restart"])) : null,
      btn("📜 Журнал", () => go("/log/dns")),
      inst ? btn("⏹ Выключить", off, "btn-danger") : null),
    inst ? null : hint("«Принудительно» — если на сервере уже работает свой DNS (Pi-hole, Unbound, bind)"));
});

route(/^\/tunnels\/dns\/manual$/, async (ctx) => {
  const d = (await call("dns", "status")) || {};
  const names = h("input", { value: (d.upstream || "").split(/[\s,]+/).filter(Boolean).join(", "), placeholder: "cloudflare, google",
    autocapitalize: "off", autocomplete: "off" });
  const picked = () => names.value.split(/[\s,]+/).filter(Boolean);
  // Популярные — отметкой: нажатие добавляет имя в поле или убирает его
  const pop = (d.popular || []).map((p) => {
    const mark = h("div", { class: "check" });
    const sync = () => { const on = picked().includes(p.name); mark.className = "check" + (on ? " on" : ""); mark.replaceChildren(...(on ? [icon("check")] : [])); };
    sync();
    return { sync, row: h("div", { class: "item", onclick: () => {
      const l = picked(), i = l.indexOf(p.name);
      if (i >= 0) l.splice(i, 1); else l.push(p.name);
      names.value = l.join(", ");
      pop.forEach((x) => x.sync());
    } }, mark, h("div", { class: "main" }, h("div", { class: "title mono wrap" }, p.name), h("div", { class: "sub" }, p.label))) };
  });
  names.addEventListener("input", () => pop.forEach((x) => x.sync()));
  ctx.put(title("✏️ Резолверы"),
    h("label", {}, "Имена через запятую — из списка public-resolvers (github.com/DNSCrypt/dnscrypt-resolvers). Подходят только DoH."), names,
    pop.length ? h("details", { class: "card list", style: "margin-top:10px" },
      h("summary", { style: "padding:12px 14px" }, "Популярные резолверы (DoH) — " + pop.length), pop.map((x) => x.row)) : null,
    btn("Сохранить", (b) => {
      const v = picked().join(",");
      if (!v) return fail(new Error("Укажи хотя бы одно имя"));
      if (!/^[A-Za-z0-9._,-]+$/.test(v)) return fail(new Error("Допустимы латиница, цифры, точка, дефис и запятая"));
      return quick(b, "Резолверы изменены", ["dns", "upstream", v], () => back());
    }, "btn-primary btn-block"));
});

// Внешняя ссылка — браузером Telegram, не внутри панели
function openUrl(url) {
  if (tg && tg.openLink) tg.openLink(url); else window.open(url, "_blank", "noopener");
}
const extLink = (url, text) => h("a", { href: url, onclick: (ev) => { ev.preventDefault(); openUrl(url); } }, text || url);

// ── Диагностика ───────────────────────────────────────────
// РФ напрямую: клиенты в туннеле ходят к сетям России мимо него. Список качает и проверяет awg2
const RUD_LISTS = { direct: ["Всегда напрямую", "мимо туннеля, даже если адреса нет в сетях России"],
  tunnel: ["Всегда через туннель", "в туннель, даже если адрес в сетях России"] };
// Сервер не в России: «РФ напрямую» светит адрес входа российским приложениям
const rudAbroad = (cc) => `Сервер не в России (${cc}): российские сайты и приложения увидят адрес сервера, к которому `
  + "подключаются клиенты, — зарубежные адреса блокируют как раз за это. «РФ напрямую» — для сервера в России; зарубежному — «РФ мимо VPN» (Сервер).";
route(/^\/tunnels\/rudirect$/, async (ctx) => {
  const d = (await call("rudirect", "status")) || {};
  const on = !!d.enabled;
  function listBox(kind) {
    const items = d[kind] || [], [name, what] = RUD_LISTS[kind];
    const inp = h("input", { placeholder: "1.2.3.4, 1.2.3.0/24 или bank.ru", autocapitalize: "off", autocomplete: "off",
      "aria-label": name, style: "flex:1;min-width:0" });
    const add = btn("➕ Добавить", (b) => {
      const v = inp.value.trim();
      if (!v || /\s/.test(v)) return fail(new Error("Нужен один адрес, подсеть или домен"));
      return quick(b, "Добавлено", ["rudirect", "add", kind, v]);
    });
    add.style.flex = "none"; add.style.whiteSpace = "nowrap";
    return [h("h2", {}, name + (items.length ? " · " + items.length : "")),
      hint("Адрес, подсеть или домен (можно ссылкой) — " + what + ". Домен перечитывается раз в час: адреса сайтов меняются."),
      items.length ? h("div", { class: "card list", "data-name": "rud-" + kind }, items.map((a) => h("div", { class: "item", onclick: (ev) =>
        quickAsk(ev.currentTarget, `Убрать ${a} из списка «${name}»?`, "Убрано", ["rudirect", "del", kind, a]) },
      h("div", { class: "main" }, h("div", { class: "title mono wrap" }, a)), h("div", { class: "side bad" }, icon("x"))))) : null,
      h("div", { class: "row", style: "gap:8px;margin-top:8px" }, inp, enterTo(add, inp)),
      items.length > 1 ? h("div", { class: "actions" }, btn("🧹 Очистить", (b) => quickAsk(b,
        `Очистить список «${name}»?`, "Список очищен", ["rudirect", "del", kind, "all"]))) : null];
  }
  ctx.put(title("РФ напрямую"),
    hint("Клиенты в туннеле (WARP, Xray, tun2socks, exit-ноды) ходят к сайтам России мимо него — прямо с сервера. "
      + "Полезно, когда сервер в России, а выход за границей: банки и госсервисы видят российский адрес, а выход не тратится на них."),
    h("div", { class: "card", "data-name": "rudirect-status" },
      kv("Статус", !on ? h("span", { class: "muted" }, "○ выключено") : d.active ? h("span", { class: "ok" }, "● включено")
        : h("span", { class: "warn" }, "▲ правило не на месте")),
      on ? kv("Сетей России", num(d.ru)) : null,
      on ? kv("Мимо туннеля", num(d.packets) + " пакетов · " + fmtBytes(d.bytes)) : null,
      kv("Свои", `напрямую ${(d.direct || []).length} · через туннель ${(d.tunnel || []).length}`),
      d.updated ? kv("Список", fmtTime(d.updated) + (d.src ? " · " + d.src : "")) : null,
      d.error ? h("div", { class: "small warn" }, "▲ " + d.error) : null,
      d.xray_ru ? h("div", { class: "small muted" }, "У Xray своё «РФ напрямую» (по доменам) — работает вместе с этим.") : null,
      on && d.abroad ? h("div", { class: "small warn", "data-name": "rud-abroad", style: "padding-top:6px" }, "▲ " + rudAbroad(d.abroad)
        + " Страна определена неверно — выбери её флагом в шапке.") : null),
    h("div", { class: "actions" },
      on ? btn("⏹ Выключить", (b) => quickAsk(b, "Выключить? Правило снимается — клиенты в туннеле снова пойдут через него ко всем "
        + "сайтам. Свои списки сохранятся.", "РФ напрямую выключено", ["rudirect", "off"]))
        : btn("✅ Включить", (b) => quickAsk(b, (d.abroad ? "⚠️ " + rudAbroad(d.abroad) + "\n\n" : "")
          + "Включить? Клиенты в туннеле пойдут к сайтам России с адреса сервера, а не выхода "
          + "туннеля. Выключить можно здесь или в боте.", "РФ напрямую включено", ["rudirect", "on"]), "btn-primary"),
      on ? btn("🔄 Обновить список", (b) => quick(b, "Список обновлён", ["rudirect", "update"])) : null,
      on ? btn("🛠 Починить", (b) => quick(b, "Правила на месте", ["rudirect", "repair"])) : null,
      btn("🧭 Куда идёт адрес", () => go("/diag/route")),
      btn("📜 Журнал", () => go("/log/rudirect"))),
    h("h2", {}, "✈️ Telegram"),
    hint("Если через туннель Telegram висит на «Соединение…», а с сервера работает (WARP с сервера в России выходит в "
      + "российской точке Cloudflare), — «Напрямую»: клиенты в туннеле пойдут в Telegram с адреса сервера."),
    h("div", { class: "card", "data-name": "rud-tg" },
      h("div", { class: "chips rchips" }, [["off", "Через туннель"], ["on", "Напрямую"]].map(([v, l]) => {
        const cur = !!d.tg === (v === "on");
        return h("button", { class: cur ? "on" : null, "data-v": v, onclick: (ev) => (cur ? null
          : quick(ev.currentTarget, v === "on" ? "Telegram напрямую" : "Telegram — через туннель", ["rudirect", "tg", v])) }, l);
      })),
      !on && d.tg ? h("div", { class: "small muted", style: "margin-top:6px" }, "Заработает, когда включишь «РФ напрямую».") : null),
    listBox("direct"), listBox("tunnel"),
    hint("Список сетей России — ipverse (данные RIPE), обновляется раз в сутки. Клиенты без туннеля и трафик самого сервера "
      + "не трогаются."));
});

// Если туннель упал: «напрямую» (как было) или «блокировать» — на каждый туннель
const failState = (x) => (!x.enabled ? ["○ выключен", "muted"] : x.up ? ["● работает", "ok"]
  : x.held ? ["▲ упал — клиенты ждут его без интернета", "bad"]
    : ["▲ не работает" + (x.mode !== "block" ? " — клиенты идут напрямую" : ""), "warn"]);
route(/^\/tunnels\/fail$/, async (ctx) => {
  const rows = (await call("tunnels", "fail", "list")) || [];
  async function set(b, x, mode) {
    if (mode === "block" && x.enabled && !x.up && !await confirmTg(`${x.label} сейчас не работает. В режиме «блокировать» его `
      + "клиенты сразу останутся без интернета (кроме «РФ напрямую»), пока он не поднимется. Включить?")) return;
    await quick(b, `${x.label}: ${mode === "block" ? "блокировать" : "напрямую"}`, ["tunnels", "fail", "set", x.name, mode]);
  }
  ctx.put(title("🪂 Если туннель упал"),
    hint("Что делать клиентам туннеля, когда он упал: не отвечает, служба остановилась, сервер перезагрузился, а туннель "
      + "не поднялся."),
    h("div", { class: "card" },
      h("div", { class: "small", style: "padding:4px 0" }, h("b", {}, "Напрямую"),
        " — как было: клиенты идут с адреса сервера, интернет не пропадает."),
      h("div", { class: "small", style: "padding:4px 0" }, h("b", {}, "Блокировать"),
        " — ждут туннель без интернета (кроме «РФ напрямую»): адрес сервера не засветится. Вернётся туннель — вернётся и интернет.")),
    rows.map((x) => {
      const [st, cls] = failState(x);
      return h("div", { class: "card", "data-name": "fail-" + x.name },
        h("div", { class: "row", style: "justify-content:space-between;gap:8px;flex-wrap:wrap" }, h("b", {}, x.label),
          h("span", { class: "small " + cls }, st)),
        h("div", { class: "chips rchips", style: "margin-top:8px" }, [["direct", "Напрямую"], ["block", "Блокировать"]].map(([v, l]) =>
          h("button", { class: x.mode === v ? "on" : null, "data-v": v,
            onclick: (ev) => (x.mode === v ? null : set(ev.currentTarget, x, v)) }, l))));
    }),
    h("div", { class: "actions" },
      rows.some((x) => x.mode === "block") ? btn("↪️ Всем напрямую", (b) => quickAsk(b, "Всем туннелям — «напрямую», как было? "
        + "Удержанные клиенты сразу пойдут с адреса сервера.", "Все туннели: напрямую", ["tunnels", "fail", "set", "all", "direct"])) : null,
      btn("📜 Журнал", () => go("/log/tunfail"))),
    hint("Выключенный руками туннель (кнопкой или «Всё напрямую») отпускает клиентов в любом режиме. Сторож раз в минуту держит "
      + "клиентов включённого, но не поднявшегося туннеля — в том числе после перезагрузки сервера."));
});

// Куда идёт адрес: решение ядра для клиента и адреса — туннель, напрямую,
// «РФ напрямую», удержан упавшим туннелем, отброшен «VK и Max»
const ROUTE_KIND = { warp: ["●", "ok"], xray: ["●", "ok"], t2s: ["●", "ok"], exit: ["●", "ok"], direct: ["○", ""],
  rudirect: ["🇷🇺", ""], held: ["▲", "bad"], drop: ["✕", "warn"], blocked: ["⛔", "bad"], none: ["▲", "warn"] };
route(/^\/diag\/route(?:\/([^/]+))?$/, async (ctx, who) => {
  const names = ((await call("clients", "list")) || []).map((c) => c.name);
  who = who ? decodeURIComponent(who) : "";
  const sel = h("select", { "aria-label": "Клиент", style: "flex:1;min-width:0" },
    names.map((n) => h("option", { value: n, selected: n === who ? true : null }, n)));
  const inp = h("input", { placeholder: "1.1.1.1, ya.ru или ссылка", autocapitalize: "off", autocomplete: "off",
    "aria-label": "Адрес", style: "flex:1;min-width:0" });
  const out = h("div", { "data-name": "route-result" });
  const check = btn("🧭 Проверить", (b) => {
    const v = inp.value.trim();
    if (!v || /\s/.test(v)) return fail(new Error("Нужен один адрес, домен или ссылка"));
    return busy(b, async () => {
      const d = (await call("diag", "route", sel.value, v)) || {};
      const rows = d.rows || [], kinds = rows.map((x) => x.kind);
      const tips = [kinds.includes("held") ? "Вернуть интернет: поднять туннель или «Если туннель упал» → Напрямую." : null,
        rows.some((x) => x.kind === "rudirect" && !/Telegram/.test(x.note || "")) ? "Пустить адрес через туннель: «РФ напрямую» → Всегда через туннель." : null,
        rows.some((x) => x.kind === "rudirect" && /Telegram/.test(x.note || "")) ? "Telegram через туннель: «РФ напрямую» → Telegram → «Через туннель»." : null,
        rows.some((x) => x.kind === "direct" && /не в туннеле/.test(x.note || "")) ? "Пустить клиента в туннель: карточка клиента → маршрут." : null,
        kinds.includes("blocked") ? "Клиент заблокирован: срок или лимит трафика — карточка клиента." : null].filter(Boolean);
      out.replaceChildren(...[h("div", { class: "card" },
        kv("Клиент", h("span", { class: "mono" }, d.client + (d.ip ? " · " + d.ip : ""))),
        kv("Адрес", h("span", { class: "mono wrap" }, d.input || v)),
        rows.map((x) => { const [m, cls] = ROUTE_KIND[x.kind] || ["•", ""];
          return h("div", { style: "padding:6px 0", "data-kind": x.kind }, h("div", { class: cls }, m + " ", h("span", { class: "mono" }, x.ip)),
            h("div", { class: "small muted wrap" }, x.note)); })),
      ...tips.map((t) => hint(t)),
      h("div", { class: "actions" },
        kinds.includes("held") ? btn("🪂 Если туннель упал", () => go("/tunnels/fail")) : null,
        kinds.includes("rudirect") ? btn("🇷🇺 РФ напрямую", () => go("/tunnels/rudirect")) : null,
        btn("👤 Карточка клиента", () => go("/client/" + encodeURIComponent(d.client || sel.value))))]);
    });
  });
  check.style.flex = "none"; check.style.whiteSpace = "nowrap";
  ctx.put(title("🧭 Куда идёт адрес"),
    hint("Через какой туннель клиент ходит на адрес или сайт — решение самого ядра: с «РФ напрямую», удержанием упавшего туннеля и «VK и Max». Ничего не меняет."),
    names.length ? [h("div", { class: "row", style: "gap:8px" }, sel),
      h("div", { class: "row", style: "gap:8px;margin-top:8px" }, inp, enterTo(check, inp)), out]
      : h("div", { class: "card empty" }, "Клиентов нет."));
  if (!who) sel.focus(); else inp.focus();
});

// ── Скорость панели ───────────────────────────────────────
const msFmt = (ms) => (ms >= 1000 ? (ms / 1000).toFixed(ms >= 10000 ? 0 : 1).replace(".", ",") + " с" : Math.round(ms) + " мс");
const msCls = (ms) => (ms >= 2000 ? "bad" : ms >= 700 ? "warn" : "ok");
const msSpan = (ms) => h("span", { class: "mono " + msCls(ms) }, msFmt(ms));
function perfVerdict(one, wall) {
  if (one >= 800) return "Каждый вызов awg2 обходится дорого: сервер медленно запускает скрипт. Поможет меньше вызовов на экран (пакетный вызов).";
  if (wall >= one * 3 && wall >= 1500) return "Вызовы мешают друг другу: на сервере мало ядер или он занят. Поможет меньше одновременных вызовов.";
  if (wall >= 1500) return "Обзор открывается заметно долго — поможет показ прошлых данных сразу.";
  return "Сервер отвечает быстро.";
}
function perfReport(d, run) {
  const s = d.sys || {}, out = [];
  out.push(`AWG Toolza ${S.version || "?"} · ядер ${s.cpus || "?"} · нагрузка ${(s.load || []).join(" / ") || "?"} · память ${s.mem_free || "?"}/${s.mem_total || "?"} МБ`);
  if (run) {
    out.push(`Один вызов awg2: ${run.one} мс · обзор разом (${run.rows.length} вызовов, мимо кэша): ${run.wall} мс`);
    out.push("  " + run.rows.map((r) => `${r.cmd} ${r.ms}`).join(" · "));
  }
  const ea = PERF.each;
  if (ea) {
    out.push(`По одному (сумма ${ea.sum} мс): ` + ea.rows.map((r) => `${r.cmd} ${r.ms}`).join(" · "));
    if (ea.prof) {
      out.push(`  ${ea.prof.cmd} по трассировке ${ea.prof.total} мс: ` + ea.prof.funcs.slice(0, 10).map((f) => `${f.fn} ${f.ms}`).join(" · "));
      out.push("  шаги: " + ea.prof.steps.slice(0, 8).map((s) => `${s.cmd}@${s.fn} ${s.ms}`).join(" · "));
    }
  }
  if (PERF.nav.length) out.push("Экраны: " + PERF.nav.slice(0, 10).map((n) => `${n.what} ${n.first}/${n.full} мс (${n.calls})`).join(" · "));
  if ((d.stats || []).length) out.push("awg2 с запуска бота: " + d.stats.slice(0, 10).map((r) => `${r.cmd} ${r.n}×${r.avg} (макс ${r.max})`).join(" · "));
  return out.join("\n");
}
route(/^\/diag\/perf$/, async (ctx) => {
  const d = await post("/api/perf");
  const s = d.sys || {};
  let run = null;
  const res = h("div", { "data-name": "perf-run" });
  const drawRun = () => res.replaceChildren(...(run ? [
    h("div", { class: "card" },
      kv("Один вызов awg2", msSpan(run.one)),
      kv(`Обзор разом · ${run.rows.length} вызовов`, msSpan(run.wall)),
      h("div", { class: "muted small", style: "margin-top:8px" }, perfVerdict(run.one, run.wall))),
    h("div", { class: "card" }, run.rows.map((r) => kv(r.cmd, r.ok ? msSpan(r.ms) : h("span", { class: "muted" }, msFmt(r.ms) + " · ошибка"))))] : []));
  const go2 = btn("▶️ Замерить", (b) => busy(b, async () => {
    run = (await post("/api/perf/run", {}, false, 200000)); drawRun(); haptic();
  }), "btn-primary btn-block");
  // По одному: сколько стоит каждая команда сама и где время у самой долгой
  const each = h("div", { "data-name": "perf-each" });
  const drawEach = () => { const e = PERF.each; each.replaceChildren(...(e ? [
    h("h2", {}, `По одному · всего ${msFmt(e.sum)}`),
    h("div", { class: "card" }, e.rows.map((r) => kv(r.cmd, r.ok ? msSpan(r.ms) : h("span", { class: "muted" }, msFmt(r.ms) + " · ошибка")))),
    e.prof ? h("div", { class: "card", "data-name": "perf-prof" },
      h("b", {}, `Где время у ${e.prof.cmd}`),
      h("div", { class: "muted small", style: "margin:4px 0 6px" }, "По трассировке: она сама замедляет в 1,5–2 раза, важен порядок. Функции — вместе с тем, что они вызывают."),
      e.prof.funcs.slice(0, 10).map((f) => kv(f.fn, msSpan(f.ms))),
      h("div", { class: "muted small", style: "margin:8px 0 4px" }, "Самые долгие шаги"),
      e.prof.steps.slice(0, 8).map((s) => kv(`${s.cmd} · ${s.fn}`, msSpan(s.ms)))) : null] : [])); };
  drawEach();
  const go3 = btn("🔬 По одному", (b) => busy(b, async () => {
    PERF.each = await post("/api/perf/run", { mode: "each" }, false, 300000); drawEach(); haptic();
  }), "btn-block");
  const mins = Math.floor((s.up || 0) / 60);
  ctx.put(title("⚡ Скорость панели"),
    h("div", { class: "muted small", style: "margin:0 4px 6px" }, "Сколько думает сервер и сколько ждёт экран. «Замерить» вызывает то же, что обзор при открытии, разом и мимо кэша."),
    h("div", { class: "card", "data-name": "perf-sys" },
      kv("Ядер процессора", String(s.cpus || "?")),
      kv("Нагрузка за 1 / 5 / 15 мин", (s.load || []).join(" / ") || "?"),
      kv("Память свободно / всего", s.mem_total ? `${s.mem_free} / ${s.mem_total} МБ` : "?"),
      kv("Бот работает", mins >= 60 ? `${Math.floor(mins / 60)} ч ${mins % 60} мин` : `${mins} мин`)),
    res, go2, each, go3,
    h("h2", {}, "Экраны на этом устройстве"),
    PERF.nav.length ? h("div", { class: "card", "data-name": "perf-nav" }, PERF.nav.map((n) =>
      kv(`${n.what}${n.snap ? " · снимок" : ""}`, h("span", {}, msSpan(n.first), h("span", { class: "muted" }, ` · всё ${msFmt(n.full)} · ${n.calls} запр.`)))))
      : h("div", { class: "card empty" }, "Открой несколько экранов — здесь появится, сколько каждый ждал данные."),
    h("h2", {}, "Вызовы awg2 с запуска бота"),
    (d.stats || []).length ? h("div", { class: "card", "data-name": "perf-stats" }, d.stats.slice(0, 15).map((r) =>
      kv(r.cmd, h("span", {}, msSpan(r.avg), h("span", { class: "muted" }, ` · ${r.n}× · макс ${msFmt(r.max)}${r.hits ? ` · кэш ${r.hits}` : ""}`)))))
      : h("div", { class: "card empty" }, "Вызовов ещё не было."),
    h("button", { class: "btn-block", "data-name": "perf-copy", onclick: () => copy(perfReport(d, run)) }, icon("copy"), "Скопировать отчёт"));
});

route(/^\/diag$/, async (ctx) => {
  const r = await callR(["diag", "status"]);
  ctx.put(title("🩺 Диагностика"), logCard(r.log),
    btn("🔄 Обновить сводку", () => render(), "btn-block"),
    h("h2", {}, "Проверки"),
    h("div", { class: "card list" },
      menuItem("🌍 Домены мимикрии: мир", "какие домены пула отвечают отсюда", () => runJob(ctx, "Домены мимикрии (мир)", ["diag", "domains", "world"])),
      menuItem("📍 Домены мимикрии: Россия", "пул для серверов в РФ", () => runJob(ctx, "Домены мимикрии (Россия)", ["diag", "domains", "ru"])),
      menuItem("🎯 Тест мимикрии", "захват первых пакетов клиента", () => go("/diag/sniff")),
      menuItem("🔍 DPI у клиента", "проверка со стороны клиента", () => go("/diag/dpi")),
      menuItem("🧭 Куда идёт адрес", "через какой туннель клиент ходит на сайт", () => go("/diag/route")),
      menuItem("⚡ Скорость панели", "сколько думает сервер и сколько ждёт экран", () => go("/diag/perf"))),
    h("h2", {}, "Ещё"),
    h("div", { class: "card list" },
      menuItem("📜 Журналы служб", "последние строки журнала", () => go("/diag/logs")),
      menuItem("🧩 Модуль ядра", "версии, пересборка, откат", () => go("/server/module"))));
});

route(/^\/diag\/logs$/, async (ctx) => {
  ctx.put(title("📜 Журналы"),
    h("div", { class: "card list" }, Object.entries(LOGS).map(([name, label]) => menuItem(label, name, () => go("/log/" + name)))));
});

route(/^\/diag\/sniff$/, async (ctx) => {
  const rows = (await call("diag", "sniff-list")) || [];
  async function listen(name) {
    if (!await confirmTg(`На устройстве ${name} отключись от VPN. Нажми OK — и в течение 20 секунд подключись снова.`)) return;
    await runJob(ctx, `Тест мимикрии: ${name}`, ["diag", "sniff", name], null, { onBack: back });
  }
  ctx.put(title("🎯 Тест мимикрии"),
    hint("Сервер 20 секунд слушает первые пакеты клиента и проверяет, видны ли пакеты мимикрии и на что они похожи."),
    rows.length ? [h("h2", {}, "Клиент"),
      h("div", { class: "card list" }, rows.map((c) =>
        menuItem(c.name, (c.endpoint || "").replace(/:\d+$/, ""), () => listen(c.name))))]
      : [h("div", { class: "card empty" }, "Нет клиентов, которые уже подключались. Подключись с устройства и обнови."),
        btn("🔄 Обновить", () => render(), "btn-block")]);
});

const DPI_CMD = {
  docker: "docker run --rm -it --pull=always ghcr.io/runnin4ik/dpi-detector:latest",
  python: "git clone https://github.com/Runnin4ik/dpi-detector.git\ncd dpi-detector && python -m pip install -r requirements.txt && python dpi_detector.py",
};
route(/^\/diag\/dpi$/, async (ctx) => {
  const code = (text) => h("pre", { style: "cursor:pointer", onclick: () => copy(text) }, text);
  ctx.put(title("🔍 DPI у клиента"),
    hint("Запускать на устройстве клиента, не на сервере. Нажми на команду — она скопируется."),
    h("label", {}, "Docker"), code(DPI_CMD.docker),
    h("label", {}, "Python"), code(DPI_CMD.python),
    hint(["Windows и macOS — готовые сборки в ", extLink("https://github.com/Runnin4ik/dpi-detector/releases", "Releases"), "."]),
    h("h2", {}, "Что делать с результатом"),
    h("div", { class: "card small" },
      h("div", {}, "• рабочий у провайдера клиента домен → домен мимикрии (карточка клиента → Мимикрия)"),
      h("div", {}, "• подмена DNS / перехват UDP 53 → Туннели → Шифрованный DNS"),
      h("div", {}, "• обрыв после первых КБ → профиль «AmneziaVPN» и короче I1-I5")),
    hint("Сторонний проект (MIT), awg2 его не ставит."));
});

// ── Бэкапы ────────────────────────────────────────────────
const BACKUP_MAX = 20 * 1024 * 1024;
// «20260930_035321» из метаданных бэкапа → «30.09.2026 03:53»
const fmtStamp = (s) => { const m = /^(\d{4})(\d\d)(\d\d)_(\d\d)(\d\d)/.exec(s || ""); return m ? `${m[3]}.${m[2]}.${m[1]} ${m[4]}:${m[5]}` : s; };
// Отправка бэкапа в чат с отметкой на экране; enc — задан пароль бэкапов (файл зашифрован)
function sendBackup(path, note, enc) {
  note.textContent = WEB ? "⬇️ Скачиваю…" : "📥 Отправляю в чат…";
  return (WEB ? download({ what: "backup", path }) : post("/api/send", { what: "backup", path })).then((r) => {
    const locked = WEB ? enc : !!(r && r.encrypted);
    note.textContent = (WEB ? "✅ Файл скачан." : "✅ Файл — в чате с ботом.")
      + (locked ? " 🔐 Зашифрован паролем бэкапов." : " В нём приватные ключи — храни как пароль.");
    haptic();
  }, (e) => { note.textContent = "❌ " + e.message; });
}

// Пароль бэкапов: им awg2 шифрует файлы, которые уходят с сервера (в чат, скачиванием)
function backupKeyCard(k, owner) {
  const pass = h("input", { type: "password", autocomplete: "new-password", placeholder: "8–128 символов: латиница, цифры, знаки",
    maxlength: "128", "aria-label": "Пароль бэкапов" });
  const pass2 = h("input", { type: "password", autocomplete: "new-password", placeholder: "Ещё раз", maxlength: "128",
    "aria-label": "Пароль бэкапов ещё раз" });
  const save = btn(k.set ? "✏️ Сменить" : "🔐 Задать", (b) => busy(b, async (here) => {
    if (!pass.value) throw new Error("Введи пароль");
    // Ввод не виден — повтор ловит опечатку: её потом не исправить
    if (pass.value !== pass2.value) throw new Error("Пароли не совпадают");
    await callR(["backup", "key", "set"], { stdin: pass.value + "\n" });
    pass.value = pass2.value = "";
    haptic(); toast("✅ Пароль задан. Запиши его — без него зашифрованные бэкапы не открыть", 5000); if (here()) render();
  }), "btn-primary");
  return h("div", { class: "card", "data-name": "backup-key", style: "margin-top:12px" },
    h("div", { class: "kv" }, h("b", {}, "🔐 Пароль бэкапов"), k.set ? pill("задан", "ok") : h("span", { class: "muted small" }, "не задан")),
    owner ? [h("div", { style: "margin-top:8px" }, pass, pass2, h("div", { style: "margin-top:8px" }, enterTo(save, pass, pass2))),
      k.set ? btn("🗑 Убрать пароль", (b) => quickAsk(b, "Убрать пароль? Новые файлы бэкапов будут уходить с сервера без "
        + "шифрования. Уже зашифрованные открываются только прежним паролем.", "Пароль убран", ["backup", "key", "clear"]), "btn-block") : null]
      : null,
    hint("Файлы бэкапов, которые уходят с сервера (в чат, автобэкап, скачивание), шифруются паролем (AES-256); бэкапы в "
      + "~/awg_backup остаются как есть. На этом сервере зашифрованный восстанавливается без пароля, на другом — его спросят. "
      + `На компьютере: openssl enc -d -aes-256-cbc -pbkdf2 -iter ${k.iter || 200000} -md sha256 -in ФАЙЛ.enc -out бэкап.tar.gz. `
      + "Забудешь пароль — зашифрованные файлы не открыть." + (owner ? "" : " Задаёт пароль владелец.")));
}
async function uploadBackup(file) {
  if (file.size > BACKUP_MAX) throw new Error("Файл больше 20 МБ — это не бэкап awg2");
  const r = await fetch(url("/api/backup/upload"), { method: "POST", body: file, credentials: "same-origin",
    headers: WEB ? { "Content-Type": "application/octet-stream" }
      : { Authorization: "tma " + (tg ? tg.initData : ""), "Content-Type": "application/octet-stream" } })
    .catch(() => { throw new Error("Нет связи с сервером"); });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || d.ok === false) throw new Error(d.error || `HTTP ${r.status}`);
  if (!d.path) throw new Error("Ответ сервера оборван — загрузи файл ещё раз");
  return d.path;
}

// Автобэкап: «ежедневно · хранить 7 · последний 02.10 04:00»
const BACKUP_MODES = [["off", "Выкл"], ["day", "Каждый день"], ["week", "Раз в неделю"]];
function autoLine(b) {
  if (b.mode === "off") return "выключен";
  const mode = { day: "ежедневно", week: "еженедельно" }[b.mode];
  return `${mode} · хранить ${b.keep} · последний ${b.last ? fmtTime(b.last) : "ещё не было"}` + (b.error ? ` · ⚠️ ${b.error}` : "");
}
function autoBackupCard(a, redraw) {
  const b = a.backup;
  const set = (body, msg) => busy(null, async () => {
    const r = await post("/api/alerts", body);
    haptic(); if (msg) toast(msg, 3000);
    redraw(r);
  });
  // Веб-панель без Telegram-бота: присылать некому — настройки не показываем
  return h("div", { class: "card", "data-name": "autobackup", style: "margin-top:12px" },
    h("div", { class: "kv" }, h("b", {}, "Автобэкап"), h("span", { class: "muted small" }, autoLine(b))),
    a.owner && !noBot() ? [
      segText(BACKUP_MODES, b.mode, (m) => set({ backup_mode: m }, m === "off" ? "Автобэкап выключен" : "Первый автобэкап придёт в чат в течение пары минут")),
      h("div", { class: "row", style: "gap:8px;align-items:center;margin-top:8px" }, h("span", { class: "muted small" }, "Хранить на сервере:"),
        segText([3, 7, 14, 30].map((n) => [n, String(n)]), b.keep, (n) => set({ backup_keep: n }))),
      b.mode !== "off" && !WEB ? h("button", { class: "btn-block", style: "margin-top:8px", onclick: (ev) => busy(ev.currentTarget, async () => {
        toast("Делаю автобэкап…", 4000);
        const r = await post("/api/alerts", { backup_now: true });
        redraw(r); haptic();
        toast({ done: "💾 Автобэкап — в чате", busy: "⏳ Идёт другая операция — повтори, когда она закончится",
          fail: "❌ Автобэкап не удался — причина в чате, повтор через час" }[r.backup_now] || "Автобэкап не сделан", 4000);
      }) }, "💾 Сделать сейчас") : null,
    ] : null,
    hint((WEB ? "Автобэкап присылает Telegram-бот" + (S.me && S.me.tg_bot ? "" : " — он не установлен") + ". " : "")
      + "Полный бэкап по расписанию — файлом в чат, только владельцам: в нём приватные ключи. "
      + `Из автобэкапов на сервере остаются последние ${b.keep || 7}, сделанные вручную не трогаются.`));
}

route(/^\/backup$/, async (ctx) => {
  // S.me — после главной; открыли «Бэкапы» сразу — спросить, владелец ли
  const [rowsAll, alertsInfo, key, me] = await Promise.all([call("backup", "list"), post("/api/alerts").catch(() => null),
    call("backup", "key", "status").catch(() => null), S.me || post("/api/me", ME_BODY).catch(() => null)]);
  const rows = (rowsAll || []).slice(0, 30);
  const autoBox = h("div");
  const drawAuto = (a) => a && autoBox.replaceChildren(autoBackupCard(a, drawAuto));
  drawAuto(alertsInfo);
  // Без accept: на части Android фильтр по типу прячет .tar.gz; что это бэкап, проверит awg2
  const file = h("input", { type: "file", style: "display:none",
    onchange: () => busy(null, async (here) => {
      const f = file.files[0];
      if (!f) return;
      toast("Загружаю " + f.name + "…", 4000);
      S.restore = { path: await uploadBackup(f), name: f.name, up: true };
      if (here()) go("/backup/restore"); else toast("📤 Бэкап загружен — продолжить: раздел «Бэкапы»", 5000);
    }) });
  async function pick(b) {
    const v = await sheet(`${b.full ? "📁" : "🗜"} ${b.name}`, [{ label: TO("📥 Прислать в чат", "⬇️ Скачать"), value: "send" },
      { label: "♻️ Восстановить из него", value: "restore" }]);
    if (v === "send") {
      await busy(null, async () => {
        if (!WEB) toast("📥 Отправляю в чат…", 4000);
        await deliver({ what: "backup", path: b.path }, "✅ Бэкап — в чате с ботом");
      });
    } else if (v === "restore") {
      S.restore = { path: b.path, name: b.name };
      go("/backup/restore");
    }
  }
  ctx.put(title("💾 Бэкапы"),
    hint("Полный бэкап: сервер и клиенты, аккаунт WARP, WG + обфускатор, настройки туннелей. Хранятся в ~/awg_backup на сервере."),
    h("div", { class: "actions" },
      btn("💾 Создать", () => runJob(ctx, "Бэкап", ["backup", "create"], (d) => {
        const note = h("div", { class: "small", style: "margin-top:6px" });
        if (d && d.path) sendBackup(d.path, note, !!(key && key.set));
        return h("div", { class: "card" }, kv("Файл", (d && d.path || "").split("/").pop()), kv("Размер", fmtBytes(d && d.size)), note);
      }), "btn-primary"),
      btn("📤 Из файла", () => file.click())), file,
    // Загружен, но не восстановлен (ушли с экрана или восстановление не удалось) — второй раз не грузить
    S.restore && S.restore.up && !S.restore.run ? h("div", { class: "card list", "data-name": "backup-resume" },
      menuItem("♻️ Продолжить восстановление", "загружен " + S.restore.name, () => go("/backup/restore"))) : null, autoBox, key ? backupKeyCard(key, !!(me && me.owner)) : null,
    h("h2", {}, "На сервере"),
    h("div", { class: "card list" }, rows.length ? rows.map((b) => h("div", { class: "item", onclick: () => pick(b) },
      h("div", { class: "ibox" }, icon(b.full ? "folder" : "file-archive")),
      h("div", { class: "main" }, h("div", { class: "title" }, fmtTime(b.time)),
        h("div", { class: "sub" }, `${b.full ? "полный, каталог" : "архив"} · ${fmtBytes(b.size)}`)),
      h("div", { class: "side" }, icon("chevron-right")))) : h("div", { class: "empty" }, "Бэкапов на сервере нет")),
    (rowsAll || []).length > rows.length ? hint(`Показаны последние ${rows.length} из ${rowsAll.length}; остальные — в ~/awg_backup на сервере.`) : null,
    hint("Полный бэкап лежит каталогом, рядом — его архив. Восстановить можно и из архива прежнего бота и из зашифрованного .enc."));
});

route(/^\/backup\/restore$/, async (ctx) => {
  const rs = S.restore;
  if (!rs || rs.run) return replace("/backup");      // run — восстановление из него уже идёт
  let d;
  try {
    // Пароль к зашифрованному — только в памяти страницы, до запуска восстановления
    d = (await callR(["backup", "inspect", rs.path, ...(rs.pw ? ["pass"] : [])], rs.pw ? { stdin: rs.pw + "\n" } : {})).data || {};
  } catch (e) {
    if (e.rc === 1) rs.up = false;       // это не бэкап — в «Бэкапах» продолжить не предлагаем
    if (e.rc !== 4) throw e;
    const pass = h("input", { type: "password", autocomplete: "off", placeholder: "Пароль бэкапа", "aria-label": "Пароль бэкапа" });
    const open = btn("🔓 Открыть", () => {
      if (!pass.value) return;
      S.restore = Object.assign({}, rs, { pw: pass.value });
      render();
    }, "btn-primary btn-block");
    return ctx.put(title("♻️ Восстановление"),
      h("div", { class: "card", "data-name": "backup-pass" }, kv("Файл", rs.name),
        h("div", { class: "small " + (rs.pw ? "warn" : "muted"), style: "margin:6px 0" }, rs.pw ? "▲ " + e.message
          : "🔐 Бэкап зашифрован, а пароль бэкапов этого сервера к нему не подходит. Введи пароль, которым он зашифрован."),
        pass, h("div", { style: "margin-top:8px" }, enterTo(open, pass))),
      btn("✖️ Отмена", () => { S.restore = null; back(); }, "btn-block"));
  }
  const meta = Object.fromEntries((d.meta || "").split("\n").filter((l) => l.includes("="))
    .map((l) => [l.slice(0, l.indexOf("=")), l.slice(l.indexOf("=") + 1)]));
  const opt = { wgobf: !!d.wgobf, tunnels: !!d.tunnels };
  ctx.put(title("♻️ Восстановление"),
    h("div", { class: "card", "data-name": "backup-inspect" },
      kv("Файл", rs.name + (rs.pw ? " 🔐" : "")),
      meta.timestamp ? kv("Создан", fmtStamp(meta.timestamp)) : null,
      meta.hostname ? kv("Сервер", meta.hostname) : null,
      meta.toolza ? kv("Версия", meta.toolza) : null,
      meta.awg_version ? kv("Протокол", "AWG " + meta.awg_version) : null,
      kv("Клиентов", d.clients || 0),
      kv("WARP", d.warp ? "аккаунт есть" : "нет")),
    h("div", { class: "card warn small" },
      h("div", {}, "Сервер и клиенты восстанавливаются всегда — текущий сервер будет заменён; его awg0.conf сохраняется рядом."),
      h("div", { style: "margin-top:4px" }, "Туннели восстанавливаются выключенными — их включают вручную.")),
    d.wgobf ? switchRow("🛡 Обфускатор", "WG + обфускатор из бэкапа", true, (on) => { opt.wgobf = on; }) : null,
    d.tunnels ? switchRow("🌐 Туннели", "настройки Xray, exit-нод, каскада и DNS", true, (on) => { opt.tunnels = on; }) : null,
    btn("♻️ Восстановить", async () => {
      if (!await confirmTg("Заменить текущий сервер и клиентов данными из бэкапа?")) return;
      // Не удалось (awg2 занят, обрыв) — файл и пароль остаются: «Назад» ведёт к ним же
      rs.run = true;
      const ok = await runJob(ctx, "Восстановление из бэкапа", ["backup", "restore", rs.path, ...["wgobf", "tunnels"].filter((k) => opt[k]),
        ...(rs.pw ? ["pass"] : [])], null, { onBack: (done) => { rs.run = false; return done ? replace("/backup") : render(); }, stdin: rs.pw ? rs.pw + "\n" : undefined });
      rs.run = false;
      if (ok && S.restore === rs) S.restore = null;
    }, "btn-danger btn-block"),
    btn("✖️ Отмена", () => { S.restore = null; back(); }, "btn-block"));
});

// ── Обновление ────────────────────────────────────────────
function updateBot(ctx) {
  return jobAsk(ctx, "Обновить бота из канала обновлений? Он перезапустится, панель подождёт и покажет итог.",
    "Обновление бота", ["bot", "update"], () => [
      hint("Панель уже старая — открой её заново, чтобы загрузилась новая версия."),
      btn("🔄 Открыть панель заново", () => location.reload(), "btn-primary btn-block")]);
}

// Список изменений из CHANGELOG.md канала: «### подзаголовок», **жирный**, `код`,
// пункты «- », остальное — абзацы. Только DOM-узлы — текст из GitHub не идёт в innerHTML
function mdInline(text) {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/).filter(Boolean).map((t) =>
    (t.length > 4 && t.startsWith("**") && t.endsWith("**") ? h("b", {}, t.slice(2, -2))
      : t.length > 2 && t.startsWith("`") && t.endsWith("`") ? h("code", {}, t.slice(1, -1)) : t));
}
function mdBlocks(md) {
  const blocks = [];
  for (const raw of (md || "").split("\n")) {
    const line = raw.trim(), last = blocks[blocks.length - 1], li = raw.match(/^[-•]\s+(.*)$/);
    if (!line || /^-{3,}$/.test(line)) blocks.push(["gap"]);
    else if (/^#{1,6}\s/.test(line)) blocks.push(["h", line.replace(/^#+\s+/, "")]);
    else if (li) blocks.push(["li", li[1].trim()]);
    else if (last && last[0] === "li" && /^\s/.test(raw)) last[1] += " " + line;
    else if (last && last[0] === "p") last[1] += " " + line;
    else blocks.push(["p", line]);
  }
  const out = [];
  let ul = null;
  for (const [kind, text] of blocks) {
    if (kind === "li") {
      if (!ul) out.push(ul = h("ul"));
      ul.append(h("li", {}, mdInline(text)));
    } else {
      ul = null;
      if (kind === "p") out.push(h("p", {}, mdInline(text)));
      if (kind === "h") out.push(h("h4", {}, mdInline(text)));
    }
  }
  return out;
}
function changelogView(c) {
  const secs = c.sections || [];
  if (!secs.length) return [h("div", { class: "muted small" }, "В списке изменений нет раздела для этой версии")];
  const head = c.newer && secs.length > 1 ? `Что нового: ${c.current} → ${secs[0].version}` : `Что нового в ${secs[0].version}`;
  return [h("div", { class: "chlog-h" }, icon("file-text"), head),
    h("div", { class: "chlog" }, secs.map((x) => [
      h("div", { class: "chlog-v" }, x.version, x.title ? h("span", {}, " · " + x.title) : null), mdBlocks(x.body)]))];
}
// Установлена новая версия awg2 — шапка показывает её сразу, не дожидаясь главной
const setVersion = (v) => {
  if (!v || v === S.version) return;
  S.version = v;
  if (S.update === v) S.update = "";
  drawTop();
};
// Версия в канале новее установленной ("" — нет): стрелка ↑ в шапке
const setUpdate = (v) => { v = v || ""; if (v !== (S.update || "")) { S.update = v; drawTop(); } };

route(/^\/update$/, async (ctx) => {
  const [d, me] = await Promise.all([call("update", "status"), post("/api/me", ME_BODY)]);
  const beta = d.channel === "beta", code = d.code || "";
  setVersion(d.version);
  // Одна кнопка «Обновить»: awg2, затем бот и панель — по порядку, одной задачей.
  // Итог проверки меняет на месте только версии и кнопку — экран не моргает
  const avail = h("span"), botAvail = h("span"), updBox = h("div");
  let latest = d.available || "", botNew = d.bot_available || "";
  const upd = () => runJob(ctx, "Обновление AWG Toolza", ["update", "install"], (res) => [
    setVersion((res && res.version) || latest || d.version),
    h("div", { class: "card" }, kv("awg2", (res && res.version) || latest || d.version),
      code ? kv(code === "bot" ? "Бот и панель" : "Панель", (res && res.bot) || botNew || d.bot || "?") : null),
    code ? hint("Эта страница — ещё прежней версии: открой панель заново, чтобы загрузилась новая.") : null,
    code ? btn("🔄 Открыть панель заново", () => location.reload(), "btn-primary btn-block") : null]);
  const applyLatest = (v, b) => {
    latest = v || ""; botNew = b || "";
    setUpdate(latest);
    avail.replaceChildren(latest ? h("b", { class: "ok" }, "→ " + latest) : h("span", { class: "muted" }, "новее нет"));
    botAvail.replaceChildren(botNew ? h("b", { class: "ok" }, "→ " + botNew) : h("span", { class: "muted" }, "новее нет"));
    const go = btn("⬆️ Обновить", upd, "btn-ok btn-block");
    go.dataset.name = "update-go";
    updBox.replaceChildren(...(latest || botNew ? [go] : []));
  };
  applyLatest(latest, botNew);
  const notes = h("div", { class: "card" }, h("div", { class: "muted small" }, "Загружаю список изменений…"));
  const loadNotes = () => call("update", "changelog").then((c) => {
    if (!ctx.live()) return;
    notes.replaceChildren(...changelogView(c || {}));
    // awg2 сверил CHANGELOG с кэшем проверки и, если тот отстал, спросил канал
    // заново: «Доступна» и кнопка — та же версия, что в списке и что поставится
    if (c && typeof c.available === "string") {
      if (c.available !== latest) applyLatest(c.available, botNew);
    } else if (c && c.newer && !latest) {
      // awg2 старее: в канале новее, а кэш не знает — проверить сейчас
      call("update", "check").then((r) => { if (ctx.live() && r) applyLatest(r.newer ? r.latest : "", r.bot_available); }).catch(() => {});
    }
  })
    .catch(() => { if (ctx.live()) notes.replaceChildren(h("div", { class: "muted small" }, "Список изменений недоступен — нет связи с GitHub")); });
  loadNotes();
  async function check(b) {
    await busy(b, async () => {
      const r = await call("update", "check");
      applyLatest(r.newer ? r.latest : "", r.bot_available);
      haptic();
      const what = [r.newer ? `awg2 ${r.latest}` : "", r.bot_available ? `бот ${r.bot_available}` : ""].filter(Boolean).join(" и ");
      toast(what ? `⬆️ Доступно: ${what}` : `Обновлений нет — в канале ${r.latest}`, 3000);
      loadNotes();
    });
  }
  async function channel(b) {
    const to = beta ? "stable" : "beta";
    if (to === "beta" && !await confirmTg("Бета — ранние сборки: правки приезжают раньше, но могут быть сырыми. Переключиться?")) return;
    await busy(b, async (here) => {
      await call("update", "channel", to);
      chanGen++;
      S.channel = to;
      await call("update", "check").catch(() => null);
      drawTop();
      haptic(); toast(to === "beta" ? "Канал: бета" : "Канал: стабильный"); if (here()) render();
    });
  }
  ctx.put(title("⬆️ Обновление"),
    h("div", { class: "card", "data-name": "versions" },
      kv("awg2", h("span", {}, d.version || "?", " ", avail)),
      code ? kv(code === "bot" ? "Бот и панель" : "Панель", h("span", {}, d.bot || me.bot || "?", " ", botAvail)) : null,
      kv("Канал", beta ? "🧪 бета — ранние сборки" : "стабильный"),
      h("div", { class: "muted small" }, d.repo || "")),
    updBox,
    h("div", { class: "actions" },
      btn("🔎 Проверить", check),
      btn("♻️ Переустановить", () => jobAsk(ctx, "Поставить awg2, бота и панель из канала поверх текущих? Если в канале версия старше — это откат.",
        "Переустановка AWG Toolza", ["update", "install", "force"], (res) => [setVersion(res && res.version),
          code ? btn("🔄 Открыть панель заново", () => location.reload(), "btn-primary btn-block") : null])),
      btn(beta ? "🔀 На стабильный" : "🧪 Бета-канал", channel)),
    hint("«Обновить» — awg2, затем бот и панель, по порядку; панель перезапустится и покажет итог. "
      + "«Переустановить» — всё заново из текущего канала, даже без новой версии."),
    // awg2 старее счётчика поля stats не знает — переключателя нет
    d.stats == null ? null : switchRow("Счётчик установок",
      "Сервер скачивает пустые файлы с GitHub — так видно, сколько серверов с Тулзой. "
        + "Передаются только канал, версия и месяц.",
      !!d.stats, async (on) => {
        await call("update", "stats", on ? "on" : "off");
        toast(on ? "Счётчик установок включён" : "Счётчик установок выключен");
      }),
    notes);
});

// ── WG + обфускатор ───────────────────────────────────────
const wgobfOnline = (c) => c.ago != null && c.ago < 180;
const wgobfPresetLabel = (p) => (p === "main" ? "основной" : p);
const WGOBF_MASKS = [["MEDIA", "MEDIA · видеопоток"], ["STUN", "STUN · звонок"], ["NONE", "NONE · XOR"]];
const wgobfSeen = (c) => (c.ago == null ? pill("не подключался") : wgobfOnline(c) ? pill("онлайн · " + fmtDur(c.ago), "ok")
  : pill(fmtDur(c.ago) + " назад"));
const sendWgobf = (b, name, what) => busy(b, () => deliver({ what, name },
  what === "wgobf" ? "Ссылка, конфиг и файл .conf — в чате с ботом" : "Архив для Linux — в чате с ботом"));

function wgobfInstall(ctx, d) {
  const f = { masking: "STUN", clean: false, dns: 0 };
  const port = h("input", { type: "number", min: 443, max: 65535, placeholder: "случайный" });
  const name = h("input", { placeholder: "client1", maxlength: 32, autocapitalize: "off", autocomplete: "off" });
  // DNS — списком: вариантов больше, чем влезает переключателем
  const dnsSel = h("select", { "aria-label": "DNS клиентов", "data-name": "wgobf-dns", onchange: () => { f.dns = +dnsSel.value; } },
    DNS.map(([l, ips], i) => h("option", { value: i }, `${l} — ${ips}`)));
  const box = h("div");
  const draw = () => box.replaceChildren(
    h("label", {}, "Маскировка у клиентов"),
    segText([["STUN", "STUN · видеозвонок"], ["NONE", "NONE · только XOR"]], f.masking, (v) => { f.masking = v; draw(); }),
    h("label", {}, "DNS клиентов"),
    dnsSel,
    h("label", {}, "UDP-порт обфускатора — 443 или 1024-65535"), port,
    h("label", {}, "Имя первого клиента"), name,
    h("div", { style: "margin-top:10px" }, switchRow("Чистый WG", "пускать и обычный WireGuard без обфускатора (iOS) — его DPI видит",
      f.clean, (on) => { f.clean = on; })));
  draw();
  ctx.put(title("Обфускатор"),
    ecard({ name: "WG + обфускатор", right: pill("не установлен"), meta: [tag("wg-obfuscator " + (d.version || ""))],
      lines: ["отдельный WireGuard за обфускатором — как Phobos"] }),
    hint("AWG не трогает. Клиентам нужен wg-obfuscator рядом с WireGuard: роутер Keenetic (AWG Manager → «Phobos»), "
      + "Linux, Windows, Android — комплект это описывает."),
    box,
    btn("📦 Установить", () => {
      const p = port.value.trim(), n = name.value.trim() || "client1";
      if (p && !awgPortOk(p)) return fail(new Error("Порт — 443 или число 1024-65535"));
      if (!/^[A-Za-z0-9_-]{1,32}$/.test(n)) return fail(new Error("Имя: латиница, цифры, _ и -, до 32"));
      const args = ["wgobf", "install", `masking=${f.masking}`, `clean=${f.clean ? 1 : 0}`, `client=${n}`,
        `dns=${DNS[f.dns][1]}`, ...(p ? [`port=${+p}`] : [])];
      return runJob(ctx, "Установка WG + обфускатор", args, () =>
        btn(`📄 Комплект ${n}`, () => go(`/wgobf/client/${encodeURIComponent(n)}`), "btn-primary btn-block"));
    }, "btn-primary btn-block"));
}

route(/^\/wgobf$/, async (ctx) => {
  // Разом — бот отправит оба одним запуском awg2 (без обфускатора клиентов просто нет)
  const [r, list] = await Promise.all([callR(["wgobf", "status"]), call("wgobf", "clients").catch(() => [])]);
  const d = r.data || {};
  if (!d.installed) return wgobfInstall(ctx, d);
  const rows = list || [];
  const online = rows.filter(wgobfOnline).length;
  const mask = (v) => quick(null, "Маскировка " + v, ["wgobf", "masking", v]);
  const route = d.route || "direct", rk = wgobfSplit(route)[0], idle = wgobfIdle(route, d);
  ctx.put(title("Обфускатор"),
    ecard({ state: d.running ? "on" : "bad", name: "WG + обфускатор", attrs: { "data-name": "wgobf" },
      right: pill(d.running ? "работает" : "остановлен", d.running ? "ok" : "bad"),
      meta: [tag(d.masking || "?", "accent", "drama"), tag(d.clean ? "чистый WG можно" : "только обфускатор", d.clean ? "warn" : ""),
        tag("wg-obfuscator " + (d.version || ""))],
      lines: [h("span", { style: "cursor:pointer", onclick: (ev) => { ev.stopPropagation(); copy(d.endpoint); } },
        d.endpoint || "", " ", icon("copy"))],
      acts: [act("refresh-cw", "Рестарт", (b) => quickAsk(b, "Перезапустить обфускатор? Его клиенты на несколько секунд потеряют "
        + "связь и переподключатся сами.", "Перезапущено", ["wgobf", "restart"])),
        act("key", "Ключ", (b) => quickAsk(b, "Сменить ключ основного профиля? Его клиенты отключатся, пока не получат новый комплект.",
          "Ключ сменён", ["wgobf", "rotate-key"])),
        act("file-text", "Журнал", () => go("/log/wgobf"))] }),
    statGrid([
      [`${online}/${rows.length}`, "Клиенты онлайн", "рукопожатие за 3 минуты"],
      [d.masking || "?", "Маскировка", d.masking === "STUN" ? "под видеозвонок" : "только XOR"],
    ]),
    h("label", {}, "Маскировка у клиентов"),
    segText([["STUN", "STUN · видеозвонок"], ["NONE", "NONE · только XOR"]], d.masking, (v) => (v !== d.masking ? mask(v) : null)),
    h("div", { style: "margin-top:10px" }, switchRow("Чистый WG", "пускать и обычный WireGuard без обфускатора (iOS) — его DPI видит",
      d.clean, (on) => call("wgobf", "clean", on ? "1" : "0"))),
    // IPv6 в туннеле: WireGuard перезапускается — кнопкой с вопросом, а не переключателем
    h("div", { class: "card", "data-name": "wgobf-ipv6" }, kv("IPv6 в туннеле", d.ipv6 ? pill("включён", "ok") : pill("выключен")),
      h("div", { class: "muted small" }, d.ipv6 ? `Клиентам — адрес из ${d.net6} и сайты по IPv6 через сервер; клиентам в туннелях — только IPv4.`
        : d.ipv6_why || "Клиентам — адрес IPv6 и сайты по IPv6 через сервер."),
      d.ipv6 || !d.ipv6_why ? btn(d.ipv6 ? "Выключить IPv6" : "Включить IPv6", (b) => quickAsk(b, d.ipv6
        ? "Выключить IPv6 в туннеле? WireGuard перезапустится, комплекты клиентов перевыпустятся."
        : "Включить IPv6 в туннеле? Клиенты получат адрес IPv6; прежние комплекты (только IPv4) продолжат работать. "
          + "WireGuard перезапустится — клиенты на несколько секунд потеряют связь.",
      d.ipv6 ? "IPv6 выключен" : "IPv6 включён", ["wgobf", "ipv6", d.ipv6 ? "off" : "on"]), "btn-block") : null),
    // Профили обфускации: свой порт, ключ и маскировка (MEDIA — форк Phobos)
    h("h2", { "data-name": "wgobf-presets" }, "Профили обфускации"),
    hint("Профиль — свой порт, ключ и маскировка; все ведут в тот же WireGuard. MEDIA — под видеопоток (обфускатор Phobos). "
      + "Клиенту профиль — в его карточке; ⭐ — профиль новых клиентов."),
    (d.presets || []).map((p) => ecard({ state: p.running ? "on" : "bad", name: wgobfPresetLabel(p.name) + (p.name === d.default ? " ⭐" : ""),
      attrs: { "data-name": "preset-" + p.name }, onopen: () => go("/wgobf/preset/" + encodeURIComponent(p.name)),
      right: pill(p.running ? "работает" : "остановлен", p.running ? "ok" : "bad"),
      meta: [tag(p.masking, "accent", "drama"), p.obfb ? tag("obfuscate-bytes " + p.obfb) : null,
        tag(p.engine === "phobos" ? "Phobos" : "ClusterM")].filter(Boolean),
      lines: [`${p.port}/udp · клиентов: ${p.clients}` + (p.ufw === "closed" ? " · порт закрыт в UFW" : "")] })),
    btn("➕ Новый профиль", () => go("/wgobf/preset-add"), "btn-block"),
    // Выход всех клиентов (и новых): напрямую или через туннель — тот же, что у клиентов AWG;
    // своему клиенту — в его карточке
    h("label", { "data-name": "wgobf-route" }, "Выход клиентов"),
    wgobfPick(d, route, (b, v) => wgobfRouteGo(ctx, b, "all", v, d)),
    wgobfOnBtn(ctx, route, d, true),
    hint((idle ? idle + " — клиенты пока идут напрямую и уйдут туда, когда он включится. "
      : rk === "warp" ? "Через WARP — сайты видят адрес Cloudflare, а не сервера. "
        : rk !== "direct" ? "Сайты видят адрес выхода, а не сервера. " : "")
      + (["warp", "xray", "exits"].some((k) => d[k] && d[k] !== "none") ? "Выбор — для всех клиентов и новых; своему — в его карточке."
        : "Туннели не настроены — сначала Туннели → WARP, Xray или exit-ноды.")),
    h("h2", {}, "Клиенты"),
    btn("➕ Добавить клиента", () => go("/wgobf/add"), "btn-primary btn-block"),
    h("div", { style: "margin-top:10px" }, rows.length ? rows.map((c) => {
      const enc = encodeURIComponent(c.name);
      return ecard({ state: wgobfOnline(c) ? "on" : "", name: c.name, attrs: { "data-name": c.name },
        onopen: () => go(`/wgobf/client/${enc}`), right: wgobfSeen(c),
        lines: [c.ip + (c.rx || c.tx ? ` · ↓ ${fmtBytes(c.rx)} ↑ ${fmtBytes(c.tx)}` : "")
          + (c.preset && c.preset !== "main" ? " · профиль " + c.preset : "")
          + ((c.route || "direct") !== "direct" ? " · " + wgobfRouteLabel(c.route) : "")],
        acts: [act("file-text", "Комплект", () => go(`/wgobf/client/${enc}`)), act(WEB ? "download" : "send", TO("В чат", "Файл"), (b) => sendWgobf(b, c.name, "wgobf")),
          act("trash-2", "Удалить", (b) => quickAsk(b, `Удалить клиента ${c.name}?`, "Клиент удалён", ["wgobf", "del", c.name]), "bad")] });
    }) : h("div", { class: "card empty" }, "Клиентов нет")),
    btn("🗑 Удалить обфускатор", (b) => quickAsk(b, "Удалить WG + обфускатор со всеми его клиентами? AWG не затрагивается; "
      + "архив на всякий случай ляжет в ~/awg_backup.", "Обфускатор удалён", ["wgobf", "remove"]), "btn-danger btn-block"));
});

route(/^\/wgobf\/add$/, async (ctx) => {
  const rows = (await call("wgobf", "clients")) || [];
  const taken = new Set(rows.map((c) => c.name));
  const free = () => randName(taken);
  const name = h("input", { placeholder: "keenetic_home", maxlength: 32, autocapitalize: "off", autocomplete: "off" });
  ctx.put(title("Новый клиент"), hint("Клиент WG + обфускатор — комплект со ссылкой для Keenetic и конфигами."),
    h("label", {}, "Имя — латиница, цифры, _ и -, до 32"),
    h("div", { class: "row" }, name, h("button", { "aria-label": "Случайное имя", title: "Случайное имя", onclick: () => { name.value = free(); } }, icon("dices"))),
    btn("Создать", (b) => {
      const v = name.value.trim() || free();
      if (!/^[A-Za-z0-9_-]{1,32}$/.test(v)) return fail(new Error("Имя: латиница, цифры, _ и -, до 32"));
      if (taken.has(v)) return fail(new Error(`Имя ${v} уже занято`));
      return busy(b, async (here) => {
        await call("wgobf", "add", v);
        haptic(); toast("Клиент создан");
        if (here()) replace(`/wgobf/client/${encodeURIComponent(v)}`);
      });
    }, "btn-primary btn-block"));
});

route(/^\/wgobf\/preset\/([^/]+)$/, async (ctx, name) => {
  const d = (await callR(["wgobf", "status"])).data || {};
  const p = (d.presets || []).find((x) => x.name === name);
  if (!p) throw new Error(`Профиля ${name} нет`);
  const main = name === "main", back = () => backWith((q) => (/^\/wgobf\/preset\//.test(q) ? "/wgobf" : null));
  const num = (v, min, max, nm) => h("input", { type: "number", min, max, value: String(v), "data-name": nm });
  const dummy = num(p.dummy, 0, 1024, "preset-dummy"), idle = num(p.idle, 10, 86400, "preset-idle");
  const obfb = main ? null : num(p.obfb, 0, 1500, "preset-obfb");
  const toPreset = () => btn("🎛 Профиль " + wgobfPresetLabel(name), () => replace("/wgobf/preset/" + encodeURIComponent(name)),
    "btn-primary btn-block");
  ctx.put(title("Профиль " + wgobfPresetLabel(name), p.name === d.default ? pill("⭐ для новых", "accent") : null),
    h("div", { class: "card", "data-name": "preset-info" },
      kv("Служба", pill(p.running ? "работает" : "остановлен", p.running ? "ok" : "bad")),
      kv("Вход", `${(d.endpoint || "").replace(/:\d+$/, "")}:${p.port}/udp`),
      kv("Обфускатор", p.engine === "phobos" ? "Phobos " + (d.ph_version || "") : "ClusterM"),
      kv("Клиентов", String(p.clients || 0)),
      p.ufw === "closed" ? h("div", { class: "small warn" }, "Порт закрыт в UFW — Сервер → Проверить и починить") : null),
    h("label", {}, "Маскировка"),
    segText(main ? WGOBF_MASKS.slice(1) : WGOBF_MASKS, p.masking, (v) => {
      if (v === p.masking) return null;
      if (main) return quick(null, "Маскировка " + v, ["wgobf", "preset", "set", "main", "masking=" + v]);
      return jobAsk(ctx, `Маскировка ${v}? Прежние комплекты клиентов профиля перестанут работать — им нужны новые.`
        + (v === "MEDIA" ? " Первый раз сервер соберёт обфускатор Phobos — минута-две." : ""),
      `Профиль ${name}: ${v}`, ["wgobf", "preset", "set", name, "masking=" + v], toPreset);
    }),
    hint(main ? "Сервер понимает и STUN, и NONE: прежние комплекты продолжат работать."
      : "MEDIA — под видеопоток RTP (обфускатор Phobos); на Keenetic — вкладка «Phobos» в AWG Manager."),
    h("label", {}, "max-dummy — до скольки байт мусора в пакет (0-1024)"), dummy,
    h("label", {}, "idle-timeout — через сколько секунд тишины забыть клиента (10-86400)"), idle,
    main ? null : [h("label", {}, "obfuscate-bytes — шифровать только начало пакета: 0 — весь (у MEDIA — 16), или 4-1500"), obfb],
    btn("Сохранить", (b) => {
      const vals = [["dummy", dummy, p.dummy], ["idle", idle, p.idle]].concat(main ? [] : [["obfb", obfb, p.obfb]]);
      const changed = vals.filter(([, el, was]) => el.value.trim() !== String(was));
      if (!changed.length) return toast("Ничего не изменилось");
      if (changed.some(([, el]) => !/^(0|[1-9]\d{0,4})$/.test(el.value.trim()))) return fail(new Error("Нужны целые числа без ведущих нулей"));
      const args = ["wgobf", "preset", "set", name].concat(changed.map(([k, el]) => `${k}=${el.value.trim()}`));
      // obfuscate-bytes может перевести профиль на обфускатор Phobos (сборка) — задачей
      if (changed.some(([k]) => k === "obfb")) return runJob(ctx, `Профиль ${name}`, args, toPreset);
      return quick(b, "Сохранено", args);
    }, "btn-primary btn-block"),
    p.name === d.default ? null : btn("⭐ Для новых клиентов", (b) => quick(b, "Новые клиенты: " + wgobfPresetLabel(name),
      ["wgobf", "preset", "default", name]), "btn-block"),
    btn("🔑 Сменить ключ", (b) => quickAsk(b, "Сменить ключ профиля? Его клиенты отключатся, пока не получат новый комплект.",
      "Ключ сменён", ["wgobf", "preset", "key", name]), "btn-block"),
    main ? null : btn("🗑 Удалить профиль", (b) => quickAsk(b, `Удалить профиль ${name}? Его клиенты перейдут на основной, `
      + "их прежние комплекты перестанут работать.", "Профиль удалён", ["wgobf", "preset", "del", name], back), "btn-danger btn-block"));
});

route(/^\/wgobf\/preset-add$/, async (ctx) => {
  const f = { masking: "MEDIA" };
  const name = h("input", { placeholder: "media", maxlength: 16, autocapitalize: "off", autocomplete: "off", "data-name": "preset-name" });
  const port = h("input", { type: "number", min: 443, max: 65535, placeholder: "случайный" });
  const box = h("div");
  const draw = () => box.replaceChildren(h("label", {}, "Маскировка"),
    segText(WGOBF_MASKS, f.masking, (v) => { f.masking = v; draw(); }),
    hint(f.masking === "MEDIA" ? "Под видеопоток RTP — обфускатор Phobos: первый раз сервер соберёт его (минута-две). "
      + "Клиентам — приложение Phobos или AWG Manager (вкладка «Phobos»)." : f.masking === "STUN" ? "Под видеозвонок." : "Только XOR, без маскировки."));
  draw();
  ctx.put(title("Новый профиль"), hint("Свой порт и ключ, все профили ведут в тот же WireGuard. Клиенту профиль — в его карточке."),
    h("label", {}, "Имя — латиница, цифры и _, до 16"), name, box,
    h("label", {}, "UDP-порт — 443 или 1024-65535"), port,
    btn("Создать", () => {
      const n = name.value.trim(), pv = port.value.trim();
      if (!/^[A-Za-z0-9_]{1,16}$/.test(n) || n === "main" || n === "all") return fail(new Error("Имя: латиница, цифры и _, до 16; main и all заняты"));
      if (pv && !awgPortOk(pv)) return fail(new Error("Порт — 443 или число 1024-65535"));
      return runJob(ctx, "Профиль " + n, ["wgobf", "preset", "add", n, "masking=" + f.masking].concat(pv ? ["port=" + (+pv)] : []),
        () => btn("🎛 Профиль " + n, () => replace("/wgobf/preset/" + encodeURIComponent(n)), "btn-primary btn-block"));
    }, "btn-primary btn-block"));
});

route(/^\/wgobf\/client\/([^/]+)$/, async (ctx, name) => {
  // Комплект не собрался — статус и мониторинг всё равно на экране, ошибка — плашкой
  const [d, rows, ws] = await Promise.all([post("/api/wgobf/bundle", { name }).catch((e) => ({ error: e.message })),
    call("wgobf", "clients").catch(() => []), call("wgobf", "status").catch(() => null)]);
  const c = (rows || []).find((x) => x.name === name);
  if (d.error && !c) throw new Error(d.error);
  const presets = (ws && ws.presets) || [], cur = (c && c.preset) || "main";
  // Ссылка установки для AWG Manager (Keenetic) — по кнопке: одноразовая, на сутки
  const linkBox = h("div", { "data-name": "wgobf-install-link" });
  const showLink = (r) => {
    const until = new Date(r.exp * 1000).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
    linkBox.replaceChildren(h("div", { class: "card" },
      h("div", { class: "small" }, "Keenetic настроит туннель сам, без файлов: AWG Manager → Новый туннель → «Phobos» → "
        + "верхнее поле «Ссылка установки Phobos» — эта ссылка целиком."),
      h("div", { class: "muted small", style: "margin-top:4px" }, `Срабатывает один раз, действует до ${until}. Ссылка — это доступ к VPN.`),
      h("div", { class: "mono small", "data-name": "install-url", style: "overflow-wrap:anywhere;margin-top:6px" }, r.url),
      copyBtn("Скопировать ссылку", r.url),
      btn("🚫 Отозвать", (b) => busy(b, async () => {
        const x = await post("/api/wgobf/install-link/revoke", { id: r.id }); haptic();
        toast(x.revoked ? "Ссылка отозвана" : "Ссылка уже не действует: сработала или истекла"); linkBox.replaceChildren();
      }), "btn-block")));
  };
  ctx.put(title(name, pill("обфускатор", "accent")),
    c ? h("div", { class: "card", "data-name": "wgobf-status" }, kv("Статус", wgobfSeen(c)),
      kv("Адрес", c.ip + (c.ip6 ? ", " + c.ip6 : "")),
      kv("Трафик с запуска", `↓ ${fmtBytes(c.rx)} · ↑ ${fmtBytes(c.tx)}`),
      kv("Профиль", wgobfPresetLabel(cur)),
      kv("Выход", wgobfRouteText(c.route, ws))) : null,
    // Профиль клиента: только комплект — прежний работает, пока жив его профиль
    c && presets.length > 1 ? h("div", { class: "card rcard", "data-name": "wgobf-client-preset" }, h("div", { class: "eyebrow" }, "профиль"),
      segText(presets.map((p) => [p.name, wgobfPresetLabel(p.name)]), cur, (v) => (v === cur ? null : busy(null, async (here) => {
        await call("wgobf", "assign", name, v); haptic(); toast(`Профиль ${wgobfPresetLabel(v)} — новый комплект готов`); if (here()) render();
      }))),
      hint("Клиент получит новый комплект; прежний работает, пока есть его профиль.")) : null,
    // Свой выход клиенту — прямо здесь: настроенные туннели, их выходы и ноды
    c && ws ? h("div", { class: "card rcard", "data-name": "wgobf-client-route" }, h("div", { class: "eyebrow" }, "маршрут"),
      wgobfPick(ws, c.route || "direct", (b, v) => wgobfRouteGo(ctx, b, name, v, ws)),
      wgobfIdle(c.route, ws) ? hint(wgobfIdle(c.route, ws) + " — клиент пока идёт напрямую.") : null,
      wgobfOnBtn(ctx, c.route, ws, false)) : null,
    d.error ? h("div", { class: "card warn small" }, "Комплект клиента не собрался: " + d.error) : null,
    switchRow("Мониторинг", "сообщу в чат, когда клиент пропал (5 минут без связи) и когда вернулся", !!d.mon,
      (on) => post("/api/wgobf/mon", { name, on })),
    h("div", { class: "pair" },
      btn(TO("✉️ Всё в чат", "⬇️ Файл .conf"), (b) => sendWgobf(b, name, "wgobf"), "btn-primary"),
      btn("📦 Архив Linux", (b) => sendWgobf(b, name, "wgobf_zip"))),
    c ? btn("🔗 Ссылка установки", (b) => busy(b, async () => showLink(await post("/api/wgobf/install-link", { name }))),
      "btn-block") : null,
    linkBox,
    // Ссылка phobos:// — длинный base64: на экране начало, целиком — копированием
    d.link ? [h("h2", {}, "Ссылка для Keenetic"),
      h("div", { class: "card" }, h("div", { class: "mono small", style: "overflow-wrap:anywhere" },
        d.link.length > 90 ? d.link.slice(0, 90) + "…" : d.link),
      h("div", { class: "muted small", style: "margin-top:4px" }, `AWG Manager → Новый туннель → «Phobos» → нижнее поле `
        + `«Или конфиг .conf … / ссылка phobos://». Верхнее «Ссылка установки Phobos» — пустым: оно только для http(s)-ссылок `
        + `панели Phobos · ${d.link.length} символов`)),
      copyBtn("Скопировать ссылку", d.link, "btn-primary btn-block")] : null,
    d.conf ? [h("h2", {}, "Конфиг"), hint("WireGuard и секция [instance] обфускатора — тот же файл .conf, что " + TO("приходит в чат.", "скачивается кнопкой.")),
      h("pre", {}, d.conf), copyBtn("Скопировать конфиг", d.conf)] : null,
    d.direct ? [h("h2", {}, "Чистый WireGuard"), hint("Без обфускатора — для iOS и обычного WireGuard. DPI его видит."),
      d.png ? h("img", { class: "qr", src: "data:image/png;base64," + d.png, alt: "QR" }) : null,
      copyBtn("Скопировать конфиг", d.direct)] : null,
    btn("✏️ Переименовать", () => go(`/wgobf/client/${encodeURIComponent(name)}/rename`), "btn-block"),
    btn("🗑 Удалить клиента", (b) => quickAsk(b, `Удалить клиента ${name}?`, "Клиент удалён", ["wgobf", "del", name],
      () => backWith((p) => (/^\/wgobf\/client\//.test(p) ? "/wgobf" : null))), "btn-danger btn-block"));
});

route(/^\/wgobf\/client\/([^/]+)\/rename$/, async (ctx, name) => {
  const input = h("input", { value: name, maxlength: 32, autocapitalize: "off", autocomplete: "off", "data-name": "wgobf-rename-input" });
  ctx.put(title("✏️ Новое имя"), h("label", {}, "Латиница, цифры, _ и -, до 32"), input,
    enterTo(h("button", { class: "btn-primary btn-block", "data-name": "wgobf-rename-save", onclick: (ev) => busy(ev.currentTarget, async (here) => {
      const v = input.value.trim();
      if (!/^[A-Za-z0-9_-]{1,32}$/.test(v)) throw new Error("Имя: латиница, цифры, _ и -, до 32 символов");
      const r = v !== name ? await post("/api/wgobf/rename", { old: name, new: v }) : {};
      if (r.warn) toast("⚠️ " + r.warn, 6000);
      // Карточка со старым именем в истории заменяется новой
      haptic(); renamedTo(here, `/wgobf/client/${encodeURIComponent(name)}`, `/wgobf/client/${encodeURIComponent(v)}`);
    }) }, "Сохранить"), input));
  input.focus();
});

// ── Бот ───────────────────────────────────────────────────
// Бот перезапускается (прокси, перезапуск): Mini App живёт в процессе бота и ждёт
// новый процесс — у него другое время старта. Веб-панель — отдельный процесс:
// её /api/me всегда отдаёт своё время старта, поэтому она ждёт, пока служба бота снова станет active
async function botRestarting(started, what, running, here) {
  // Остановленного бота awg2 не перезапускает (bot_restart) — ждать нечего
  if (WEB && !running) {
    toast(`${what}. Бот остановлен — изменения вступят в силу, когда он запустится`, 5000);
    if (here()) render();
    return;
  }
  toast(`${what} — бот перезапускается…`, 8000);
  const until = Date.now() + 120e3;
  let back = false;
  // awg2 откладывает рестарт на 2 с — раньше статус показал бы ещё старый процесс
  if (WEB) await new Promise((ok) => setTimeout(ok, 4000));
  while (!back && Date.now() < until) {
    await new Promise((ok) => setTimeout(ok, WEB ? 3000 : 2000));
    try {
      back = WEB ? !!((await call("bot", "status")) || {}).active : (await post("/api/me", ME_BODY)).started !== started;
    } catch (_) { /* ещё не поднялся */ }
  }
  toast(back ? "✅ Бот снова на связи" : "Бот не ответил за 2 минуты — открой панель заново", 4000);
  if (back && here()) render();
}
// Сервер панели переезжает или выключается: дальше — только кнопкой «Меню»
function panelMoved(ctx, head, text) {
  post("/api/bot/webapp/restart").catch(() => {});
  ctx.put(title(head), h("div", { class: "card" }, text),
    hint(WEB ? "Mini App в Telegram откроется по новому адресу: закрой её и открой снова кнопкой «Меню» в чате с ботом."
      : "Закрой панель и открой её снова кнопкой «Меню» в чате с ботом."),
    tg ? btn("Закрыть панель", () => (tg.close ? tg.close() : null), "btn-primary btn-block") : null);
}

route(/^\/bot$/, async (ctx) => {
  if (WEB && !(S.me && S.me.tg_bot)) {
    return ctx.put(title("Бот"), h("div", { class: "card empty" }, "Telegram-бот не установлен"),
      hint("Бот — те же разделы кнопками в Telegram, уведомления о сервере и автобэкапы в чат. "
        + "Поставить: sudo awg2 → Telegram-бот → Установить."));
  }
  const [d, me] = await Promise.all([post("/api/bot/info"), post("/api/me", ME_BODY)]);
  const w = d.webapp || {}, ic = d.icons || {};
  ctx.put(title("Бот"),
    ecard({ state: d.active === false ? "bad" : "on", name: "Telegram-бот", attrs: { "data-name": "bot" },
      right: d.active === false ? pill("остановлен", "bad") : pill("работает", "ok"),
      meta: [tag("бот " + d.version, "accent"), tag(d.proxy ? "через прокси" : "напрямую", "", "network"),
        tag(WEB ? "веб-панель" : d.owner ? "ты — владелец" : "ты — админ")],
      lines: [d.proxy || null],
      acts: [act("refresh-cw", "Рестарт", async (b) => {
        if (!await confirmTg("Перезапустить бота? Панель подождёт и продолжит работу.")) return;
        await busy(b, async (here) => { await call("bot", "restart"); await botRestarting(me.started, "Перезапуск", d.active !== false, here); });
      }), act("circle-arrow-up", "Обновить", () => updateBot(ctx)), act("file-text", "Журнал", () => go("/log/bot"))] }),
    statGrid([
      [`${d.owners} + ${d.invited}`, "Админы", "владельцы + приглашённые", d.owner ? () => go("/bot/admins") : null],
      [ic.active ? `${ic.count}/${ic.total}` : "выкл", "Иконки", ic.active ? ic.pack : "обычные эмодзи", d.owner ? () => go("/bot/look") : null],
      [w.running ? "работает" : "выкл", "Mini App", w.running ? `порт ${w.port}` : (w.error || "—"), d.owner ? () => go("/bot/app") : null],
      [d.proxy ? "прокси" : "напрямую", "До Telegram", d.proxy ? "через прокси" : "без прокси", () => go("/bot/proxy")],
    ]),
    h("div", { class: "card list" },
      WEB ? null : menuItem("💬 Меню бота в чат", "главное меню — новым сообщением внизу чата", menuToChat),
      menuItem("🌐 Прокси до Telegram", d.proxy || "нет — напрямую", () => go("/bot/proxy")),
      d.owner ? menuItem("👮 Админы", `владельцев ${d.owners}, приглашённых ${d.invited}`, () => go("/bot/admins")) : null,
      d.owner && !WEB ? menuItem("🎨 Оформление", "иконки custom emoji в боте", () => go("/bot/look")) : null,
      d.owner ? menuItem("📱 Mini App и сертификат", w.running ? w.url : "не запущена", () => go("/bot/app")) : null,
      d.owner ? menuItem("🔔 Уведомления", "awg0, перезагрузка, ядро, новая версия, диск, поддержка, чистка чата", () => go("/bot/alerts")) : null),
    d.owner ? btn("🗑 Удалить бота", async () => {
      if (!await confirmTg("Удалить бота: службу, код и конфиг с токеном? AWG не затрагивается, конфиг копируется в бэкапы.")) return;
      if (!await confirmTg("Точно удалить? Панель и бот перестанут работать.")) return;
      await busy(null, async () => {
        await post("/api/job", { args: ["bot", "uninstall"] });
        ctx.put(title("Бот удаляется"), h("div", { class: "card" }, "Задача удаления запущена на сервере. Панель сейчас отключится."),
          hint("Вернуть бота: sudo awg2 → Telegram-бот → Установить."));
      });
    }, "btn-danger btn-block") : null);
});

const ALERT_HINTS = {
  iface: "две проверки подряд без awg0 — и когда он вернётся, с временем простоя",
  warp: "WARP упал (клиенты идут напрямую) или не отвечает (клиенты без интернета) — и когда он снова заработает",
  reboot: "сервер загрузился заново: время работы и поднялся ли awg0",
  update: "вышла новая версия AWG Toolza — один раз на версию",
  kernel: "apt поставил ядро, под которое модуль AWG не собрался",
  cert: "сертификат панели скоро истечёт — продление не сработало",
  disk: "место на диске почти кончилось",
  support: "по пятницам, раз в неделю — ссылка, чтобы поддержать проект; только владельцу",
  newyear: "владельцам и админам, по их времени — пояс из Mini App или веб-панели (не открывали — Москва)",
};
route(/^\/bot\/alerts$/, async (ctx) => {
  const a = await post("/api/alerts");
  ctx.put(title("🔔 Уведомления"),
    hint(`Бот пишет владельцам и админам, когда с сервером что-то случилось; проверка — раз в ${Math.max(1, Math.round(a.interval / 60))} мин. Каждое событие — один раз.`),
    a.kinds.map((k) => switchRow(k.label, ALERT_HINTS[k.id] || "", k.on, async (on) => {
      if (!a.owner) throw new Error("Уведомления настраивает только владелец");
      await post("/api/alerts", { kind: k.id, on });
    })),
    hint("Сроки и лимиты трафика клиентов сообщает таймер awg2 — эти уведомления приходят всегда, даже когда бот остановлен."),
    switchRow("🧹 Чистка чата", "уведомления старше 25 часов бот удаляет из чата, три последних из них оставляет; экраны бота, автобэкапы и поздравления не трогает", a.clean !== false, async (on) => {
      if (!a.owner) throw new Error("Уведомления настраивает только владелец");
      await post("/api/alerts", { clean: on });
    }));
});

// Отказ именно проверки прокси: rc 5; у awg2 прежних версий — только текстом
const proxyDead = (e) => e.rc === 5 || /Telegram не отвечает/.test(e.message || "");
route(/^\/bot\/proxy$/, async (ctx) => {
  const [d, me] = await Promise.all([post("/api/bot/info"), post("/api/me", ME_BODY)]);
  const url = h("input", { placeholder: "socks5://логин:пароль@1.2.3.4:1080", autocapitalize: "off", autocomplete: "off" });
  const cands = h("div");
  // Проверка не прошла (rc 5) — спросить, сохранить ли всё равно. Любой другой отказ
  // (идёт другая операция, нет связи, неверный адрес) о прокси ничего не говорит — просто ошибка
  async function apply(b, v) {
    const here = stay();
    let force = false;
    for (;;) {
      if (b) b.disabled = true;
      try {
        await callR(["bot", "proxy", "set", v, ...(force ? ["force"] : [])], { timeout: 180 });
        break;
      } catch (e) {
        if (b) b.disabled = false;
        if (force || !proxyDead(e) || !here() || !await confirmTg(`${e.message}\n\nСохранить адрес всё равно?`)) return fail(e);
        force = true;
      }
    }
    url.value = "";
    await botRestarting(me.started, "Прокси сохранён", d.active !== false, here);
  }
  ctx.put(title("Прокси до Telegram"),
    h("div", { class: "card" }, kv("Сейчас", h("span", { class: "mono" }, d.proxy || "нет — напрямую")),
      h("div", { class: "muted small" }, "Нужен, если Telegram у хостера заблокирован: SOCKS5/HTTP-прокси или туннель этого сервера.")),
    btn("🔎 Найти на сервере", (b) => busy(b, async () => {
      // Пока идёт поиск (до ~10 с) — на экране, а не во всплывашке, которая гаснет раньше
      cands.replaceChildren(h("div", { class: "card small muted" }, "⏳ Ищу прокси и туннели, проверяю Telegram через каждый…"));
      const rows = await call("bot", "proxy", "candidates").catch((e) => { cands.replaceChildren(); throw e; }) || [];
      cands.replaceChildren(rows.length ? h("div", { class: "card list" }, rows.map((r) =>
        h("div", { class: "item", onclick: (ev) => apply(null, r.url) },
          h("div", { class: "dot " + (r.ok ? "on" : "bad") }),
          h("div", { class: "main" }, h("div", { class: "title" }, r.label.split(" — ")[0]), h("div", { class: "sub mono" }, r.url)),
          h("div", { class: "side" }, icon("chevron-right")))))
        : h("div", { class: "card empty" }, "Подходящих выходов на сервере нет — введи адрес вручную"));
    }), "btn-block"),
    cands,
    h("label", {}, "Или адрес: схема://[логин:пароль@]хост:порт — http, https, socks4, socks5, socks5h, iface://warp0"),
    url,
    btn("💾 Сохранить", (b) => {
      const v = url.value.replace(/\s/g, "");
      if (!/^(https?|socks4|socks5h?|iface):\/\/\S+$/.test(v)) return fail(new Error("Нужна схема: http, https, socks4, socks5, socks5h или iface"));
      return apply(b, v);
    }, "btn-primary btn-block"),
    d.proxy ? h("div", { class: "pair", style: "margin-top:8px" },
      btn("🩺 Проверить", (b) => busy(b, async () => { await call("bot", "proxy", "check"); haptic(); toast("✅ Через прокси Telegram отвечает"); })),
      btn("🗑 Убрать", async (b) => {
        if (!await confirmTg("Убрать прокси? Бот пойдёт к Telegram напрямую.")) return;
        await busy(b, async (here) => { await call("bot", "proxy", "clear"); await botRestarting(me.started, "Прокси убран", d.active !== false, here); });
      }, "btn-danger")) : null,
    hint("После сохранения бот перезапустится — панель дождётся его сама."));
});

route(/^\/bot\/admins$/, async (ctx) => {
  const d = await post("/api/bot/info");
  if (!d.owner) return ctx.put(title("Админы"), h("div", { class: "card empty" }, "Список админов правит только владелец"));
  const a = d.admins || { owners: [], invited: [], pending: 0 };
  async function invite(b) {
    const here = stay();
    const r = await busy(b, () => post("/api/bot/invite"));
    if (!r) return;
    const box = h("div", { class: "sheet" });
    let close = null;
    const until = new Date(r.expires * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
    box.append(h("h3", {}, "Приглашение"),
      hint(`Одноразовая ссылка, сгорит в ${until}. Перешли тому, кому даёшь доступ.`),
      h("pre", {}, r.link),
      h("button", { onclick: () => copy(r.link) }, icon("copy"), "Скопировать"),
      h("button", { onclick: () => {
        const share = "https://t.me/share/url?url=" + encodeURIComponent(r.link);
        if (tg && tg.openTelegramLink) tg.openTelegramLink(share); else window.open(share, "_blank", "noopener");
      } }, icon("share-2"), "Переслать в Telegram"),
      hint("⚠️ Админ может всё, кроме управления списком админов: бот — это root на сервере."),
      h("button", { class: "btn-primary", onclick: () => close() }, "Готово"));
    // Закрыли — список приглашений обновляется; закрыт сменой экрана — обновлять нечего
    close = sheetOpen(box, (nav) => { if (!nav && here()) render(); });
  }
  const who = (x) => (x.username ? "@" + x.username : String(x.uid));
  ctx.put(title("Админы"),
    h("h2", {}, "Владельцы"),
    h("div", { class: "card list" }, a.owners.map((uid) => h("div", { class: "item" }, h("div", { class: "ibox" }, icon("shield-check")),
      h("div", { class: "main" }, h("div", { class: "title mono" }, uid), h("div", { class: "sub" }, "ADMIN_ID в /etc/awg-bot.conf"))))),
    h("h2", {}, "Приглашённые"),
    a.invited.length ? h("div", { class: "card list" }, a.invited.map((x) => h("div", { class: "item", "data-uid": x.uid,
      onclick: () => quickAdmin(x) }, h("div", { class: "ibox" }, icon("user")),
    h("div", { class: "main" }, h("div", { class: "title" }, who(x)),
      h("div", { class: "sub mono" }, `${x.uid}${x.added_at ? " · с " + fmtTime(x.added_at) : ""}`)),
    h("div", { class: "side bad" }, icon("trash-2"))))) : h("div", { class: "card empty" }, "Приглашённых нет"),
    WEB ? hint("Пригласить админа — в Telegram-боте: ссылку-приглашение создаёт сам бот.")
      : btn("🙋 Пригласить", invite, "btn-primary btn-block"),
    a.pending ? btn(`🧯 Погасить приглашения: ${a.pending}`, (b) => busy(b, async (here) => {
      const r = await post("/api/bot/invites/revoke"); haptic(); toast(`Погашено приглашений: ${r.revoked}`); if (here()) render();
    }), "btn-block") : null,
    hint("Приглашение — ссылка на 15 минут. Отозванный админ теряет доступ; выданные им конфиги продолжают работать."));
  async function quickAdmin(x) {
    if (!await confirmTg(`Отозвать доступ у ${who(x)}? Выданные им конфиги продолжат работать.`)) return;
    await busy(null, async (here) => {
      const r = await post("/api/bot/admin/del", { uid: x.uid }); haptic(); toast(r.message || "Доступ отозван"); if (here()) render();
    });
  }
});

route(/^\/bot\/look$/, async (ctx) => {
  const d = await post("/api/bot/info");
  if (!d.owner) return ctx.put(title("Оформление"), h("div", { class: "card empty" }, "Оформление меняет только владелец"));
  const ic = d.icons || {};
  const pack = h("input", { placeholder: "t.me/addemoji/ИМЯ", autocapitalize: "off", autocomplete: "off" });
  const apply = (b, body) => busy(b, async (here) => {
    toast("Проверяю иконки — пробное сообщение в чате…", 5000);
    const r = await post("/api/bot/icons", body);
    haptic(r.active ? "success" : "error");
    toast(r.active ? `✅ Иконки включены: ${r.have.length} из ${r.have.length + r.miss.length}`
      : "❌ Telegram не показал иконки — нужен Telegram Premium у владельца бота или имя бота с Fragment", 5000);
    if (here()) render();
  });
  ctx.put(title("Оформление"),
    ecard({ state: ic.active ? "on" : "", name: "Иконки в боте", right: pill(ic.active ? "включены" : "выключены", ic.active ? "ok" : ""),
      meta: [ic.pack ? tag(ic.pack, "accent", "palette") : tag("набор не выбран"), ic.count ? tag(`${ic.count} ${plural(ic.count, "иконка", "иконки", "иконок")}`) : null],
      lines: ["custom emoji вместо эмодзи в тексте и на кнопках"] }),
    hint("Иконки бот может показывать, только если у владельца бота (аккаунт, создавший "
      + "его в @BotFather) есть Telegram Premium или у бота имя с Fragment. Перестанут быть видны — бот сам вернётся к эмодзи."),
    btn(`📥 Набор ${ic.default || "TgAndroidIcons"}`, (b) => apply(b, { action: "pack", name: ic.default }), "btn-primary btn-block"),
    h("label", {}, "Свой набор — ссылка на набор эмодзи"), pack,
    btn("Применить набор", (b) => {
      const v = pack.value.trim();
      if (!v) return fail(new Error("Нужна ссылка вида t.me/addemoji/ИМЯ"));
      return apply(b, { action: "pack", name: v });
    }, "btn-block"),
    h("div", { class: "pair", style: "margin-top:8px" },
      ic.count && !ic.active ? btn("▶️ Включить", (b) => apply(b, { action: "on" })) : null,
      ic.active ? btn("⏹ Выключить", (b) => busy(b, async (here) => {
        await post("/api/bot/icons", { action: "off" }); haptic(); toast("Иконки выключены — снова обычные эмодзи"); if (here()) render();
      })) : null),
    hint("Свои иконки по одной (custom emoji сообщением) — в боте: Бот → Оформление → Свои иконки."));
});

route(/^\/bot\/app$/, async (ctx) => {
  const [d, c] = await Promise.all([post("/api/bot/info"), call("cert", "status")]);
  if (!d.owner) return ctx.put(title("Mini App"), h("div", { class: "card empty" }, "Mini App настраивает только владелец"));
  const w = d.webapp || {};
  const dom = h("input", { placeholder: "panel.example.com", autocapitalize: "off", autocomplete: "off" });
  const port = h("input", { type: "number", min: 1, max: 65535, placeholder: String(w.port || 8443) });
  // После выпуска — перезапуск сервера Mini App: иначе при смене домен ↔ IP
  // адрес панели и кнопка «Меню» остаются старыми при новом сертификате.
  const issueJob = (head, args, after) => runJob(ctx, head, args, () => [
    hint(after), tg ? btn("Закрыть панель", () => (tg.close ? tg.close() : null), "btn-primary btn-block") : null])
    // Не выпущен — перезапускать сервер панели незачем (итог не известен — на всякий случай)
    .then((ok) => (ok === false ? null : post("/api/bot/webapp/restart").catch(() => {})));
  // Готовый сертификат сервера: выбрать из найденных и сослаться на него
  const useFound = async () => {
    const rows = (await call("cert", "find")) || [];
    if (!rows.length) return toast("Готовых сертификатов на этот сервер не нашлось", 3000);
    const pick = await sheet("📂 Готовые сертификаты сервера", rows.map((r) => ({
      label: `${r.name} · ${r.source} · до ${fmtTime(r.expires).split(",")[0]}`, value: r.cert })));
    if (!pick) return;
    await busy(null, async () => {
      await call("cert", "use", pick);
      panelMoved(ctx, "Готовый сертификат подключён", "Mini App переехала на него; продлевает его та программа, что выпустила.");
    });
  };
  // Порт 80 занят — выпуск с паузой службы или готовый сертификат
  const issue = async (head, args, after) => {
    if (!c.port80) return issueJob(head, args, after);
    const opts = [];
    if (c.port80_unit) opts.push({ label: `⏸ Останавливать ${c.port80_unit} на секунды выпуска и продления`, value: "pause" });
    if (c.found) opts.push({ label: `📂 Взять готовый сертификат (${c.found})`, value: "found" });
    if (!opts.length) return fail(new Error(`Порт 80 занят (${c.port80}), а службу не опознать — освободи порт на время выпуска`));
    const pick = await sheet(`Порт 80 занят (${c.port80})`, opts);
    if (pick === "pause") return issueJob(head, [...args, "pause"], after);
    if (pick === "found") return useFound();
  };
  const setPort = async (v) => {
    if (!await confirmTg(v === "off" ? "Выключить Mini App? Панель закроется, кнопка «Меню» станет обычной."
      : `Перенести панель на порт ${v}? Её придётся открыть заново кнопкой «Меню».`)) return;
    await busy(null, async () => {
      await call("bot", "webapp", "port", v);
      panelMoved(ctx, v === "off" ? "Mini App выключена" : "Панель переезжает", v === "off"
        ? "Сервер панели остановлен. Включить — в боте: Бот → Mini App → Порт." : `Новый адрес — порт ${v}.`);
    });
  };
  ctx.put(title("Mini App"),
    ecard({ state: w.running ? "on" : "bad", name: "Сервер панели", right: pill(w.running ? "работает" : "выключен", w.running ? "ok" : "bad"),
      meta: [tag("порт " + (w.port || "off"), "accent"), !c.installed ? tag("нет сертификата", "bad")
        : tag(c.kind === "external" ? "готовый · " + (c.source || "") : c.kind === "ip" ? "сертификат на IP" : "сертификат на домен", "ok", "lock")],
      lines: [w.url || w.error] }),
    c.installed ? statGrid([
      [c.name || "—", "Сертификат", c.kind === "external" ? "готовый, " + (c.source || "") : c.kind === "ip" ? "Let's Encrypt, IP" : "Let's Encrypt, домен"],
      [c.expires ? fmtTime(c.expires).split(",")[0] : "—", "Действует до", c.kind === "external" ? "продлевает " + (c.source || "его программа")
        : c.renew ? "продлевается сам" : "⚠️ таймер продления не работает"],
    ]) : null,
    c.port80 ? h("div", { class: "card warn small" }, `Порт 80 занят (${c.port80}) — выпуск только с паузой службы`
      + (c.found ? ` или готовым сертификатом (${c.found}).` : ".")) : null,
    h("h2", {}, "Сертификат"),
    c.found ? btn(`📂 Готовый сертификат сервера (${c.found})`, () => useFound(), "btn-block") : null,
    btn(`🔐 На IP ${c.ip || ""}`, () => issue("Сертификат на IP", ["cert", "issue", "ip"],
      "Сертификат выпущен. Сервер панели подхватит его сам; если панель перестанет отвечать — открой её заново."), "btn-block"),
    h("label", {}, "Или на домен — A-запись должна указывать на этот сервер"), dom,
    btn("🌍 Выпустить на домен", () => {
      const v = dom.value.trim().toLowerCase();
      if (!DOMAIN_RE.test(v)) return fail(new Error("Нужен домен вида panel.example.com"));
      return issue(`Сертификат на ${v}`, ["cert", "issue", "domain", v], `Сертификат на ${v} выпущен. Панель переезжает на домен — `
        + "закрой её и открой снова кнопкой «Меню».");
    }, "btn-block"),
    hint("На IP — сертификат живёт ~6 дней и продлевается сам; для проверки нужен свободный и открытый порт 80. На домен — 90 дней. "
      + "Готовый — уже выпущенный Caddy, certbot, Marzban, 3x-ui или nginx: порт 80 не нужен."),
    h("h2", {}, "Порт"),
    h("div", { class: "row" }, port, btn("OK", () => {
      const v = port.value.trim();
      if (!validPort(v) || v === "80") return fail(new Error("Порт — число 1-65535, кроме 80"));
      return setPort(v);
    })),
    h("div", { class: "chips" }, ["8443", "443"].map((v) => h("button", { class: "chip", onclick: () => setPort(v) }, v)),
      h("button", { class: "chip", onclick: () => setPort("off") }, "выключить")),
    hint("443 — адрес без номера порта, если его не занял Xray. 80 занят проверкой сертификата."),
    c.installed ? btn("🗑 Удалить сертификат", async (b) => {
      if (!await confirmTg("Удалить сертификат? Mini App перестанет открываться, продление остановится.")) return;
      await busy(b, async () => {
        await call("cert", "remove");
        panelMoved(ctx, "Сертификат удалён", "Mini App выключена — без сертификата Telegram её не откроет.");
      });
    }, "btn-danger btn-block") : null);
});

// ── Журналы служб ─────────────────────────────────────────
const LOGS = { manager: "awg2 — действия", install: "Компоненты", module: "Сборка модуля", awg: "awg0 (awg-quick)",
  expire: "Сроки клиентов", warp: "WARP", "warp-health": "WARP health-check", usque: "usque (WARP MASQUE)", xray: "Xray",
  "xray-routing": "Маршруты Xray", tun2socks: "tun2socks", exits: "Exit-ноды", cascade: "Каскад", dns: "dnscrypt-proxy",
  "dns-health": "DNS health-check", wgobf: "WG + обфускатор", bot: "Telegram-бот", antiscan: "Антисканер",
  vkblock: "VK и Max мимо VPN", rublock: "РФ мимо VPN", rudirect: "РФ напрямую", tunfail: "Если туннель упал" };

route(/^\/log\/([a-z0-9-]+)$/, async (ctx, name) => {
  const r = await callR(["log", name, "150"]);
  const pre = h("pre", { style: "max-height:calc(70vh / var(--z, 1))" }, (r.log || "").trim() || "пусто");
  ctx.put(title("📜 " + (LOGS[name] || name)), pre, btn("🔄 Обновить", () => render(), "btn-block"));
  pre.scrollTop = pre.scrollHeight;
});

// ── Веб-панель: вход и выход ──────────────────────────────
function showLogin(err = "") {
  token++;                       // недорисованный экран не затрёт форму входа своей ошибкой
  S.me = null;
  favRefresh();                  // вкладка — снова знак Тулзы, флаг сервера только за входом
  // Экран, прерванный на перезагрузке, сам «reloading» уже не снимет (он не live) —
  // иначе форма входа приглушена и не нажимается. Снимки прежней сессии — тоже долой
  root.classList.remove("reloading");
  delete root.dataset.path;
  SNAP.clear();
  visit++;                       // действия, начатые до выхода, экран после входа не трогают
  closeDrawer(); closeOverlays(); closePal(); closeMore();
  drawTop();
  const user = h("input", { autocomplete: "username", placeholder: "Логин", maxlength: "64", "aria-label": "Логин", required: "" });
  const pass = h("input", { type: "password", autocomplete: "current-password", placeholder: "Пароль", maxlength: "256",
    "aria-label": "Пароль", required: "" });
  const msg = h("div", { class: "bad small", style: "min-height:18px;margin:6px 2px" }, err);
  const enter = h("button", { class: "btn-primary btn-block", type: "submit" }, icon("lock"), "Войти");
  const form = h("form", { class: "card login", onsubmit: async (ev) => {
    ev.preventDefault();
    enter.disabled = true;
    msg.textContent = "";
    try {
      const r = await fetch(url("/api/login"), { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user: user.value.trim(), password: pass.value }) })
        .catch(() => { throw new Error("Нет связи с сервером"); });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
      pass.value = "";
      if (location.hash && location.hash !== "#/") history.replaceState(null, "", "#/");
      await webStart();
    } catch (e) {
      msg.textContent = e.message;
      pass.select();
    } finally { enter.disabled = false; }
  } },
  h("img", { class: "logo tz big", src: tzIcon(true), alt: "" }),
  h("h3", {}, "AWG Toolza"),
  h("div", { class: "muted small", style: "margin-bottom:14px" }, "Веб-панель сервера"),
  user, pass, msg, enter);
  root.replaceChildren(form);
  user.focus();
}

async function logout() {
  homeSnapDrop();
  try { await post("/api/logout"); } catch (_) { /* уже вышли */ }
  showLogin();
}

// Сводка сервера для шапки: версия, канал, обновление, имя и адрес сервера
function refreshStatus() {
  const gen = chanGen;
  return post("/api/status").then((d) => { setStatus(d, gen); drawTop(); }).catch(() => {});
}

async function webStart() {
  try { S.me = await post("/api/me", ME_BODY); } catch (e) {
    if (!e.login) showLogin(e.message);       // сбой сети/API не должен оставлять вечную «Загрузку…»
    return;                                   // 401 — экран входа уже показан в post()
  }
  drawTop();                                                     // лента и шапка — после входа
  render();
  if (curPath() !== "/") refreshStatus();                       // обзор грузит сводку сам
}

const WEB_EVENTS = { LOGIN: ["вход", "ok"], FAIL: ["неверный пароль", "bad"], LOCK: ["блокировка", "bad"],
  PASSWD: ["пароль сменён", "warn"], SESSIONS: ["сессии завершены", "warn"], CSRF: ["чужой сайт", "bad"],
  ACCESS: ["доступ изменён", "warn"], DENY: ["чужой адрес", "bad"] };
// Доступ к панели: для всех, по адресам (и через свой VPN) или только через VPN.
// Режим, который закрыл бы панель от этого же адреса, awg2 не поставит
function accessSection(a) {
  a = a || {};
  const st = { mode: a.mode || "all" };
  const list = h("textarea", { class: "mono", placeholder: "1.2.3.4, 5.6.7.0/24, 2001:db8::/32", autocapitalize: "off",
    spellcheck: "false", style: "min-height:72px" }, (a.allow || []).join(", "));
  const items = () => list.value.split(/[\s,;]+/).filter(Boolean);
  const body = h("div", { class: "acc-access" });
  const draw = () => {
    const parts = [segText([["all", "Для всех"], ["ip", "По адресам"], ["vpn", "Только через VPN"]], st.mode,
      (k) => { st.mode = k; draw(); })];
    if (st.mode === "ip") {
      parts.push(list);
      if (a.me && !a.me_vpn && !a.me_self && items().indexOf(a.me) < 0) {
        parts.push(btn(`＋ Мой адрес ${a.me}`, () => { list.value = items().concat(a.me).join(", "); draw(); }, "btn-block"));
      }
    }
    if (st.mode !== "all") {
      parts.push(h("div", { class: "muted small", style: "margin:8px 2px" }, a.me_vpn ? "Ты сейчас зашёл через VPN."
        : a.me_self ? "Ты зашёл с самого сервера (127.0.0.1 — например, SSH-туннель): так панель открывается всегда."
        : `Ты зашёл не через VPN (${a.me || "?"})` + (st.mode === "vpn"
          ? " — так не сохранить: панель закрылась бы для тебя. Подключись к VPN и открой адрес ниже." : ".")));
      if (a.vpn_url) parts.push(kv("Изнутри VPN", h("span", { class: "mono" }, a.vpn_url)));
    }
    parts.push(btn("💾 Сохранить доступ", (b) => busy(b, async (here) => {
      await post("/api/web/access", { mode: st.mode, allow: st.mode === "ip" ? items() : [] });
      haptic(); toast("✅ Доступ сохранён", 3000); if (here()) render();
    }), "btn-primary btn-block"));
    body.replaceChildren(...parts);
  };
  draw();
  return [h("h2", {}, "Доступ к панели"), h("div", { class: "card" }, body),
    hint("«По адресам» — только с них и через свой VPN (AWG, WG + обфускатор): сменился адрес дома — зайди через VPN. "
      + "«Только через VPN» — снаружи порт закрыт для всех; изнутри VPN браузер предупредит о сертификате (он на внешний адрес). "
      + "Прокси на этом сервере (3x-ui и т. п.) — как чужие адреса: пускать через них — добавь в список адрес самого сервера. "
      + "Закрылась от тебя — SSH: sudo awg2 → Веб-панель → Доступ, или Telegram-бот → Веб-панель → Доступ.")];
}
route(/^\/account$/, async (ctx) => {
  if (!WEB) return ctx.put(title("Аккаунт"), h("div", { class: "card empty" }, "Есть только в веб-панели"));
  const d = await post("/api/web/account");
  const old = h("input", { type: "password", autocomplete: "current-password", placeholder: "Текущий пароль" });
  const nw = h("input", { type: "password", autocomplete: "new-password", placeholder: "Новый — от 10 символов" });
  const nw2 = h("input", { type: "password", autocomplete: "new-password", placeholder: "Новый ещё раз" });
  const ago = (ts) => fmtDur(Date.now() / 1000 - ts) + " назад";
  ctx.put(title("Аккаунт", pill("веб-панель", "accent")),
    h("div", { class: "card" }, kv("Логин", d.user), kv("Адрес", h("span", { class: "mono" }, `${location.host}${d.base}`)),
      kv("Сертификат", d.cert === "self" ? h("span", { class: "warn" }, "самоподписанный") : "Тулзы (Let's Encrypt или готовый)")),
    d.cert === "self" ? hint("Браузер предупреждает о самоподписанном сертификате — соединение всё равно шифруется. "
      + "Настоящий: sudo awg2 → Веб-панель → Сертификат (на IP — Let's Encrypt, нужен свободный порт 80).") : null,
    accessSection(d.access),
    h("h2", {}, "Сменить пароль"),
    h("div", { class: "card" }, old, nw, nw2,
      enterTo(btn("🔑 Сменить пароль", (b) => busy(b, async (here) => {
        if (nw.value !== nw2.value) throw new Error("Новые пароли не совпадают");
        const r = await post("/api/web/password", { old: old.value, new: nw.value });
        old.value = nw.value = nw2.value = "";
        haptic(); toast(`✅ Пароль сменён${r.dropped ? `, другие сессии завершены: ${r.dropped}` : ""}`, 4000); if (here()) render();
      }), "btn-primary btn-block"), old, nw, nw2)),
    hint("Пароль хранится на сервере только хешем (scrypt). Забыли — sudo awg2 → Веб-панель → Сменить пароль."),
    h("h2", {}, "Сессии"),
    h("div", { class: "card list" }, (d.sessions || []).map((x) => h("div", { class: "item" },
      h("div", { class: "ibox" }, icon(x.me ? "check" : "user")),
      h("div", { class: "main" }, h("div", { class: "title mono" }, x.ip + (x.me ? " · эта" : "")),
        h("div", { class: "sub" }, `${x.ua || "браузер"} · вход ${ago(x.created)}, активна ${ago(x.seen)}`))))),
    (d.sessions || []).length > 1 ? btn("🚪 Завершить остальные сессии", (b) => busy(b, async (here) => {
      const r = await post("/api/web/sessions/drop"); haptic(); toast(`Завершено: ${r.dropped}`); if (here()) render();
    }), "btn-block") : null,
    h("h2", {}, "Последние события"),
    (d.log || []).length ? h("div", { class: "card list" }, d.log.map((line) => {
      const [date, time, ev, ip, ...rest] = line.split(" ");
      const [label, cls] = WEB_EVENTS[ev] || [ev, ""];
      return h("div", { class: "item" }, h("div", { class: "main" },
        h("div", { class: "title" }, pill(label, cls), " ", h("span", { class: "mono" }, ip || "")),
        h("div", { class: "sub" }, `${date || ""} ${time || ""} ${rest.join(" ")}`)));
    })) : h("div", { class: "card empty" }, "Событий пока нет"),
    btn("🚪 Выйти", () => logout(), "btn-block"));
});

// ── Старт ─────────────────────────────────────────────────
if (tg) {
  tg.ready();
  tg.expand();
  if (tg.BackButton) tg.BackButton.onClick(back);
  // Тема Telegram сменилась, а своей пользователь не выбирал — следуем за ней
  if (tg.onEvent) tg.onEvent("themeChanged", () => { if (LOOK.mode === "auto") { applyLook(); drawTop(); } });
}
if (window.matchMedia) {
  const mq = matchMedia("(prefers-color-scheme: light)");
  if (mq.addEventListener) mq.addEventListener("change", () => { if (WEB && LOOK.mode === "auto") { applyLook(); drawTop(); } });
}
favRefresh();
window.addEventListener("hashchange", render);
// Окно стало шире или уже: лента ↔ нижняя панель, таблица ↔ карточки
if (WEB && DESK_MQ && DESK_MQ.addEventListener) {
  let mqT = 0;
  DESK_MQ.addEventListener("change", () => {
    clearTimeout(mqT);
    mqT = setTimeout(() => { if (S.me && railOn() !== document.body.classList.contains("rail-on")) { drawTop(); render(); } }, 200);
  });
}
// Ширина перешла 380/720px (поворот телефона, окно Telegram Desktop): название в шапке
// выбирает размер при отрисовке — без этого после поворота оно остаётся крупным и теснит флаг
if (window.matchMedia) {
  let lkT = 0;
  const lkRedraw = () => {
    clearTimeout(lkT);
    lkT = setTimeout(() => {
      // Окно «О сервере» привязано к прежнему флагу и виду (лист/выпадающее) — закрыть до перерисовки
      const o = document.querySelector(".sinfo");
      if (o && o.parentNode && o.parentNode.close) o.parentNode.close();
      drawTop();
    }, 150);
  };
  ["(max-width: 380px)", "(max-width: 720px)"].forEach((q) => {
    const m = matchMedia(q);
    if (m.addEventListener) m.addEventListener("change", lkRedraw); else if (m.addListener) m.addListener(lkRedraw);
  });
}
drawTop();
window.AWG_STARTED = true;      // icons.js: старт прошёл — его отчёт об ошибке запуска больше не нужен
// Telegram Desktop для Windows без Microsoft Edge WebView2 Runtime открывает
// панель в старом Edge 18: вид упрощён. Подсказать, как вернуть современный
// движок (закрыл — до завтра не показываем)
const WV2_URL = "https://developer.microsoft.com/ru-ru/microsoft-edge/webview2/consumer";
if (tg && tg.initData && /Edge\/1\d\./.test(navigator.userAgent) && pref("wv2", "") !== new Date().toDateString()) {
  const bar = h("div", { class: "card warn wv2", style: "margin:10px 14px 0" },
    "Telegram открыл панель в старом движке Edge — вид упрощён. Поставь Microsoft Edge WebView2 Runtime и перезапусти Telegram: "
    + "панель будет как на телефоне. ",
    h("a", { href: WV2_URL, onclick: (ev) => { ev.preventDefault(); if (tg.openLink) tg.openLink(WV2_URL); else window.open(WV2_URL, "_blank", "noopener"); } },
      "Скачать WebView2"),
    " · ",
    h("a", { href: "#", onclick: (ev) => { ev.preventDefault(); setPref("wv2", new Date().toDateString()); bar.remove(); } }, "Скрыть"));
  document.body.insertBefore(bar, root);
}
if (WEB) {
  webStart();
} else if (!tg || !tg.initData) {
  // Адрес открыли в браузере: панель живёт в Telegram — кнопка открыть его.
  // Имени бота здесь нет: без подписи страница о сервере не говорит ничего
  root.replaceChildren(h("div", { class: "card open-tg" },
    h("img", { class: "logo tz big", src: tzIcon(true), alt: "" }),
    h("h3", {}, "Панель открывается в Telegram"),
    h("div", { class: "muted" }, "В чате с ботом — кнопка «Меню» слева от поля ввода."),
    h("a", { class: "btn btn-primary btn-block", href: "tg://" }, icon("send"), "Открыть Telegram"),
    h("a", { class: "muted small", href: "https://web.telegram.org/", target: "_blank", rel: "noopener" }, "или Telegram Web")));
} else {
  render();
  // Версия и сервер в шапке — для экранов, открытых не с обзора
  if (curPath() !== "/") refreshStatus();
}
