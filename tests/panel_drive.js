const { chromium } = require("playwright");
const fs = require("fs");
const say = (...a) => fs.appendFileSync(process.argv[4] + "/run.log", a.join(" ") + "\n");
const [port, initData, out, theme, profile, sandboxRoot] = process.argv.slice(2);
const T = (ms) => ms * (Number(process.env.AWG_PANEL_SLOW) || 2);
// Волна флага без видеокарты считается процессором и грузит все части теста: рисует её только шаг про
// флаг (sessionStorage gl), остальные видят неподвижную картинку — как на машине без WebGL
const noGl = () => {
  const get = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (kind, ...a) {
    let on = false;
    try { on = !!sessionStorage.getItem("gl"); } catch (_) { /* без хранилища — без волны */ }
    return /webgl/.test(kind) && !on ? null : get.call(this, kind, ...a);
  };
};
(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 });
  await ctx.route(/telegram\.org/, (r) => r.abort());
  await ctx.addInitScript(noGl);
  await ctx.addInitScript(({ initData, theme }) => {
    const noop = () => {};
    window.__log = [];
    window.Telegram = { WebApp: {
      initData, colorScheme: theme, ready: noop, expand: noop, onEvent: noop, close: () => window.__log.push("close"),
      BackButton: { show: () => window.__log.push("back:show"), hide: () => window.__log.push("back:hide"), onClick: (f) => { window.__back = f; } },
      HapticFeedback: { notificationOccurred: (t) => window.__log.push("haptic:" + t) },
      showConfirm: (t, cb) => { window.__log.push("confirm:" + t); cb(true); },
      showAlert: (t) => { window.__log.push("alert:" + t); },
    } };
    // Подсказки живут 2 с — каждую записываем: шаг под нагрузкой доходит до проверки позже
    window.__toasts = [];
    new MutationObserver((ms) => ms.forEach((m) => m.addedNodes.forEach((n) => {
      if (n.nodeType === 1 && n.classList.contains("toast")) window.__toasts.push(n.textContent.replace(/\s+/g, " ").trim());
    }))).observe(document, { childList: true, subtree: true });
    // Сценарий ниже — про «Классику» (нижняя панель разделов); «Карточки» — в конце
    try {
      const v = JSON.parse(localStorage.getItem("awg-look") || "null") || {};
      if (!v.skin) { v.skin = "toolza"; localStorage.setItem("awg-look", JSON.stringify(v)); }
    } catch (_) { /* без localStorage — как есть */ }
  }, { initData, theme });
  const page = await ctx.newPage();
  // Части панели идут разом с другими наборами: под полной загрузкой ответ awg2 — секунды.
  // Короткие ожидания — с запасом T (AWG_PANEL_SLOW, по умолчанию вдвое)
  page.setDefaultTimeout(30000);
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e));
  // Адрес упавшего запроса — в сообщении: «Failed to load resource» сам его не называет
  page.on("console", (m) => { if (m.type() === "error" && !/telegram\.org|ERR_FAILED/.test(m.text()))
    errors.push("console: " + m.text() + ((m.location() || {}).url ? " " + m.location().url : "")); });
  const base = `https://127.0.0.1:${port}/`;
  // Снимки — только когда их оставляют (AWG_PANEL_SHOTS): иначе это время впустую
  const SHOTS = !!process.env.AWG_PANEL_SHOTS;
  const shot = async (name) => { if (!SHOTS) return; await page.waitForTimeout(500); await page.screenshot({ path: `${out}/${name}.png`, fullPage: true }); };
  // Сводки бот держит в кэше AWG_API_CACHE_TTL секунд: файлы поменяли мимо awg2 — ждём его
  const CACHE_WAIT = Number(process.env.AWG_API_CACHE_TTL || 5) * 1000 + 500;
  const noNull = async () => {
    const bad = await page.evaluate(() => [...document.querySelectorAll("#app, #app *")].some((el) =>
      [...el.childNodes].some((n) => n.nodeType === 3 && (/^(null|undefined|false)$/.test(n.textContent.trim())
        || /\[object \w+\]/.test(n.textContent)))));
    if (bad) throw new Error("на экране текст null/undefined/[object …]");
  };
  // Тот же адрес браузер навигацией не считает — тогда перезагружаем страницу
  const nav = async (hash, sel = "h1") => {
    if (page.url() === base + "#" + hash) await page.reload({ waitUntil: "domcontentloaded" });
    else await page.goto(base + "#" + hash, { waitUntil: "domcontentloaded" });
    await page.waitForSelector(sel);
    // Прежний экран ещё уезжает (fx.js) — в нём могло найтись то же самое: ждём в новом
    if (await page.locator(".fxg").count()) { await page.waitForSelector(".fxg", { state: "detached" }); await page.waitForSelector(sel); }
    // Обзор сперва рисуется из снимка на устройстве — проверки идут по свежему
    if (hash === "/") await page.waitForFunction(() => !/обновляю/.test((document.querySelector(".head .eyebrow") || {}).textContent || ""), null, { timeout: T(20000) });
    await page.waitForTimeout(300); await noNull();
  };
  // Подсказка прошлого шага не должна сойти за итог этого
  // Первая строка ошибки и чего ждали: у таймаута Playwright локатор — в журнале вызова ниже
  const why = (e) => { const t = String(e), w = /waiting for ([^\n\u001b]+)/.exec(t); return t.split("\n")[0] + (w ? " — ждали: " + w[1] : ""); };
  // Разделы сценария: AWG_PANEL_SECTIONS=server,ru — только их шаги (части идут разом,
  // у каждой свой стенд); раздел — строкой SECTION, время шага — строкой TIME
  const SECTIONS = process.env.AWG_PANEL_SECTIONS ? new Set(process.env.AWG_PANEL_SECTIONS.split(",")) : null;
  let sec = "head";
  const section = (name) => { sec = name; say("SECTION", name); };
  const step = async (name, fn) => {
    if (SECTIONS && !SECTIONS.has(sec)) return;
    const t0 = Date.now();
    await page.evaluate(() => { document.querySelectorAll(".toast").forEach((t) => t.remove()); window.__toasts = []; });
    try { await fn(); await noNull(); say("OK  ", name); } catch (e) { say("FAIL", name, why(e)); errors.push(name + ": " + e); }
    say("TIME", ((Date.now() - t0) / 1000).toFixed(1), name);
  };

  // Подсказка с текстом (без учёта регистра) или по выражению — из записанных; найденная
  // вычёркивается: одинаковая подсказка второго действия ждётся заново
  const toastSeen = (t, opt = {}) => page.waitForFunction(([s, re]) => {
    const all = window.__toasts || [], m = re && new RegExp(re[0], re[1]);
    const i = all.findIndex((x) => (m ? m.test(x) : x.toLowerCase().includes(s.toLowerCase())));
    if (i >= 0) all.splice(i, 1);
    return i >= 0;
  }, [t instanceof RegExp ? null : t, t instanceof RegExp ? [t.source, t.flags] : null], { timeout: opt.timeout || 30000, polling: 50 });
  const alerts = async () => (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("alert:"));
  const expectAlert = async (text, fn) => {
    const before = (await alerts()).length;
    await fn();
    // Окно — после ответа сервера: ждём его появления, а не вслепую
    await page.waitForFunction(([n, t]) => window.__log.filter((l) => l.startsWith("alert:")).slice(n).some((a) => a.includes(t)),
      [before, text], { timeout: T(15000), polling: 50 }).catch(() => {});
    const got = (await alerts()).slice(before);
    if (!got.some((a) => a.includes(text))) throw new Error(`ждали окно «${text}», было: ${JSON.stringify(got)}`);
    // Ожидаемые окна — не ошибки: из итогового списка их убираем
    await page.evaluate(() => { window.__log = window.__log.filter((l) => !l.startsWith("alert:")); });
  };

  await step("обзор", async () => {
    await nav("/", ".head h1");
    const t = await page.evaluate(() => document.documentElement.dataset.theme);
    if (t !== theme) throw new Error(`тема ${t}, а Telegram — ${theme}`);
    await page.waitForSelector(".top .lockup");
    await page.waitForSelector(".top .lock img");                    // знак в шапке — на телефоне и в Mini App
    if (/beta/.test(await page.getAttribute(".top .lockup", "aria-label"))) throw new Error("пометка «бета» на стабильном канале");
    if (await page.locator("#tabbar a").count() !== 5) throw new Error("ждали нижнюю панель: 4 раздела и «Ещё»");
    if (!await page.evaluate(() => window.AWG_STARTED) || await page.locator(".boot-fail").count()) throw new Error("старт не отмечен");
    await shot("01-home");
  });

  await step("шапка: флаг страны сервера, «О сервере» — по нажатию на флаг", async () => {
    await nav("/", ".head h1");
    const nl = profile !== "none", box = "[data-name=server-info]";
    if (nl) {
      if (await page.getAttribute(".top .cflag svg.flag", "aria-label") !== "Нидерланды") throw new Error("нет флага Нидерландов");
    } else await page.waitForSelector(".top .cflag .cc svg");          // страна не известна — глобус
    if (await page.locator(".top .sib").count()) throw new Error("кнопка «i» лишняя — окно по флагу");
    // Подпись для чтения с экрана — как всплывающая: о сервере, страна и состояние
    const nm = await page.getAttribute(".top .cflag", "aria-label");
    if (!/^О сервере · .*(awg0|сервер не создан)/.test(nm) || nm !== await page.getAttribute(".top .cflag", "title")) throw new Error("подпись флага: " + nm);
    await page.click(".top .cflag");
    await page.waitForSelector(box);
    const t = await page.textContent(box);
    if (nl ? !/Нидерланды/.test(t) || !/awg0 (работает|не поднят)/.test(t) || !/AWG \d\.\d · \d+\/udp/.test(t)
      : !/Страна не определена/.test(t) || !/сервер не создан/.test(t)) throw new Error("окно «О сервере»: " + t);
    // Лист снизу — снимок экрана, а не всей страницы
    await page.waitForTimeout(300);
    if (SHOTS) await page.screenshot({ path: `${out}/01b-server-info.png` });
    // Скрыть имя и адрес — тут же, окно остаётся открытым; и вернуть
    await page.click(`${box} button:has-text('Скрыть адрес')`);
    await page.waitForSelector(`${box} b.hid >> text=скрыто`);
    // Скрыт и порт: он часть адреса (как и на схеме маршрутов)
    if (nl && /\d+\/udp/.test(await page.textContent(box))) throw new Error("адрес скрыт, а порт в окне виден");
    await page.click(`${box} button:has-text('Показать адрес')`);
    await page.waitForSelector(`${box} button:has-text('Скрыть адрес')`);
    if (await page.locator(`${box} b.hid`).count()) throw new Error("адрес не вернулся");
    await page.keyboard.press("Escape");
    await page.waitForSelector(box, { state: "detached" });
    // Шапка при переключении перерисована — фокус всё равно возвращается на флаг, а не на страницу
    if (!await page.evaluate(() => document.activeElement === document.querySelector(".top .cflag"))) throw new Error("после Esc фокус не на флаге");
    // Узкий телефон: название не уходит под флаг
    const vp = page.viewportSize();
    await page.setViewportSize({ width: 360, height: vp.height });
    await page.waitForTimeout(200);
    const fit = await page.evaluate(() => {
      const l = document.querySelector(".top .lockup").getBoundingClientRect(), f = document.querySelector(".top .cflag").getBoundingClientRect();
      return { lockup: l.right, flag: f.left };
    });
    if (fit.lockup > fit.flag + 0.5) throw new Error("на 360 название заходит под флаг: " + JSON.stringify(fit));
    // Страна не из списка флагов (код буквами) и неизвестная (глобус): цель касания не уже 32px
    await page.setViewportSize(vp);
    await page.evaluate(() => { window.__st0 = S.status; });
    for (const cc of ["ZA", ""]) {
      const wd = await page.evaluate((cc) => { S.status = Object.assign({}, S.status, { country: cc }); drawTop();
        return document.querySelector(".top .cflag").getBoundingClientRect().width; }, cc);
      if (wd < 32) throw new Error(`флаг «${cc || "глобус"}» ${wd}px — уже цели касания 32px`);
    }
    await page.evaluate(() => { S.status = window.__st0; drawTop(); });
    // Узкое окно: «Показать адрес» не вылезает за кнопку
    await page.setViewportSize({ width: 320, height: vp.height });
    await page.waitForTimeout(300);          // шапка перерисовывается после смены ширины (и закрывает окно)
    await page.click(".top .cflag");
    await page.waitForSelector(box);
    await page.click(`${box} .seye`);
    const eye = await page.evaluate(() => { const b = document.querySelector(".sinfo .seye"); return { text: b.textContent, sw: b.scrollWidth, cw: b.clientWidth }; });
    if (eye.sw > eye.cw) throw new Error("на 320 «Показать адрес» шире кнопки: " + JSON.stringify(eye));
    await page.click(`${box} .seye`);
    await page.keyboard.press("Escape");
    await page.waitForSelector(box, { state: "detached" });
    await page.setViewportSize(vp);
    // Широкий экран: окно выпадает из флага
    await page.setViewportSize({ width: 1366, height: 900 });
    await page.waitForTimeout(300);          // шапка перерисовывается после смены ширины
    await page.click(".top .cflag");
    await page.waitForSelector(`${box}.pop`);
    const pos = await page.evaluate(() => {
      const b = document.querySelector(".top .cflag").getBoundingClientRect(), p = document.querySelector(".sinfo.pop").getBoundingClientRect();
      return { gap: p.top - b.bottom, left: Math.abs(p.left - b.left), w: p.width };
    });
    if (pos.gap < 0 || pos.gap > 20 || pos.left > 2) throw new Error("окно не под флагом: " + JSON.stringify(pos));
    await shot("01c-server-info-pc");
    await page.keyboard.press("Escape");
    await page.waitForSelector(box, { state: "detached" });
    // Окно открыто, а ширина перешла 720 (окно Telegram Desktop, поворот): шапка перерисовывается,
    // окно прежнего флага и вида закрывается, а не висит в стороне поверх экрана
    await page.click(".top .cflag");
    await page.waitForSelector(`${box}.pop`);
    await page.setViewportSize(vp);
    await page.waitForSelector(box, { state: "detached", timeout: T(3000) })
      .catch(() => { throw new Error("после смены ширины окно «О сервере» осталось открытым"); });
    await page.waitForTimeout(300);
  });

  await step("уже открытый экран — сразу прежний вид, без «Загрузка…», свежий — следом", async () => {
    await nav("/", ".head h1");
    await nav("/clients", "#app .search input");
    const r = await page.evaluate(() => { location.hash = "/"; return new Promise((ok) => setTimeout(() =>
      ok({ spin: !!document.querySelector("#app > .spin"), h1: !!document.querySelector("#app .head h1") }), 30)); });
    if (r.spin || !r.h1) throw new Error("снимок не показан: " + JSON.stringify(r));
    await page.waitForSelector("#app:not(.reloading) .head h1");
  });

  await step("старый движок (Edge 18 в Telegram Desktop): без новых API панель работает", async () => {
    const p3 = await ctx.newPage();
    const errs = [];
    p3.on("pageerror", (e) => errs.push(String(e)));
    await p3.addInitScript(() => {
      window.AWG_FORCE_NOGAP = true;                // и обход gap у flex — как без его поддержки
      Object.defineProperty(navigator, "userAgent", { get: () => "Mozilla/5.0 (Windows NT 10.0; Win64; x64; WebView/3.0) "
        + "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/70.0.3538.102 Safari/537.36 Edge/18.26300" });
      delete Array.prototype.flat; delete Object.fromEntries; delete String.prototype.trimStart; delete Blob.prototype.text;
      [Element, Document, DocumentFragment].forEach((C) => { delete C.prototype.replaceChildren; });
      const M = CanvasRenderingContext2D.prototype.measureText;
      CanvasRenderingContext2D.prototype.measureText = function (t) { return { width: M.call(this, t).width }; };
      const R = RegExp;
      window.RegExp = function (src, fl) {
        if (/\\p\{/.test(String(src)) && /u/.test(fl || "")) throw new SyntaxError("Invalid regular expression: invalid escape in unicode pattern");
        return new R(src, fl);
      };
      window.RegExp.prototype = R.prototype;
    });
    await p3.goto(base + "#/", { waitUntil: "domcontentloaded" });
    await p3.waitForSelector(".head h1");
    await p3.waitForSelector(".top .lockup text");
    if (await p3.locator(".boot-fail").count()) throw new Error(await p3.textContent(".boot-fail"));
    if (!await p3.locator("#tabbar a svg").count()) throw new Error("иконки нижней панели не нарисованы");
    if (!await p3.locator("[data-gapm]").count()) throw new Error("обход gap у flex не сработал");
    if (!await p3.locator(".wv2 a:has-text('Скачать WebView2')").count()) throw new Error("нет подсказки про WebView2");
    for (const [hash, sel] of [["#/clients", "#app .search input"], ["#/server", "#app h1"], ["#/tunnels", "#app h1"]]) {
      await p3.evaluate((x) => { location.hash = x; }, hash);
      await p3.waitForSelector(sel);
    }
    if (errs.length) throw new Error(errs.join(" | "));
    await p3.close();
  });

  await step("не запустилась — причина на экране, а не вечная «Загрузка…»", async () => {
    const p2 = await ctx.newPage();
    await p2.route(/\/app\.js(\?|$)/, (r) => r.abort());
    await p2.goto(base, { waitUntil: "domcontentloaded" });
    await p2.waitForSelector(".boot-fail >> text=не загрузился app.js", { timeout: T(5000) });
    if (/\?v=/.test(await p2.textContent(".boot-fail"))) throw new Error("в причине — отпечаток версии из адреса скрипта");
    if (!await p2.locator(".boot-fail button:has-text('Повторить')").count()) throw new Error("нет кнопки «Повторить»");
    await p2.unroute(/\/app\.js(\?|$)/);
    await p2.route(/\/app\.js(\?|$)/, async (r) => { const res = await r.fetch(); r.fulfill({ response: res, body: "window.x = ;" }); });
    await p2.reload({ waitUntil: "domcontentloaded" });
    await p2.waitForSelector(".boot-fail >> text=/SyntaxError|Unexpected/", { timeout: T(5000) });
    await p2.close();
  });

  if (profile === "none") {
    // Сервера ещё нет: мастер создания целиком, первый клиент — сразу QR
    await step("главная без сервера", async () => {
      await page.waitForSelector("h1 >> text=Сервер не создан");
      await page.click("#tabbar a:has-text('Сервер')"); await page.waitForSelector("text=Создать сервер"); await shot("11-server-none");
    });
    await step("мастер создания", async () => {
      await page.click("button:has-text('Создать сервер')");
      await page.waitForSelector("h1 >> text=Создание сервера");
      // tools песочницы не знают ключа 3.1: причина и кнопка обновления модуля и tools
      await page.waitForSelector("text=amneziawg-tools не умеют 3.1");
      await page.waitForSelector("button:has-text('Обновить модуль и tools')");
      await page.click(".chip >> text=Мощный"); await page.waitForSelector(".chip >> text=Цепочка I1-I5");
      await page.waitForSelector("select >> nth=0");
      await shot("12-create-pro");
      // У сервера есть IPv6 — переключатель «Клиенты — по IPv6»; включён — поля домена нет
      await page.click(".card.item:has-text('Клиенты — по IPv6')");
      await page.waitForSelector("text=Домен для конфигов", { state: "detached" });
      await page.click(".card.item:has-text('Клиенты — по IPv6')");
      await page.waitForSelector("text=Домен для конфигов");
      await page.click(".chip >> text=AmneziaVPN");
      await page.click(".chip >> text=Пакет I1 (DNS)");
      await page.fill("input[placeholder^='случайная']", "10.66.1.7/25");
    });
    await step("мастер: неверная подсеть", async () => {
      await expectAlert("сеть /24", () => page.click("button.btn-primary:has-text('Создать сервер')"));
    });
    await step("мастер: сервер создан", async () => {
      await page.fill("input[placeholder^='случайная']", "10.66.1.7/24");
      await page.fill("input[placeholder='случайное']", "first");
      await page.click("button.btn-primary:has-text('Создать сервер')");
      await page.waitForSelector("text=Первый клиент", { timeout: 90000 });
      await shot("13-created");
      await page.click("text=Конфиг и QR");
      await page.waitForSelector("img.qr, .card.muted");
    });
    await step("обфускатор не установлен", async () => {
      await nav("/wgobf", "button:has-text('Установить')");
      await page.waitForSelector("text=STUN · видеозвонок");
      // DNS клиентов — списком: те же семь, что при создании сервера, без Яндекса
      const opts = await page.$$eval("select[data-name=wgobf-dns] option", (o) => o.map((x) => x.textContent));
      if (opts.length !== 7 || !opts.some((t) => t.startsWith("DNS4EU")) || !opts.some((t) => t.startsWith("OpenDNS"))
        || opts.some((t) => /Яндекс/.test(t))) throw new Error("DNS обфускатора: " + opts.join(" | "));
      await shot("14-wgobf-install");
    });
    await step("сервер после создания", async () => {
      await nav("/server", "text=Endpoint");
      await page.waitForSelector("text=10.66.1.0/24");
    });
    const log = await page.evaluate(() => window.__log);
    say("ALERTS", JSON.stringify(log.filter((l) => l.startsWith("alert:"))));
    say("ERRORS", JSON.stringify(errors));
    await browser.close();
    return;
  }
  await step("обзор: маршруты (схема и список), живая скорость, события", async () => {
    await nav("/", ".topo svg .node[data-c=alice]");
    await page.waitForSelector(".topo svg .node[data-srv]");
    await page.waitForSelector(".rseg button.on:has-text('схема')");
    // Список: полоса долей, выходы, клиенты чипами; выбор запоминается
    await page.click(".rseg button:has-text('список')");
    await page.waitForSelector(".rlist .rx .cchip >> text=\"alice\"");
    await page.waitForSelector(".rbar i");
    if (await page.$(".topo")) throw new Error("в списке осталась схема");
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector(".rseg button.on:has-text('список')");
    await page.click(".rseg button:has-text('схема')");
    await page.waitForSelector(".topo svg .node[data-c=alice]");
    await page.waitForSelector(".kpis .kpi >> nth=3");
    // Скорость — по двум замерам счётчиков awg0 (раз в 3 с)
    await page.waitForFunction(() => { const el = document.querySelector(".live .big .dn span"); return el && el.textContent !== "—"; },
      null, { timeout: T(15000) });
    // Много клиентов: схема той же высоты, столбец клиентов листается внутри, линии — за прокруткой
    const sc = await page.evaluate(() => {
      const el = document.createElement("div"); el.className = "topo"; el.style.width = "360px";
      document.querySelector(".topo").after(el);
      const rows = Array.from({ length: 30 }, (_, i) => ({ name: "demo-" + i, online: i < 2, handshake: 1, ago: 60, today: 0 }));
      topology(el, rows, exitsModel(rows, {}), "AWG");
      const col = el.querySelector(".tcl"), first = () => (el.querySelector("g.cl path") || {}).dataset;
      const r = { rows: el.querySelectorAll(".tcl .tc").length, h: el.querySelector("svg").getAttribute("height"),
        scrolls: col.scrollHeight > col.clientHeight, before: first() && first().c };
      col.scrollTop = 400; col.dispatchEvent(new Event("scroll"));
      return new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(() => { r.after = first() && first().c; el.remove(); ok(r); })));
    });
    if (sc.rows !== 30 || !sc.scrolls || +sc.h > 400 || !sc.before || sc.before === sc.after) throw new Error("прокрутка схемы: " + JSON.stringify(sc));
    // «В сети» по живым счётчикам: 45 с без единого пакета — не в сети, сводка и схема меняются на лету
    const rule = await page.evaluate(() => {
      const now = Date.now(), c = { name: "a", online: true };
      return [liveOnline(c, { since: now - 60000, at: now, act: {} }), liveOnline(c, { since: now - 60000, at: now, act: { a: now - 5000 } }),
        liveOnline(c, { since: now - 5000, at: now, act: {} }), liveOnline(c, { since: now - 60000, at: now - 20000, act: {} }),
        liveOnline({ name: "a", online: false }, { since: now - 5000, at: now, act: { a: now } })].join();
    });
    if (rule !== "false,true,true,true,true") throw new Error("правило «в сети»: " + rule);
    const before = await page.evaluate(() => +document.querySelector(".kpis .kpi .v span").textContent);
    if (await page.locator(".topo svg .node[data-c=alice] circle").count() !== 2) throw new Error("alice не в сети на схеме");
    await page.evaluate(() => { S.live.act = {}; S.live.since = Date.now() - 60000; });
    await page.waitForFunction((n) => +document.querySelector(".kpis .kpi .v span").textContent === n - 1, before, { timeout: T(10000) });
    await page.waitForFunction(() => document.querySelectorAll(".topo svg .node[data-c=alice] circle").length === 1, null, { timeout: T(5000) });
    await page.waitForSelector(".head .sub >> text=/^" + (before - 1) + " из /");
    await page.click(".topo svg .node[data-c=alice]");
    await page.waitForURL(/#\/client\/alice$/);
  });
  await step("обзор: при открытии — сразу снимок с устройства, свежие сводки — следом", async () => {
    await nav("/", ".head h1");
    const has = await page.evaluate(() => { try { return !!JSON.parse(localStorage.getItem("awg-home-snap")).main[1]; } catch (_) { return false; } });
    if (!has) throw new Error("снимок обзора не сохранился");
    // Свежая сводка задерживается: экран — сразу из снимка, с пометкой «обновляю…»
    let release; const gate = new Promise((ok) => { release = ok; });
    const slow = async (r) => { await gate; r.continue().catch(() => {}); };
    await page.route(/\/api\/status$/, slow);
    try {
      await page.reload({ waitUntil: "domcontentloaded" });
      await page.waitForSelector(".head .eyebrow >> text=обновляю", { timeout: T(5000) });
      if (!await page.$(".head h1") || await page.$("#app .spin")) throw new Error("из снимка не нарисовалось");
      release();
      await page.waitForFunction(() => !/обновляю/.test(document.querySelector(".head .eyebrow").textContent), null, { timeout: T(20000) });
    } finally { release(); await page.unroute(/\/api\/status$/, slow); }
    // Снимку 3 часа — показан с возрастом; старше суток — не показывается
    await page.evaluate(() => { const s = JSON.parse(localStorage.getItem("awg-home-snap")); s.at -= 3 * 3600000; localStorage.setItem("awg-home-snap", JSON.stringify(s)); });
    let release2; const gate2 = new Promise((ok) => { release2 = ok; });
    const slow2 = async (r) => { await gate2; r.continue().catch(() => {}); };
    await page.route(/\/api\/status$/, slow2);
    try {
      await page.reload({ waitUntil: "domcontentloaded" });
      await page.waitForSelector(".head .eyebrow >> text=/обновляю… данные .+ назад/", { timeout: T(5000) });
    } finally { release2(); await page.unroute(/\/api\/status$/, slow2); }
    await page.waitForFunction(() => !/обновляю/.test(document.querySelector(".head .eyebrow").textContent), null, { timeout: T(20000) });
    // Сводки (трафик, события) догружаются после экрана и сохраняют снимок заново — ждём их,
    // иначе свежий снимок затрёт состаренный и проверка упадёт сама по себе
    await page.waitForLoadState("networkidle").catch(() => {});
    await page.waitForTimeout(300);
    await page.evaluate(() => { const s = JSON.parse(localStorage.getItem("awg-home-snap")); s.at -= 25 * 3600000; localStorage.setItem("awg-home-snap", JSON.stringify(s)); });
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector(".head h1");
    if (/обновляю/.test(await page.textContent(".head .eyebrow"))) throw new Error("показан снимок старше суток");
  });
  await step("обзор: события — только нынешних клиентов (удалённый остаётся в журнале)", async () => {
    const logf = sandboxRoot + "/expire.log", was = fs.existsSync(logf) ? fs.readFileSync(logf, "utf8") : null;
    fs.writeFileSync(logf, "2026-01-01 10:00:00 expired: ghost (было 2025-12-31)\n2026-01-02 10:00:00 limit90: alice (5 ГБ)\n");
    try {
      await nav("/", ".head h1");
      await page.waitForSelector(".feed .ev");
      const t = await page.textContent(".feed");
      if (!/alice/.test(t) || /ghost/.test(t)) throw new Error("события: " + t);
    } finally { if (was === null) fs.unlinkSync(logf); else fs.writeFileSync(logf, was); }
  });
  await step("обзор: события — две строки, «ещё» до четырёх, «очистить» прячет их здесь, «вернуть» показывает снова", async () => {
    if (profile === "none") return;
    const logf = sandboxRoot + "/expire.log", was = fs.existsSync(logf) ? fs.readFileSync(logf, "utf8") : null, E = "[data-name=events]";
    const ev = (d, t) => `2026-02-${d} ${t}:00 limit: alice (50.0 ГБ)\n`;
    const rows = async (n) => { await page.waitForFunction(([e, k]) => document.querySelectorAll(e + " .feed > *").length === k, [E, n], { timeout: T(5000) })
      .catch(async () => { throw new Error(`строк ${await page.locator(E + " .feed > *").count()}, ждали ${n}`); }); };
    try {
      fs.writeFileSync(logf, ["01", "02", "03", "04", "05", "06"].map((d) => ev(d, "10:00")).join(""));
      await page.waitForTimeout(CACHE_WAIT);
      await page.evaluate(() => { localStorage.removeItem("awg-events-cut"); S.evOpen = false; });
      await nav("/", E + " .feed > *");
      await rows(2);
      const h2 = await page.evaluate((e) => document.querySelector(e).offsetHeight, E);
      await page.click(E + " >> text=ещё 2");
      await rows(4);
      await page.click(E + " >> text=очистить");
      await rows(0);
      await page.waitForSelector(E + " >> text=Новых событий нет");
      await page.waitForTimeout(400);
      const h0 = await page.evaluate((e) => document.querySelector(e).offsetHeight, E);
      if (h0 >= h2) throw new Error(`после очистки блок не уменьшился: ${h2} → ${h0}`);
      if (fs.readFileSync(logf, "utf8").split("\n").length !== 7) throw new Error("журнал на сервере изменился");
      // Пришло новое в ту же минуту, что и последнее прежнее, — видно только его
      fs.appendFileSync(logf, ev("06", "10:00"));
      await page.waitForTimeout(CACHE_WAIT);
      await nav("/", E);
      await rows(1);
      await page.click(E + " >> text=очистить");
      await page.click(E + " >> text=вернуть");
      await rows(2);
    } finally {
      await page.evaluate(() => { localStorage.removeItem("awg-events-cut"); S.evOpen = false; });
      if (was == null) fs.unlinkSync(logf); else fs.writeFileSync(logf, was);
      await page.waitForTimeout(CACHE_WAIT);
    }
  });
  await step("список", async () => { await nav("/clients", "[data-name]"); await page.waitForSelector(".head h1 >> text=Клиенты"); await shot("02-clients"); });
  await step("поиск", async () => {
    await page.fill("input[type=search]", "анн");
    const n = await page.locator("[data-name]").count();
    if (n !== 1) throw new Error("ожидался 1 клиент по заметке, найдено " + n);
    await page.fill("input[type=search]", "");
    // Список перерисовывается на каждую букву — поле поиска не должно терять фокус (на телефоне закрылась бы клавиатура)
    await page.click("input[type=search]");
    await page.keyboard.type("al");
    const focused = await page.evaluate(() => document.activeElement && document.activeElement.type === "search");
    const val = await page.inputValue("input[type=search]");
    if (!focused || val !== "al") throw new Error(`фокус потерян при вводе: focused=${focused} value=${val}`);
    await page.fill("input[type=search]", "");
  });
  await step("вид списком", async () => {
    await page.click(".seg button >> nth=1");
    await page.waitForSelector(".card.list [data-name=alice]");
    await page.click(".seg button >> nth=0");
    await page.waitForSelector(".ecard[data-name=alice]");
  });
  await step("карточка", async () => { await page.click("[data-name=alice] .name"); await page.waitForSelector("text=Мониторинг активности"); await shot("03-card"); });
  await step("мониторинг", async () => {
    await page.click("text=Мониторинг активности");
    await page.waitForSelector(".switch.on");
  });
  await step("трафик клиента: график по дням", async () => {
    await nav("/client/alice", ".chart.line path.ln");
    if (await page.locator(".chart.line .hit").count() !== 30) throw new Error("ждали 30 дней на линии");
    await page.locator(".chart.line .hit").nth(-3).click();
    await page.waitForSelector(".chart.line.sel");
    const cap = await page.textContent(".chart .cap");
    if (!/МБ|ГБ/.test(cap)) throw new Error("подпись дня без объёма: " + cap);
    await shot("03a-traffic");
  });
  await step("пустые графики: уход указателя не вызывает ошибку", async () => {
    const before = errors.length;
    await page.evaluate(() => {
      for (const box of [lineChart({ days: [], rx: [], tx: [] })]) {
        box.querySelector("svg").dispatchEvent(new Event("pointerleave"));
      }
    });
    await page.waitForTimeout(100);
    if (errors.length !== before) throw new Error(errors.slice(before).join(" | "));
  });
  await step("лимит трафика: готовый размер", async () => {
    await page.click(".actions button:has-text('Лимит')"); await page.waitForSelector(".sheet");
    await page.click(".sheet >> text=50 ГБ в месяц");
    await page.waitForSelector(".kv >> text=/из 50.0 ГБ за месяц/");
    await page.waitForSelector(".meter");
    await page.waitForSelector(".tag >> text=/лимит \\d+%/");
  });
  await step("лимит трафика: «50GB» — как parse_size в awg2", async () => {
    await nav("/client/alice/limit", "#app:not(.reloading) input");
    await page.fill("#app input", "50GB");
    await page.click("button:has-text('Сохранить')");
    await page.waitForSelector(".kv >> text=/из 50.0 ГБ за месяц/");
  });
  await step("лимит трафика: свой размер «всего»", async () => {
    // Экран был открыт шагом выше — сначала снимок; поле — из свежего
    await nav("/client/alice/limit", "#app:not(.reloading) input");
    await page.fill("#app input", "1.5T");
    await page.click(".seg button:has-text('Всего')");
    await page.click("button:has-text('Сохранить')");
    await page.waitForSelector(".kv >> text=/из 1.5 ТБ всего/");
    await shot("03b-limit");
    await page.click(".actions button:has-text('Лимит')"); await page.waitForSelector(".sheet");
    await page.click(".sheet >> text=Снять лимит");
    await page.waitForSelector(".kv >> text=нет");
  });
  await step("лимит трафика: исчерпал — замедлять (сразу, без «Сохранить»), в карточке видно", async () => {
    await nav("/client/alice/limit", "#app:not(.reloading) input");
    await page.waitForSelector("[data-name=limit-mode] button.on[data-v=block]");
    await page.click("[data-name=limit-mode] button[data-v='2']");
    await toastSeen("замедлять до 2 Мбит/с");
    await page.waitForSelector("[data-name=limit-mode] button.on[data-v='2']");
    await page.fill("#app input", "10G");
    await page.click("button:has-text('Сохранить')");
    await page.waitForSelector(".kv >> text=/из 10.0 ГБ за месяц · исчерпал — 🐢 до 2 Мбит\\/с/");
    await shot("03c-limit-slow");
    await nav("/client/alice/limit", "#app:not(.reloading) input");
    await page.click("[data-name=limit-mode] button[data-v=block]");
    await page.waitForSelector("[data-name=limit-mode] button.on[data-v=block]");
    await nav("/client/alice", ".actions");
    await page.click(".actions button:has-text('Лимит')"); await page.waitForSelector(".sheet");
    await page.click(".sheet >> text=Снять лимит");
    await page.waitForSelector(".kv >> text=нет");
  });
  await step("скорость: готовая из листа — в карточке строкой и меткой", async () => {
    await page.waitForSelector(".kv >> text=без ограничения");
    await page.click(".actions button:has-text('Скорость')"); await page.waitForSelector(".sheet");
    await page.click(".sheet >> text=20 Мбит/с");
    await page.waitForSelector(".kv >> text=20 Мбит/с");
    await page.waitForSelector(".tag >> text=20 Мбит/с");
    await shot("03d-speed");
  });
  await step("скорость: своя — проверка ввода, 35, «Без ограничения»", async () => {
    await nav("/client/alice/speed", "#app:not(.reloading) input");
    if (await page.inputValue("#app input") !== "20") throw new Error("поле без текущей скорости");
    await expectAlert("целое число", async () => { await page.fill("#app input", "0.5"); await page.click("button:has-text('Сохранить')"); });
    await page.fill("#app input", "35");
    await page.click("button:has-text('Сохранить')");
    await page.waitForSelector(".kv >> text=35 Мбит/с");
    await nav("/client/alice/speed", "#app:not(.reloading) input");
    await page.click("button:has-text('Без ограничения')");
    await page.waitForSelector(".kv >> text=без ограничения");
  });
  await step("QR", async () => { await page.click("text=Конфиг и QR"); await page.waitForSelector("img.qr"); await shot("04-qr"); });
  await step("ссылка на 5 минут: создаётся, открывается без входа (QR, текст, файл), отзывается", async () => {
    await page.click("[data-name=share] button:has-text('Ссылка на 5 минут')");
    await page.waitForSelector("[data-name=share] input");
    const link = await page.inputValue("[data-name=share] input");
    if (!new RegExp("^https://127\\.0\\.0\\.1:" + port + "/s/[A-Za-z0-9_-]{32}$").test(link)) throw new Error("ссылка: " + link);
    await page.waitForSelector("[data-name=share] >> text=/действует ещё [45]:\\d\\d/");
    await shot("04b-share");
    // Получатель: без Telegram и без входа
    const p2 = await ctx.newPage();
    await p2.goto(link);
    if (await p2.locator("text=PrivateKey").count()) throw new Error("конфиг на странице до нажатия");
    await p2.click("#show");
    await p2.waitForSelector("#box:not([hidden])");
    if (!await p2.locator("#qr[src^='data:image/png']").count() && !await p2.locator("#noqr:not([hidden])").count()) throw new Error("ни QR, ни пояснения");
    if (!/PrivateKey/.test(await p2.textContent("#text"))) throw new Error("нет текста конфига");
    if (await p2.textContent("#fname") !== "alice.conf") throw new Error("имя файла: " + await p2.textContent("#fname"));
    if (SHOTS) await p2.screenshot({ path: `${out}/04c-share-page.png`, fullPage: true });
    await page.click("[data-name=share] button:has-text('Отозвать')");
    await toastSeen("Ссылка отозвана");
    await p2.reload();
    await p2.waitForSelector("text=Ссылка недействительна");
    await p2.close();
  });
  await step("в чат (одна кнопка, без ZIP — он только в веб-панели)", async () => {
    if (await page.$(".confbtns") || await page.$("button:has-text('ZIP')")) throw new Error("в Mini App кнопка ZIP");
    await page.click("text=Отправить файл в чат"); await toastSeen("Файл и QR");
  });
  await step("срок", async () => {
    await nav("/client/alice", "text=Срок");
    await page.click(".actions button:has-text('Срок')"); await page.waitForSelector(".sheet"); await shot("05-expire-sheet");
    await page.click(".sheet >> text=7 дней"); await page.waitForSelector(".sgrid >> text=/^6д/");
  });
  await step("смена экрана закрывает лист и «Тему»: выбор в них уже ни к чему", async () => {
    await nav("/clients", "[data-name=alice]");
    await page.click("[data-name=alice] .name");
    await page.waitForURL(/#\/client\/alice$/);
    await page.click(".actions button:has-text('Срок')"); await page.waitForSelector(".sheet");
    await page.evaluate(() => window.__back());                     // кнопка «Назад» Telegram
    await page.waitForURL(/#\/clients$/);
    await page.waitForFunction(() => !document.querySelector(".sheet-bg"), null, { timeout: T(3000) })
      .catch(() => { throw new Error("лист срока остался поверх списка"); });
    await page.click(".top button[aria-label='Тема']");
    await page.waitForSelector(".drawer.on >> text=Тема");
    await page.evaluate(() => { location.hash = "/server"; });
    await page.waitForSelector("text=Endpoint");
    if (await page.locator(".drawer.on").count()) throw new Error("«Тема» осталась поверх нового экрана");
  });
  await step("новый клиент", async () => {
    await nav("/add", "input");
    // Кнопка со случайным именем — одна иконка: подпись для чтения с экрана и всплывающая нужны
    if (await page.locator("button[aria-label='Случайное имя'][title='Случайное имя']").count() !== 1) throw new Error("кнопка «🎲» без подписи");
    // Случайное имя — 6 букв и цифра, каждый раз новое
    const seen = new Set();
    for (let i = 0; i < 5; i++) {
      await page.click("button[aria-label='Случайное имя']");
      const v = await page.inputValue("input");
      if (!/^[a-z]{6}[0-9]$/.test(v)) throw new Error("случайное имя не по форме: " + v);
      seen.add(v);
    }
    if (seen.size < 4) throw new Error("случайные имена повторяются: " + [...seen]);
    await page.fill("input", "carol");
    await page.selectOption("select", "+1d");
    await shot("06-add");
    await page.click("text=Создать");
    await page.waitForURL(/#\/client\/carol\/qr/); await page.waitForSelector("img.qr, .card.muted");
    // Exit-ноды на всех: под QR — маршрут, общий выход отмечен; ссылки на диагностику тут нет
    await page.waitForSelector("[data-name=route] .rchips button[data-v=shared].on");
    if (await page.$("[data-name=route] >> text=Куда идёт адрес")) throw new Error("под QR — ссылка «Куда идёт адрес»");
  });
  await step("переименование: «Назад» не ведёт на карточку со старым именем", async () => {
    await nav("/clients", "[data-name=carol]");
    await page.click("[data-name=carol] .name");
    await page.waitForURL(/#\/client\/carol$/);
    await page.click(".actions button:has-text('Имя')");
    await page.waitForURL(/#\/client\/carol\/rename$/);
    await page.waitForSelector("#app input");
    await page.fill("#app input", "dave");
    await page.click("button:has-text('Сохранить')");
    await page.waitForURL(/#\/client\/dave$/);
    await page.waitForSelector("text=Мониторинг активности");
    await page.evaluate(() => window.__back());
    await page.waitForURL(/#\/clients$/, { timeout: T(5000) }).catch(() => { throw new Error("«Назад» после переименования: " + page.url()); });
    await nav("/client/dave/rename", "#app input");
    await page.fill("#app input", "carol");
    await page.click("button:has-text('Сохранить')");
    await page.waitForURL(/#\/client\/carol$/);
  });
  await step("мимикрия клиента: с вопросом и один запрос на двойной тап", async () => {
    await nav("/client/carol/mimicry", ".item");
    let n = 0;
    const count = (r) => { if (/"client","mimicry"/.test(r.postData() || "")) n++; };
    page.on("request", count);
    await page.evaluate(() => { const it = [...document.querySelectorAll(".item")].find((x) => /Без I1-I5/.test(x.textContent)); it.click(); it.click(); });
    await page.waitForURL(/#\/client\/carol\/qr$/);
    await page.waitForTimeout(500);
    page.off("request", count);
    const asked = (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("confirm:Сменить мимикрию carol"));
    if (n !== 1 || asked.length !== 1) throw new Error(`запросов ${n}, вопросов ${asked.length}`);
  });
  await step("массовое создание: количество — только целое", async () => {
    await nav("/bulk", "input");
    await page.fill("input >> nth=0", "t");
    await page.fill("input[type=number]", "2.5");
    await expectAlert("Количество", () => page.click("button.btn-primary:has-text('Создать')"));
  });
  await step("массовое создание", async () => {
    await nav("/bulk", "input");
    await page.fill("input >> nth=0", "t");
    await page.fill("input[type=number]", "2");
    await page.click("text=Создать");
    await page.waitForSelector("text=Создано: 2", { timeout: 60000 });
    await shot("07-bulk-done");
  });
  await step("выбрать и удалить", async () => {
    await nav("/clients", "[data-name]");
    await page.click(".ctools button:has-text('Выбрать')");
    await page.click("[data-name=t-001] .name"); await page.click("[data-name=t-002] .name");
    await shot("08-select");
    await page.click(".bar >> text=Удалить");
    await toastSeen("Удалено: 2");
    // Список обновляется на месте: удалённые строки уходят, как только придёт новый
    await page.waitForSelector("[data-name=t-001]", { state: "detached", timeout: T(10000) }).catch(() => { throw new Error("t-001 остался"); });
    await page.waitForSelector("[data-name]");
  });
  await step("мимикрия", async () => {
    await nav("/client/alice/mimicry", ".item");
    await page.waitForSelector(".item:has-text('Как у сервера') .sub");
    // Крупный QUIC в цепочку не влезает: при «Цепочке» так и сказано, у DNS и при «Только I1» — нет
    await page.click(".chip >> text=Цепочка I1-I5");
    const w = await page.textContent("[data-name=mim-quic] .sub.warn").catch(() => "");
    if (!/только I1/.test(w) || await page.$("[data-name=mim-dns] .sub.warn")) throw new Error("цепочка QUIC: " + w);
    await page.click(".chip >> text=Только I1");
    if (await page.$("[data-name=mim-quic] .sub.warn")) throw new Error("предупреждение при «Только I1»");
    const gap = await page.evaluate(() => {
      const card = document.querySelector("[data-name=mim-quic]").closest(".card"), ch = card.previousElementSibling;
      return ch && ch.matches(".chips") ? Math.round((card.getBoundingClientRect().top - ch.getBoundingClientRect().bottom) / zoomRect()) : -1;
    });
    if (gap < 10) throw new Error("чипы уровня впритык к списку: " + gap);
    await shot("09-mimicry");
  });
  await step("удалить клиента: возврат к списку, первое «Назад» уводит с него", async () => {
    await nav("/clients", "[data-name=carol]");
    await page.click("[data-name=carol] .name");
    await page.waitForURL(/#\/client\/carol$/);
    await page.click("text=Удалить клиента");
    await page.waitForURL(/#\/clients$/);
    await page.waitForSelector("[data-name=carol]", { state: "detached" });
    await page.evaluate(() => window.__back());
    await page.waitForFunction(() => location.hash !== "#/clients", null, { timeout: T(5000) })
      .catch(() => { throw new Error("после удаления в истории — второй список подряд"); });
  });

  // ── Сервер ──
  section("server");
  await step("сервер", async () => {
    await nav("/server", "text=Endpoint"); await page.waitForSelector("text=Модуль ядра"); await shot("20-server");
    // Сервер на 2.0 — обычный выбор: подсказка о 3.1 не висит предупреждением (переход — в «Протоколе»)
    for (const t of await page.locator("#app .card.warn").allTextContents()) if (/3\.1/.test(t)) throw new Error("плашка про 3.1: " + t);
  });
  await step("рестарт awg0 — с вопросом, как в палитре", async () => {
    await page.click(".ecard button:has-text('Рестарт')"); await page.waitForSelector(".toast");
    if (!(await page.evaluate(() => window.__log)).some((l) => l.startsWith("confirm:Перезапустить awg0"))) throw new Error("без подтверждения");
  });
  await step("протокол", async () => { await nav("/server/proto", "text=Перейти на 3.1"); await shot("21-proto"); });
  await step("параметры AWG", async () => {
    await nav("/server/params", "input[data-key=Jc]");
    await shot("21b-params");
    await page.fill("input[data-key=Jc]", "7");
    await page.waitForSelector("input[data-key=Jc].chg");
    await page.waitForSelector(".bar button.btn-primary:not([disabled])");
    // S1 у сервера случайный (профиль none создаёт свой) — совпадение длин считаем от него
    const s1 = Number(await page.inputValue("input[data-key=S1]"));
    const s2 = await page.inputValue("input[data-key=S2]");
    await page.fill("input[data-key=S2]", String(s1 + 56));
    await page.waitForSelector(".card.bad >> text=S1 и S2");
    await page.waitForSelector(".bar button.btn-primary[disabled]");
    if (/\bnull\b/.test(await page.textContent("#app"))) throw new Error("в форме «null»");
    await shot("21c-params-error");
    await page.fill("input[data-key=S2]", s2);
    const s4 = await page.inputValue("input[data-key=S4]");
    await page.fill("input[data-key=S4]", s4 === "20" ? "21" : "20");
    await page.waitForSelector("input[data-key=S4].chg");
    await page.waitForSelector(".bar button.btn-primary:not([disabled])");
    await page.click(".bar button.btn-primary");
    await page.waitForSelector(".sheet >> text=Клиентам нужны новые конфиги");
    await page.click(".sheet button:has-text('Все конфиги архивом')");
    await toastSeen("Архив всех конфигов");
    await page.waitForFunction(() => {
      const jc = document.querySelector("input[data-key=Jc]");
      return jc && jc.value === "7" && !document.querySelector("input.chg");
    });
    // Перед записью — авто-бэкап; убираем его, чтобы раздел «Бэкапы» начинался с пустого списка
    const dir = `${sandboxRoot}/awg_backup`;
    const auto = fs.existsSync(dir) ? fs.readdirSync(dir).filter((f) => f.startsWith("auto_params_")) : [];
    if (!auto.length) throw new Error("нет авто-бэкапа перед записью параметров");
    auto.forEach((f) => fs.unlinkSync(`${dir}/${f}`));
    if (!fs.readdirSync(dir).length) fs.rmdirSync(dir);
  });
  await step("endpoint", async () => {
    await nav("/server/endpoint", "input");
    await expectAlert("vpn.example.com", async () => { await page.fill("input", "bad"); await page.click("text=Сохранить домен"); });
    await page.fill("input", "vpn.example.com");
    await page.click("text=Переписать в выданных конфигах");
    await shot("22-endpoint");
    await page.click("text=Сохранить домен");
    await toastSeen("vpn.example.com");
    await nav("/server", "text=Endpoint");
    await page.waitForSelector("text=vpn.example.com");
  });
  await step("точки входа (каскад)", async () => {
    await nav("/server/entries", "text=Новая точка входа");
    await page.waitForSelector(".ecard >> text=Напрямую");
    const nameIn = "input[placeholder='Каскад NL']", addrIn = "input[placeholder='203.0.113.5:443']", card = ".ecard[data-name='Каскад NL']";
    await page.fill(nameIn, "Каскад NL");
    await expectAlert("хост:порт", async () => { await page.fill(addrIn, "bad"); await page.click("button:has-text('Добавить')"); });
    await page.fill(addrIn, "203.0.113.5:443");
    await page.click("button:has-text('Добавить')");
    await page.waitForSelector(`${card} >> text=работает`, { timeout: 30000 });
    await shot("22b-entries");
    // Вход клиенту — выбором в его карточке (прежний вид экрана сменяется свежим — ждём кнопку входа)
    await nav("/client/alice", ".rchips button[data-v='Каскад NL']");
    await page.click(".rchips button[data-v='Каскад NL']");
    await toastSeen("Каскад NL", { timeout: 30000 });
    await page.waitForSelector(".rchips button.on[data-v='Каскад NL']", { timeout: T(15000) });
    // Выбранным клиентам — отметкой: «Все», «Выдать», затем конфиги архивом
    await nav("/server/entries/" + encodeURIComponent("Каскад NL") + "/clients", ".bar button:has-text('Все')");
    await page.click(".bar button:has-text('Все')");
    await page.waitForSelector(".ecard.sel");
    await shot("22c-entry-clients");
    await page.click(".bar button:has-text('Выдать')");
    await page.waitForSelector("text=/Вход «Каскад NL»: \\d+/", { timeout: 30000 });
    await page.waitForSelector("button:has-text('архивом')");
    // Новый адрес проверку не проходит — выдача заперта
    await nav("/server/entries/" + encodeURIComponent("Каскад NL"), "input[inputmode=url]");
    await page.fill("input[inputmode=url]", "198.51.100.9:8443");
    await page.click("button:has-text('Сохранить')");
    await page.waitForSelector(".toast", { timeout: 30000 });
    await nav("/server/entries", "text=Новая точка входа");
    await page.waitForSelector(`${card} >> text=пакеты не доходят`, { timeout: T(15000) });
    await page.waitForSelector(`${card} button.locked:has-text('Выбрать')`);
    await expectAlert("не прошёл проверку", async () => { await page.click(`${card} button:has-text('Всех сюда')`); });
    await nav("/client/alice", ".rchips button.on[data-v='Каскад NL']");
    await page.click(".rchips button[data-v='']");
    await toastSeen("напрямую", { timeout: 30000 });
    await page.waitForSelector(".rchips button.locked[data-v='Каскад NL']", { timeout: T(15000) });
    await expectAlert("не прошёл проверку", async () => { await page.click(".rchips button[data-v='Каскад NL']"); });
    await nav("/server/entries", "text=Новая точка входа");
    await page.click(`${card} button:has-text('Удалить')`);
    await page.waitForSelector(card, { state: "detached", timeout: 30000 });
    await nav("/client/alice", ".a-acts");
    await page.waitForSelector(".rchips button[data-v='Каскад NL']", { state: "detached", timeout: T(15000) });
    // IPv6 этого сервера — входом в одно нажатие; после добавления кнопки нет
    await nav("/server/entries", "button:has-text('IPv6 этого сервера')");
    await page.click("button:has-text('IPv6 этого сервера')");
    await page.waitForSelector(".ecard[data-name=IPv6] >> text=работает", { timeout: 30000 });
    await page.waitForSelector(".ecard[data-name=IPv6] >> text=[2a01:4f8:c0c:1234::1]:51820");
    if (await page.locator("button:has-text('IPv6 этого сервера')").count()) throw new Error("кнопка IPv6 осталась после добавления");
    await page.click(".ecard[data-name=IPv6] button:has-text('Удалить')");
    await page.waitForSelector(".ecard[data-name=IPv6]", { state: "detached", timeout: 30000 });
  });
  await step("модуль ядра", async () => {
    await nav("/server/module", "text=Ядро");
    await page.click("summary"); await page.waitForSelector("details[open] pre");
    await shot("23-module");
  });
  await step("страна сервера: окно «О сервере» → выбор вручную, поиск, «Автоматически»", async () => {
    const sent = [];
    const fake = async (r) => {
      const body = r.request().postData() || "";
      if (body.includes('"country"')) { sent.push(body); return r.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, data: {} }) }); }
      return r.continue();
    };
    const st = async (r) => {
      const resp = await r.fetch(), d = await resp.json();
      Object.assign(d, { country: "NL", country_auto: "NL", country_manual: false, country_votes: "NL=4,DE=2" });
      return r.fulfill({ response: resp, body: JSON.stringify(d) });
    };
    await page.route("**/api/call", fake);
    await page.route("**/api/status", st);
    try {
      await nav("/", "h1");
      await page.evaluate(() => refreshStatus());
      await page.evaluate(() => serverInfo(null));
      await page.waitForSelector("[data-name=server-info] [data-name=country]");
      await page.click("[data-name=server-info] [data-name=country]");
      await page.waitForSelector("[data-name=country-pick]");
      const txt = await page.textContent("[data-name=country-pick]");
      if (!txt.includes("По геосервисам: Нидерланды") || !txt.includes("NL × 4")) throw new Error("сводка геосервисов: " + txt.slice(0, 200));
      if (!(await page.locator("[data-name=country-pick] .cpi.on[data-cc=auto]").count())) throw new Error("не отмечено «Автоматически»");
      await page.fill("[data-name=country-pick] input", "авст");
      const vis = await page.locator("[data-name=country-pick] .cpi").evaluateAll((els) => els.map((e) => e.dataset.cc));
      // По русскому названию: Австралия раньше Австрии
      if (vis.join(",") !== "AU,AT") throw new Error("поиск «авст»: " + vis.join(","));
      await page.click("[data-name=country-pick] .cpi[data-cc=AT]");
      // Окно закрывается после ответа awg2 — ждём его, а не фиксированные 300 мс (под нагрузкой не успевает)
      await page.waitForSelector("[data-name=country-pick]", { state: "detached", timeout: T(5000) })
        .catch(() => { throw new Error("окно выбора не закрылось"); });
      if (!sent.some((b) => b.includes('"country","set","AT"'))) throw new Error("выбор не ушёл в awg2: " + sent.join(" | "));
    } finally {
      await page.unroute("**/api/call", fake);
      await page.unroute("**/api/status", st);
    }
  });
  await step("ссылка на конфиг: «Открыть» — ссылка в новой вкладке", async () => {
    const opened = [];
    await page.exposeFunction("__opened", (u) => opened.push(u)).catch(() => {});
    await page.evaluate(() => { window.open = (u) => { window.__opened(u); return null; };
      if (window.Telegram && window.Telegram.WebApp) window.Telegram.WebApp.openLink = (u) => window.__opened(u); });
    const fake = (r) => r.fulfill({ contentType: "application/json",
      body: JSON.stringify({ ok: true, url: "https://198.51.100.7:8443/s/test-token", id: "abc123", exp: Math.round(Date.now() / 1000) + 300 }) });
    await page.route("**/api/client/share", fake);
    try {
      await nav("/client/alice/qr", "text=Ссылка на 5 минут");
      await page.click("button:has-text('Ссылка на 5 минут')");
      await page.waitForSelector("[data-name=share-open]");
      await page.click("[data-name=share-open]");
      await page.waitForTimeout(200);
      if (opened[0] !== "https://198.51.100.7:8443/s/test-token") throw new Error("открыто: " + JSON.stringify(opened));
    } finally {
      await page.unroute("**/api/client/share", fake);
    }
  });
  await step("порт AWG и обфускатора: 443 (QUIC) или 1024-65535", async () => {
    const r = await page.evaluate(() => ["443", "1024", "65535", "80", "1023", "65536", "44x"].map((v) => awgPortOk(v)));
    if (r.join(",") !== "true,true,true,false,false,false,false") throw new Error(r.join(","));
  });
  await step("журнал", async () => { await nav("/log/manager", "pre"); });
  await step("перенос из Amnezia: пункт в «Сервере», предпросмотр клиентов, перенос задачей; перенесённый клиент — перевыпуск", async () => {
    const AMZ = { container: "amnezia-awg2", running: true, migrated: false, proto: "3.1", port: 51888, net: "10.8.1.0/24",
      clients: [{ name: "Petr", orig: "Пётр <b>x</b>", ip: "10.8.1.1" }, { name: "cat", orig: "cat", ip: "10.8.1.2" }],
      errors: [], warnings: ["не переносится: PostUp"], blockers: [] };
    const jobs = [];
    const fake = async (r) => {
      const body = r.request().postData() || "";
      if (body.includes('"amnezia","status"') || body.includes('"amnezia","scan"')) {
        return r.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, data: AMZ }) });
      }
      return r.continue();
    };
    const job = (r) => { jobs.push(r.request().postData() || ""); return r.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: false, error: "тест: без задачи" }) }); };
    const imp = async (r) => {
      const resp = await r.fetch(), d = await resp.json();
      (d.rows || []).forEach((c) => { if (c.name === "alice") c.amnezia = "Алиса"; });
      return r.fulfill({ response: resp, body: JSON.stringify(d) });
    };
    await page.route("**/api/call", fake);
    await page.route("**/api/job", job);
    try {
      await nav("/server", "text=Перенос из Amnezia");
      await nav("/server/amnezia", "text=Перенести");
      const txt = await page.textContent("#app");
      if (!txt.includes("Пётр <b>x</b>") || !txt.includes("AWG 3.1") || !txt.includes("51888/udp") || !txt.includes("не переносится: PostUp"))
        throw new Error("предпросмотр: " + txt.slice(0, 400));
      if (await page.locator("#app b >> text=x").count()) throw new Error("исходное имя выведено как HTML");
      await page.click("#app button:has-text('Перенести')");
      await page.waitForTimeout(300);
      if (!jobs.some((b) => b.includes('"amnezia","migrate"'))) throw new Error("перенос не ушёл задачей: " + jobs.join(" | "));
      AMZ.migrated = true;
      await nav("/server/amnezia", "text=Вернуть Amnezia");
      await page.waitForSelector("text=Удалить контейнер");
      await nav("/server", "text=Перенос из Amnezia");
      if (await page.locator(".item:has-text('Перенос из Amnezia') .ibox").count() !== 1
        || (await page.textContent(".item:has-text('Перенос из Amnezia') .title")).includes("🐳"))
        throw new Error("пункт «Перенос из Amnezia» — без значка, как у соседних");
      await shot("23b-server-amnezia");
    } finally {
      await page.unroute("**/api/call", fake);
      await page.unroute("**/api/job", job);
    }
    await page.route("**/api/clients", imp);
    try {
      await page.evaluate(() => { S.clients = null; });
      await nav("/client/alice", "text=Перевыпустить конфиг");
      if (await page.locator("#app button:has-text('Конфиг и QR')").count()) throw new Error("у перенесённого — «Конфиг и QR»");
      if (await page.locator("#app button:has-text('Мимикрия')").count()) throw new Error("у перенесённого — «Мимикрия»");
      await page.waitForSelector("text=«Алиса» · конфиг есть только у клиента");
      await nav("/client/alice/qr", "text=Перенесён из Amnezia");
      await page.waitForSelector("#app button:has-text('Перевыпустить конфиг')");
    } finally {
      await page.unroute("**/api/clients", imp);
      await page.evaluate(() => { S.clients = null; });
    }
  });
  await step("антисканер: выключен, три списка, исключения, «Включить»", async () => {
    await nav("/server/antiscan", "text=Сети госорганов");
    const n = await page.locator(".card.list .item .check").count();
    if (n !== 3) throw new Error("ждали 3 списка, есть " + n);
    await page.waitForSelector("text=○ выключен");
    await page.waitForSelector("button:has-text('Включить')");
    await page.waitForSelector("input[aria-label='Адрес или подсеть']");
    await shot("23b-antiscan");
  });
  await step("антисканер: включение — с вопросом и предупреждением", async () => {
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      if (b.args && b.args[0] === "antiscan" && b.args[1] === "on")
        return route.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, log: "", error: "", data: null }) });
      return route.continue();
    });
    try {
      await page.click("button:has-text('Включить')");
      await toastSeen("Антисканер включён");
      const asked = (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("confirm:Включить антисканер"));
      if (!asked.length || !/клиенты VPN/.test(asked[0])) throw new Error("включение без подтверждения: " + JSON.stringify(asked));
    } finally { await page.unroute(/\/api\/call$/); }
  });
  await step("антисканер: длинный IPv6 в исключениях виден целиком (перенос, без обрезки)", async () => {
    const six = "2001:db8:1234:5678:9abc:def0:1234:5678/128";
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      if (b.args && b.args[0] === "antiscan" && b.args[1] === "status")
        return route.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, log: "", error: "", data: {
          enabled: true, active: true, v4: 1, v6: 1, dropped: 1, updated: 1790000000, error: "", lists: [], allow: [six], top: [] } }) });
      return route.continue();
    });
    try {
      await nav("/server/antiscan", "text=" + six.slice(0, 12));
      const r = await page.evaluate((six) => {
        const e = [...document.querySelectorAll(".item .title.mono")].find((x) => x.textContent === six);
        return e ? [e.scrollWidth - e.clientWidth, document.documentElement.scrollWidth - document.documentElement.clientWidth] : null;
      }, six);
      if (!r || r[0] > 0 || r[1] > 0) throw new Error("адрес обрезан или страница шире экрана: " + JSON.stringify(r));
    } finally { await page.unroute(/\/api\/call$/); }
  });

  await step("VK и Max мимо VPN: выключено, «Включить» — с вопросом про сервисы VK у клиентов", async () => {
    await nav("/server", "text=VK и Max мимо VPN");
    await page.click("text=VK и Max мимо VPN");
    await page.waitForSelector("[data-name=vkblock-status] >> text=○ выключено");
    if (await page.locator("button:has-text('Обновить список')").count()) throw new Error("«Обновить список» при выключенном");
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      if (b.args && b.args[0] === "vkblock" && b.args[1] === "on")
        return route.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, log: "", error: "", data: null }) });
      if (b.args && b.args[0] === "vkblock" && b.args[1] === "status")
        return route.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, log: "", error: "", data: {
          enabled: true, active: true, v4: 204, v6: 3, dropped: 4321, updated: 1790000000, error: "" } }) });
      return route.continue();
    });
    try {
      await page.click("button:has-text('Включить')");
      await toastSeen("VK и Max мимо VPN включено");
      const asked = (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("confirm:Включить? ВКонтакте"));
      if (!asked.length || !/мимо туннеля/.test(asked[0])) throw new Error("включение без подтверждения: " + JSON.stringify(asked));
      await page.waitForSelector("[data-name=vkblock-status] >> text=● включено");
      await page.waitForSelector("[data-name=vkblock-status] >> text=4 321 пакетов");
      await page.waitForSelector("button:has-text('Обновить список')");
    } finally { await page.unroute(/\/api\/call$/); }
  });

  await step("РФ мимо VPN: выключено, при «РФ напрямую» — подсказка; «Включить» — с вопросом; включено — сети и счётчик", async () => {
    const ST = { enabled: false, active: false, nets: 0, updated: 0, src: "", error: "", blocked: 0, rudirect: true, home: false };
    const ON = { enabled: true, active: true, nets: 8712, updated: 1790000000, src: "ipverse", error: "", blocked: 1234,
      rudirect: false, home: true };
    let st = ST;
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      const ok = (data) => route.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, log: "", error: "", data }) });
      if (b.args && b.args[0] === "rublock" && b.args[1] === "on") { st = ON; return ok(null); }
      if (b.args && b.args[0] === "rublock" && b.args[1] === "status") return ok(st);
      return route.continue();
    });
    try {
      await nav("/server", "text=РФ мимо VPN");
      await page.click("text=РФ мимо VPN");
      await page.waitForSelector("[data-name=rublock-status] >> text=○ выключено");
      await page.waitForSelector("[data-name=rublock-status] >> text=противоположный режим");
      if (await page.locator("button:has-text('Обновить список')").count()) throw new Error("«Обновить список» при выключенном");
      await page.click("button:has-text('Включить')");
      await toastSeen("РФ мимо VPN включено");
      const asked = (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("confirm:Включить? Российские"));
      if (!asked.length || !/мимо туннеля/.test(asked[0])) throw new Error("включение без подтверждения: " + JSON.stringify(asked));
      await page.waitForSelector("[data-name=rublock-status] >> text=● включено");
      await page.waitForSelector("[data-name=rublock-status] >> text=8 712");
      await page.waitForSelector("[data-name=rublock-status] >> text=1 234 пакетов");
      await page.waitForSelector("[data-name=rublock-status] >> text=Сервер в России");
      await page.waitForSelector("button:has-text('Обновить список')");
      await page.waitForSelector("button:has-text('Журнал')");
    } finally { await page.unroute(/\/api\/call$/); }
  });

  await step("Почта: порт 25 — открыт, «Закрыть» сразу; закрыт — счётчик, «Открыть» — с вопросом", async () => {
    let st = { enabled: false, active: false, dropped: 0 };
    const calls = [];
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      const ok = (data) => route.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, log: "", error: "", data }) });
      if (b.args && b.args[0] === "smtpblock") {
        calls.push(b.args.join(" "));
        if (b.args[1] === "on") { st = { enabled: true, active: true, dropped: 56789 }; return ok(null); }
        if (b.args[1] === "off") { st = { enabled: false, active: false, dropped: 0 }; return ok(null); }
        return ok(st);
      }
      return route.continue();
    });
    try {
      await nav("/server", "text=Почта: порт 25");
      await page.click("text=Почта: порт 25");
      await page.waitForSelector("[data-name=smtpblock-status] >> text=○ открыт");
      await page.click("button:has-text('Закрыть порт 25')");
      await toastSeen("Порт 25 закрыт");
      await page.waitForSelector("[data-name=smtpblock-status] >> text=● закрыт для клиентов");
      await page.waitForSelector("[data-name=smtpblock-status] >> text=56 789 попыток");
      const before = (await page.evaluate(() => window.__log)).length;
      await page.click("button:has-text('Открыть порт 25')");
      await toastSeen("Порт 25 открыт");
      const asked = (await page.evaluate(() => window.__log)).slice(before).filter((l) => l.startsWith("confirm:Открыть порт 25?"));
      if (!asked.length) throw new Error("открытие без подтверждения");
      await page.waitForSelector("[data-name=smtpblock-status] >> text=○ открыт");
      if (!calls.includes("smtpblock on") || !calls.includes("smtpblock off")) throw new Error("вызовы: " + JSON.stringify(calls));
    } finally { await page.unroute(/\/api\/call$/); }
  });

  await step("подписка Xray: адрес — задачей через stdin, не аргументом; http — с вопросом; состояние и кнопки", async () => {
    let st = { set: false, site: "", insecure: false, title: "", count: 0, skipped: 0, updated: 0, checked: 0, error: "",
      every: 6, next: 0, up: 0, down: 0, total: 0, expire: 0, app: "auto", got: "", app_label: "Авто", hwid: false, headers: [] };
    const jobsSeen = [], subCalls = [];
    const ok = (data) => ({ contentType: "application/json", body: JSON.stringify({ ok: true, log: "", error: "", data }) });
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      if (b.args && b.args[0] === "xray" && b.args[1] === "sub") { subCalls.push(b.args.join(" ")); return route.fulfill(ok(st)); }
      return route.continue();
    });
    await page.route("**/api/job", (r) => {
      jobsSeen.push(JSON.parse(r.request().postData() || "{}"));
      r.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, data: { id: "fakesub" } }) });
    });
    await page.route("**/api/job/status", (r) => r.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, data:
      { state: "done", log: "√ Подписка: серверов 4\n", offset: 1, ok: true, data: null } }) }));
    try {
      await nav("/tunnels/xray/sub", "[data-name=xray-sub] >> text=не задана");
      const heads = await page.$$eval("#app h2", (a) => a.map((x) => x.textContent));
      if (!(heads.indexOf("Приложение") >= 0 && heads.indexOf("Приложение") < heads.indexOf("Адрес подписки")))
        throw new Error("новая подписка: «Приложение» не над адресом: " + JSON.stringify(heads));
      const inp = "input[aria-label='Адрес подписки']";
      // Новая подписка: приложение запоминается сразу, без задачи — введённый адрес остаётся в поле
      await page.fill(inp, "https://keep.example.org/sub/KEEP");
      await page.click("[data-name=xray-sub-app] .chip >> text=INCY");
      await page.waitForSelector("[data-name=xray-sub-app] .chip.on >> text=INCY");
      await page.waitForSelector("[data-name=xray-sub] >> text=INCY Android");
      if (jobsSeen.length || await page.inputValue(inp) !== "https://keep.example.org/sub/KEEP" || !subCalls.includes("xray sub 1 app incy"))
        throw new Error("новая подписка, приложение: " + JSON.stringify([jobsSeen, subCalls, await page.inputValue(inp)]));
      await page.click("[data-name=xray-sub-app] .chip >> text=Авто");
      await page.waitForSelector("[data-name=xray-sub-app] .chip.on >> text=Авто");
      await page.fill(inp, "не адрес");
      await expectAlert("Нужен адрес подписки", () => page.click("button:has-text('Задать подписку')"));
      if (jobsSeen.length) throw new Error("не адрес — задача всё равно запущена");
      await page.fill(inp, " https://sub.example.org/sub/SECRETTOKEN42 ");
      await page.press(inp, "Enter");
      await page.waitForSelector(".jobhead .pill.ok");
      const j = jobsSeen[0] || {};
      if (JSON.stringify(j.args) !== JSON.stringify(["xray", "sub", "1", "set"]) || j.stdin !== "https://sub.example.org/sub/SECRETTOKEN42\n")
        throw new Error("задача: " + JSON.stringify(j));
      await nav("/tunnels/xray/sub", "[data-name=xray-sub]");
      if (await page.inputValue(inp) !== "") throw new Error("адрес остался в поле");
      await page.fill(inp, "http://plain.example.org/sub/HTTPTOKEN");
      await page.click("button:has-text('Задать подписку')");
      await page.waitForSelector(".jobhead .pill.ok");
      const asked = (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("confirm:Адрес по http"));
      const j2 = jobsSeen[1] || {};
      if (!asked.length || JSON.stringify(j2.args) !== JSON.stringify(["xray", "sub", "1", "set", "insecure"])) throw new Error("http: " + JSON.stringify([asked, j2]));
      st = Object.assign(st, { set: true, site: "sub.example.org", title: "Мой VPN", name: "Мой VPN", count: 4, skipped: 1, updated: 1790000000,
        every: 12, up: 5 * 2 ** 30, down: 5 * 2 ** 30, total: 10 * 2 ** 30, expire: Math.floor(Date.now() / 1000) + 86400,
        error: "Подписка не скачалась: сервер ответил ошибкой 404" });
      await nav("/tunnels/xray/sub", "[data-name=xray-sub] >> text=Мой VPN · sub.example.org");
      const heads2 = await page.$$eval("#app h2", (a) => a.map((x) => x.textContent));
      if (!(heads2.indexOf("Сменить адрес") >= 0 && heads2.indexOf("Сменить адрес") < heads2.indexOf("Приложение")))
        throw new Error("заданная подписка: адрес над приложением: " + JSON.stringify(heads2));
      await page.waitForSelector("[data-name=xray-sub] >> text=4 (пропущено 1)");
      await page.waitForSelector("[data-name=xray-sub] >> text=раз в 12 ч");
      await page.waitForSelector("[data-name=xray-sub] .warn >> text=ошибкой 404");
      await page.waitForSelector("[data-name=xray-sub] span.warn >> text=/ГБ из/");
      if ((await page.textContent("#app")).includes("SECRETTOKEN42")) throw new Error("адрес подписки на экране");
      await page.click("button:has-text('Обновить сейчас')");
      await page.waitForSelector(".jobhead .pill.ok");
      await nav("/tunnels/xray/sub", "[data-name=xray-sub]");
      await page.click("button:has-text('Убрать')");
      await page.waitForSelector(".jobhead .pill.ok");
      const asked2 = (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("confirm:Убрать подписку?"));
      const seq = jobsSeen.map((x) => (x.args || []).join(" "));
      if (!asked2.length || seq[2] !== "xray sub 1 update" || seq[3] !== "xray sub 1 off") throw new Error("задачи: " + JSON.stringify(seq));
      // Приложение: что подобрано, заголовки, выбор — задачей; свои заголовки — через stdin
      st = Object.assign(st, { app: "auto", got: "happ-hwid", app_label: "Авто → Happ iOS + HWID", hwid: true,
        headers: ["User-Agent: Happ/5.5.0/ios/1797000000", "X-HWID: 1a2b…"] });
      await nav("/tunnels/xray/sub", "[data-name=xray-sub] >> text=Авто → Happ iOS + HWID");
      await page.waitForSelector("[data-name=xray-sub-headers] >> text=/X-HWID: 1a2b…/");
      await page.waitForSelector("[data-name=xray-sub-app] .chip.on >> text=Авто");
      await page.click("[data-name=xray-sub-app] .chip >> text=Happ");
      await page.waitForSelector(".jobhead .pill.ok");
      // «Назад» из задачи — снова экран подписки (раньше вёл на тот же адрес и не перерисовывал)
      await page.click("button:has-text('Назад')");
      await page.waitForSelector("[data-name=xray-sub-app]", { timeout: T(5000) });
      if (await page.$(".jobhead")) throw new Error("«Назад» из задачи подписки не вернул на экран");
      if (await page.$("textarea[aria-label='Свои заголовки']")) throw new Error("поле заголовков открыто без нажатия");
      await page.click("[data-name=xray-sub-app] .chip >> text=Свои заголовки");
      await page.fill("textarea[aria-label='Свои заголовки']", "User-Agent: MyApp/1.0\nX-Token: abc");
      await page.click("button:has-text('Применить заголовки')");
      await page.waitForSelector(".jobhead .pill.ok");
      const ja = jobsSeen[4] || {}, jc = jobsSeen[5] || {};
      if (JSON.stringify(ja.args) !== JSON.stringify(["xray", "sub", "1", "app", "happ"]) || ja.stdin
        || JSON.stringify(jc.args) !== JSON.stringify(["xray", "sub", "1", "app", "custom"]) || jc.stdin !== "User-Agent: MyApp/1.0\nX-Token: abc\n")
        throw new Error("приложение: " + JSON.stringify([ja, jc]));
    } finally {
      await page.unroute(/\/api\/call$/); await page.unroute("**/api/job"); await page.unroute("**/api/job/status");
    }
  });

  await step("выходы Xray: много — первые 5 (по умолчанию, свои, потом подписка), «Показать все» раскрывает", async () => {
    const tags = ["sub_a_443", "sub_b_443", "mine", "sub_c_443", "sub_d_443", "sub_e_443", "sub_f_443", "sub_g_443"];
    const st = { installed: true, up: true, tags, main: "sub_c_443", balancer: "off", per_client: true, clients: [],
      outs: tags.map((t) => ({ tag: t, name: t.startsWith("sub_") ? "Сервер " + t[4] : "мой выход" })), sub: true, obs: {} };
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      if (b.args && b.args[0] === "xray" && b.args[1] === "status")
        return route.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, log: "", error: "", data: st }) });
      return route.continue();
    });
    try {
      await nav("/tunnels/xray", "[data-name=xray-outs]");
      const first = await page.$$eval("[data-name=xray-outs] .item[data-name^=xo-]", (els) => els.map((e) => e.dataset.name));
      if (JSON.stringify(first.slice(0, 2)) !== JSON.stringify(["xo-sub_c_443", "xo-mine"]) || first.length !== 6 || first[5] !== "xo-more")
        throw new Error("первые 5: " + JSON.stringify(first));
      await page.waitForSelector("[data-name=xo-more] >> text=Показать все (8)");
      await page.click("[data-name=xo-more]");
      await page.waitForSelector("[data-name=xo-sub_g_443]");
      await page.waitForSelector("[data-name=xo-more] >> text=Свернуть");
    } finally { await page.unroute(/\/api\/call$/); }
  });

  // ── РФ напрямую, если туннель упал, куда идёт адрес ──
  section("ru");
  const fake = (data) => ({ contentType: "application/json", body: JSON.stringify({ ok: true, log: "", error: "", data }) });
  await step("РФ напрямую: карточка в «Туннелях», выключено, свои списки, «Включить» — с вопросом; включено — счётчик и действия", async () => {
    await nav("/tunnels", ".kcard");
    await page.click(".ktabs button[data-tab=tun]");
    await page.click("[data-name='РФ напрямую'] .kc-n");
    await page.waitForSelector("[data-name=rudirect-status] >> text=○ выключено");
    if (await page.locator("button:has-text('Обновить список')").count()) throw new Error("«Обновить список» при выключенном");
    await page.waitForSelector("input[aria-label='Всегда напрямую']");
    await page.waitForSelector("input[aria-label='Всегда через туннель']");
    const ST = { enabled: true, active: true, ru: 8673, mine: 1, excl: 0, updated: 1790000000, src: "ipverse", error: "",
      packets: 12345, bytes: 2048, direct: ["bank.example"], tunnel: [], xray_ru: true };
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      if (b.args && b.args[0] === "rudirect" && b.args[1] === "on") return route.fulfill(fake(null));
      if (b.args && b.args[0] === "rudirect" && b.args[1] === "status") return route.fulfill(fake(ST));
      return route.continue();
    });
    try {
      await page.click("button:has-text('Включить')");
      await toastSeen("РФ напрямую включено");
      const asked = (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("confirm:") && l.includes("Включить? Клиенты в туннеле"));
      if (!asked.length || !/адреса сервера/.test(asked[0])) throw new Error("включение без подтверждения: " + JSON.stringify(asked));
      await page.waitForSelector("[data-name=rudirect-status] >> text=● включено");
      await page.waitForSelector("[data-name=rudirect-status] >> text=8 673");
      await page.waitForSelector("[data-name=rudirect-status] >> text=12 345 пакетов");
      await page.waitForSelector("[data-name=rudirect-status] >> text=своё «РФ напрямую»");
      await page.waitForSelector("button:has-text('Обновить список')");
      await page.waitForSelector("button:has-text('Починить')");
      await page.waitForSelector("[data-name=rud-direct] >> text=bank.example");
      await shot("23c-rudirect");
    } finally { await page.unroute(/\/api\/call$/); }
  });
  await step("РФ напрямую: свой адрес уходит в awg2, пробел — отказ; запись убирается с вопросом", async () => {
    const seen = [];
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      if (b.args && b.args[0] === "rudirect" && b.args[1] === "status") return route.fulfill(fake({ enabled: true, active: true, ru: 8673,
        direct: ["bank.example"], tunnel: [] }));
      if (b.args && b.args[0] === "rudirect") { seen.push(b.args.join(" ")); return route.fulfill(fake(null)); }
      return route.continue();
    });
    try {
      await nav("/tunnels/rudirect", "[data-name=rud-direct]");
      await expectAlert("Нужен один адрес", async () => {
        await page.fill("input[aria-label='Всегда через туннель']", "77.88.8.0 /24");
        await page.press("input[aria-label='Всегда через туннель']", "Enter");
      });
      await page.fill("input[aria-label='Всегда через туннель']", "77.88.8.0/24");
      await page.press("input[aria-label='Всегда через туннель']", "Enter");
      await toastSeen("Добавлено");
      await page.click("[data-name=rud-direct] .item:has-text('bank.example')");
      await toastSeen("Убрано");
      const asked = (await page.evaluate(() => window.__log)).some((l) => l.startsWith("confirm:Убрать bank.example"));
      if (!asked) throw new Error("убрал без вопроса");
      if (seen.join("|") !== "rudirect add tunnel 77.88.8.0/24|rudirect del direct bank.example") throw new Error("вызовы: " + JSON.stringify(seen));
    } finally { await page.unroute(/\/api\/call$/); }
  });
  await step("РФ напрямую на сервере не в России: предупреждение в вопросе при включении и в статусе", async () => {
    const st = { enabled: false, active: false, ru: 0, direct: [], tunnel: [], abroad: "NL" };
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      if (b.args && b.args[0] === "rudirect" && b.args[1] === "status") return route.fulfill(fake(st));
      if (b.args && b.args[0] === "rudirect" && b.args[1] === "on") { Object.assign(st, { enabled: true, active: true, ru: 8673 }); return route.fulfill(fake(null)); }
      return route.continue();
    });
    try {
      await nav("/tunnels/rudirect", "[data-name=rudirect-status]");
      if (await page.locator("[data-name=rud-abroad]").count()) throw new Error("предупреждение у выключенного");
      await page.click(".actions button:has-text('Включить')");
      await page.waitForSelector("[data-name=rud-abroad] >> text=флагом в шапке");
      const asked = (await page.evaluate(() => window.__log)).some((l) => l.startsWith("confirm:⚠️ Сервер не в России (NL)"));
      if (!asked) throw new Error("в вопросе нет предупреждения");
    } finally { await page.unroute(/\/api\/call$/); }
  });
  await step("РФ напрямую: Telegram — через туннель или напрямую, переключение уходит в awg2", async () => {
    const seen = [], st = { enabled: true, active: true, ru: 8673, direct: [], tunnel: [], tg: false };
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      if (b.args && b.args[0] === "rudirect" && b.args[1] === "status") return route.fulfill(fake(st));
      if (b.args && b.args[0] === "rudirect" && b.args[1] === "tg") { seen.push(b.args.join(" ")); st.tg = b.args[2] === "on"; return route.fulfill(fake(null)); }
      return route.continue();
    });
    try {
      await nav("/tunnels/rudirect", "[data-name=rud-tg]");
      await page.waitForSelector("text=висит на «Соединение…»");
      await page.waitForSelector("[data-name=rud-tg] button.on[data-v=off]");
      await page.click("[data-name=rud-tg] button[data-v=on]");
      await toastSeen("Telegram напрямую");
      await page.waitForSelector("[data-name=rud-tg] button.on[data-v=on]");
      await page.click("[data-name=rud-tg] button[data-v=off]");
      await page.waitForSelector("[data-name=rud-tg] button.on[data-v=off]");
      if (seen.join("|") !== "rudirect tg on|rudirect tg off") throw new Error("вызовы: " + JSON.stringify(seen));
    } finally { await page.unroute(/\/api\/call$/); }
  });
  await step("если туннель упал: карточка, четыре туннеля с режимами, работающему — сразу, лежащему — с вопросом", async () => {
    const seen = [];
    const rows = [{ name: "warp", label: "WARP", mode: "direct", enabled: true, up: true, held: false },
      { name: "xray", label: "Xray", mode: "block", enabled: true, up: false, held: true },
      { name: "t2s", label: "tun2socks", mode: "direct", enabled: true, up: false, held: false },
      { name: "exits", label: "Exit-ноды WG", mode: "direct", enabled: false, up: false, held: false }];
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      if (b.args && b.args[0] === "tunnels" && b.args[1] === "fail" && b.args[2] === "list") return route.fulfill(fake(rows));
      if (b.args && b.args[0] === "tunnels" && b.args[1] === "fail") { seen.push(b.args.slice(2).join(" ")); return route.fulfill(fake(null)); }
      return route.continue();
    });
    try {
      await nav("/tunnels", ".kcard");
      await page.click(".ktabs button[data-tab=tun]");
      await page.click("[data-name='Если туннель упал'] .kc-n");
      await page.waitForSelector("[data-name=fail-xray] >> text=упал — клиенты ждут его без интернета");
      await page.waitForSelector("[data-name=fail-warp] >> text=● работает");
      await page.waitForSelector("[data-name=fail-exits] >> text=○ выключен");
      await page.waitForSelector("[data-name=fail-xray] button.on[data-v=block]");
      await shot("33b-tunfail");
      await page.click("[data-name=fail-warp] button[data-v=block]");
      await toastSeen("WARP: блокировать");
      let asked = (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("confirm:") && l.includes("сразу останутся"));
      if (asked.length) throw new Error("работающему — с вопросом");
      await page.click("[data-name=fail-t2s] button[data-v=block]");
      await toastSeen("tun2socks: блокировать");
      asked = (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("confirm:tun2socks сейчас не работает"));
      if (!asked.length) throw new Error("лежащему — без вопроса");
      await page.click("button:has-text('Всем напрямую')");
      await toastSeen("Все туннели: напрямую");
      if (seen.join("|") !== "set warp block|set t2s block|set all direct") throw new Error("вызовы: " + JSON.stringify(seen));
    } finally { await page.unroute(/\/api\/call$/); }
  });
  await step("куда идёт адрес: из карточки клиента, адрес — итог с видом каждого IP и подсказкой", async () => {
    await page.evaluate(() => { S.clients = null; });
    await nav("/client/alice", "text=Куда идёт адрес");
    await page.click("text=🧭 Куда идёт адрес →");
    await page.waitForSelector("select[aria-label='Клиент']");
    if (await page.inputValue("select[aria-label='Клиент']") !== "alice") throw new Error("клиент не выбран");
    let asked = null;
    await page.route(/\/api\/call$/, (route) => {
      const b = JSON.parse(route.request().postData() || "{}");
      if (b.args && b.args[0] === "diag" && b.args[1] === "route") {
        asked = b.args.join(" ");
        return route.fulfill(fake({ client: "alice", input: b.args[3], ip: "10.8.1.2", rows: [
          { ip: "1.1.1.1", kind: "held", dev: "", note: "туннель лежит, режим «блокировать»" },
          { ip: "77.88.8.8", kind: "rudirect", dev: "eth0", note: "напрямую с сервера — сеть России («РФ напрямую»)" }] }));
      }
      return route.continue();
    });
    try {
      await page.fill("input[aria-label='Адрес']", "https://ya.ru/x");
      await page.press("input[aria-label='Адрес']", "Enter");
      await page.waitForSelector("[data-name=route-result] [data-kind=held] >> text=1.1.1.1");
      await page.waitForSelector("[data-name=route-result] [data-kind=rudirect] >> text=сеть России");
      await page.waitForSelector("[data-name=route-result] button:has-text('Если туннель упал')");
      if (asked !== "diag route alice https://ya.ru/x") throw new Error("вызов: " + asked);
      await shot("44b-diag-route");
    } finally { await page.unroute(/\/api\/call$/); }
  });

  // ── Туннели и DNS ──
  section("tunnels");
  await step("туннели", async () => {
    // Экран туннелей — карточками и в «Классике»
    await nav("/tunnels", ".kcard");
    await page.click(".ktabs button[data-tab=tun]");
    const n = await page.locator(".kcard").count();
    if (n !== 8) throw new Error("ждали 8 карточек (4 туннеля, каскад, DNS, РФ напрямую, если упал), есть " + n);
    await page.waitForSelector(".kstats >> text=Exit-ноды");
    if (await page.evaluate(() => document.documentElement.dataset.skin) !== "toolza") throw new Error("по умолчанию не «Классика»");
    await shot("30-tunnels");
  });
  await step("WARP", async () => { await page.click("[data-name=WARP] .kc-n"); await page.waitForSelector("text=Бэкенд"); await shot("31-warp"); });
  await step("клиенты в WARP", async () => {
    await nav("/tunnels/warp/clients", ".item");
    await page.click(".item >> text=alice");
    await page.waitForSelector(".item:has-text('alice') >> text=напрямую");
    await shot("32-warp-clients");
  });
  await step("клиенты в WARP: двойной тап — один запрос, на экране — отправленное", async () => {
    await nav("/tunnels/warp/clients", ".item");
    const sel = ".item:has-text('alice')", was = await page.textContent(sel + " .sub");
    let n = 0;
    const count = (r) => { if (/"tunnels","client"/.test(r.postData() || "")) n++; };
    page.on("request", count);
    await page.evaluate(() => { const it = [...document.querySelectorAll(".item")].find((x) => /alice/.test(x.textContent)); it.click(); it.click(); });
    await page.waitForTimeout(400);
    await page.waitForFunction(() => !document.querySelector(".item.reloading"));
    page.off("request", count);
    const now = await page.textContent(sel + " .sub");
    if (n !== 1 || /напрямую/.test(was) === /напрямую/.test(now)) throw new Error(`запросов ${n}: «${was}» → «${now}»`);
    await nav("/tunnels/warp/clients", ".item");
    if (await page.textContent(sel + " .sub") !== now) throw new Error("на сервере другое: " + await page.textContent(sel + " .sub"));
  });
  await step("Xray", async () => { await nav("/tunnels/xray", "text=Установить"); await shot("33-xray"); });
  await step("WARP: «Обновить скаут» — справа от «Удалить», запускает обновление warpscout", async () => {
    const R = "#app:not(.reloading) ", sent = [];
    const fake = async (r) => {
      const body = r.request().postData() || "";
      if (body.includes('["warp","status"]')) return r.fulfill({ contentType: "application/json", body: JSON.stringify({
        ok: true, rc: 0, data: { backend: "wg", configured: true, up: true, scout: "0.13.2", health: true, autopilot: false,
          country: "DE", obfs: "Jc 6 · Jmin 10 · Jmax 50 · I1" }, log: "  Туннель : ● WARP FRA\n" }) });
      if (body.includes('"scout-update"') || body.includes('"autopilot"') || body.includes('"obfs"') || body.includes('"endpoint"')) {
        sent.push(body);
        if (body.includes('"autopilot"')) return r.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, rc: 0, data: null, log: "" }) });
      }
      return r.continue();
    };
    await page.route("**/api/**", fake);
    try {
      await nav("/tunnels/warp", R + "button:has-text('Обновить скаут')");
      // Порядок кнопок: «Обновить скаут» — сразу за «Удалить» (в сетке — справа от неё)
      const order = await page.$$eval(".actions button", (bs) => bs.map((b) => b.textContent.trim()));
      const del = order.findIndex((t) => /Удалить/.test(t));
      if (del < 0 || !/Обновить скаут/.test(order[del + 1] || "")) throw new Error("кнопки: " + order.join(" | "));
      await page.waitForSelector("text=сейчас 0.13.2");
      await shot("31b-warp-scout");
      // Автопилот: переключатель с страной поиска в подписи → «warp autopilot on»
      await page.waitForSelector("[data-name=warp-autopilot] >> text=в стране Германия");
      await page.click("[data-name=warp-autopilot] .item");
      await page.waitForFunction(() => document.querySelector("[data-name=warp-autopilot] .switch.on"));
      if (!sent.some((b) => b.includes('["warp","autopilot","on"]'))) throw new Error("автопилот не ушёл в awg2: " + sent.join(" "));
      // Экран endpoint: текущая обфускация; страна — прошлая (DE), «Подобрать обфускацию» — в ней
      await nav("/tunnels/warp/endpoint", R + "[data-name=warp-obfs] >> text=Jc 6 · Jmin 10 · Jmax 50");
      await page.waitForSelector("[data-name=warp-country] >> text=Германия");
      if (!await page.$("[data-name=warp-country] svg.flag")) throw new Error("у страны нет флага");
      await page.click("button:has-text('Подобрать обфускацию')");
      await page.waitForFunction(() => /Подбор обфускации WARP/.test(document.body.textContent));
      if (!sent.some((b) => b.includes('["warp","obfs","DE"]'))) throw new Error("подбор не ушёл в awg2: " + sent.join(" "));
      // Выбор страны: лист с поиском по названию, городу (кириллица — транслитом) и коду
      await nav("/tunnels/warp/endpoint", R + "[data-name=warp-country] >> text=Германия");
      await page.click("[data-name=warp-country]");
      const pk = "[data-name=cf-country-pick]";
      await page.waitForSelector(pk + " .cpi[data-cc=DE].on");
      const cpis = () => page.$$eval(pk + " .cpi", (b) => b.map((x) => x.dataset.cc).join(","));
      if ((await page.$$(pk + " .cpi")).length < 100) throw new Error("стран в списке: " + (await cpis()));
      await page.fill(pk + " input[type=search]", "франкф");
      await page.waitForFunction((sel) => document.querySelectorAll(sel).length === 1, pk + " .cpi");
      if (await cpis() !== "DE") throw new Error("франкф: " + await cpis());
      await page.fill(pk + " input[type=search]", "ам");
      await page.waitForFunction((sel) => document.querySelectorAll(sel).length === 3, pk + " .cpi");
      if (await cpis() !== "BR,JO,NL") throw new Error("ам: " + await cpis());
      await page.fill(pk + " input[type=search]", "zz");
      await page.waitForSelector(pk + " >> text=Ничего не нашлось");
      await page.fill(pk + " input[type=search]", "nl");
      await page.click(pk + " .cpi[data-cc=NL]");
      await page.waitForSelector(pk, { state: "hidden" });
      await page.waitForSelector("[data-name=warp-country] >> text=Нидерланды");
      await shot("31c-warp-country");
      await page.click("button:has-text('Искать в этой стране')");
      await page.waitForFunction(() => /Поиск endpoint WARP \(Нидерланды\)/.test(document.body.textContent));
      if (!sent.some((b) => b.includes('["warp","endpoint","NL"]'))) throw new Error("поиск не ушёл в awg2: " + sent.join(" "));
      await nav("/tunnels/warp", R + "button:has-text('Обновить скаут')");
      await page.click("button:has-text('Обновить скаут')");
      await page.waitForFunction(() => /Обновление warpscout/.test(document.body.textContent));
      if (!sent.some((b) => b.includes("scout-update"))) throw new Error("обновление не ушло в awg2");
    } finally {
      await page.unroute("**/api/**", fake);
    }
  });
  await step("Xray: через выход трафик не идёт — что делать, на экране Xray и на главной", async () => {
    const R = "#app:not(.reloading) ";
    const fake = async (r) => {
      if ((r.request().postData() || "").includes('["xray","status"]')) return r.fulfill({ contentType: "application/json", body: JSON.stringify({
        ok: true, rc: 0, data: { installed: true, up: true, tags: ["vl1"], main: "vl1", fail: "notraffic" },
        log: "  Туннель   : ▲ включён, но через выход трафик не идёт — клиенты Xray не в туннеле\n" }) });
      return r.continue();
    };
    const st = async (r) => {
      const resp = await r.fetch(), d = await resp.json();
      d.tunnels = Object.assign(d.tunnels || {}, { xray_fail: "notraffic" });
      return r.fulfill({ response: resp, body: JSON.stringify(d) });
    };
    await page.route("**/api/call", fake);
    await page.route("**/api/status", st);
    try {
      await nav("/tunnels/xray", R + "[data-name=xray-fail]");
      const t = await page.textContent("[data-name=xray-fail]");
      if (!/Через выход трафик не идёт/.test(t) || !/устареть/.test(t) || !/Диагностика/.test(t) || !/Журнал/.test(t))
        throw new Error("предупреждение: " + t);
      await shot("33b-xray-fail");
      await nav("/", "h1");
      await page.evaluate(() => refreshStatus());
      await page.waitForSelector(R + "[data-name=alerts] >> text=Xray: через выход трафик не идёт");
    } finally {
      await page.unroute("**/api/call", fake);
      await page.unroute("**/api/status", st);
    }
  });
  await step("tun2socks", async () => {
    await nav("/tunnels/tun2socks", "input");
    await expectAlert("IP:ПОРТ", async () => { await page.fill("input", "нет"); await page.click("text=Включить"); });
    await shot("34-t2s");
  });
  await step("exit-ноды: тумблер туннеля, все / выбранные", async () => {
    await nav("/tunnels/exits", "text=Кого вести через ноды");
    await page.waitForSelector(".item >> text=n1");
    await page.waitForSelector("[data-tunnel=on] .switch.on");
    await page.waitForSelector("[data-tunnel=on] >> text=включён · все клиенты");
    // Проверка выхода в интернет через ноду — следом, в журнал на том же экране
    await page.waitForSelector(".card >> text=выхода в интернет нет");
    await shot("35-exits");
    await page.click(".exmode button:has-text('Выбранные')");
    await page.waitForSelector(".exl .item[data-name=alice]");
  });
  await step("exit-ноды: никого / клиент по одному / поиск / все", async () => {
    const n = await page.locator(".exl .item").count();
    await page.click(".ctools button:has-text('Никого')");
    await page.waitForFunction(() => !document.querySelector(".exl .switch.on"));
    await page.waitForSelector(`text=через ноды: 0 из ${n}`);
    await page.click(".exl .item[data-name=alice] .switch");
    await page.waitForSelector(".exl .item[data-name=alice] .switch.on");
    await page.waitForSelector(".exl .item[data-name=alice] >> text=общий выход");
    await page.waitForSelector(`text=через ноды: 1 из ${n}`);
    await page.fill(".ctools input[type=search]", "ali");
    await page.waitForFunction(() => document.querySelectorAll(".exl .item").length === 1);
    await page.fill(".ctools input[type=search]", "");
    await page.click(".ctools button:has-text('Все')");
    await page.waitForSelector(`text=через ноды: ${n} из ${n}`);
    await shot("36-exit-pick");
  });
  await step("exit-ноды: тумблер туннеля выключает их, старый адрес ведёт сюда же", async () => {
    // В песочнице systemctl — заглушка: служба «работает» и после остановки,
    // поэтому проверяем ответ awg2 на exits down, а не состояние после
    await page.click("[data-tunnel=on]");
    await toastSeen("Exit-ноды выключены");
    await nav("/tunnels/exits/clients", "text=Кого вести через ноды");
    await page.waitForURL(/#\/tunnels\/exits$/);
  });
  await step("карточка клиента: маршрут выбирается на месте", async () => {
    await nav("/client/alice", ".rcard .rchips button[data-v=shared].on");
    await page.click(".rcard .rchips button[data-v=n1]");
    await page.waitForSelector(".rcard .rchips button[data-v=n1].on");
    // Теперь «выбранные»: новый клиент идёт напрямую — выход выбирается сразу под QR,
    // без поиска в списке, и со страницы конфига не уводит
    // Форма уже открывалась: сначала её снимок («reloading»), потом свежая — пишем в свежую
    await nav("/add", "#app:not(.reloading) input[placeholder=anna_phone]");
    await page.fill("#app:not(.reloading) input[placeholder=anna_phone]", "erin");
    await page.click("text=Создать");
    await page.waitForURL(/#\/client\/erin\/qr/);
    await page.waitForSelector("[data-name=route] .rchips button[data-v=off].on");
    for (const v of ["shared", "n1"]) {
      if (!await page.$(`[data-name=route] .rchips button[data-v=${v}]`)) throw new Error("под QR нет выхода " + v);
    }
    await page.click("[data-name=route] .rchips button[data-v=shared]");
    await page.waitForSelector("[data-name=route] .rchips button[data-v=shared].on");
    await toastSeen("Маршрут erin: Общий выход");
    if (!/#\/client\/erin\/qr$/.test(page.url()) || !await page.$("img.qr, .card.muted")) throw new Error("выбор маршрута увёл со страницы QR");
    await shot("36c-qr-route");
    await nav("/client/erin", ".rcard .rchips button[data-v=shared].on");
    await nav("/clients", "[data-name=erin]");
    await page.click(".ctools button:has-text('Выбрать')");
    await page.click("[data-name=erin] .name");
    await page.click(".bar >> text=Удалить");
    await toastSeen("Удалён: erin");
    // Выход новых — «сразу на общий выход»: следующий новый клиент уже на нём, без выбора
    await nav("/tunnels/exits", "[data-name=ex-new]");
    if (await page.$("[data-name=ex-new] .switch.on")) throw new Error("выход новых по умолчанию не «напрямую»");
    await page.click("[data-name=ex-new]");
    await toastSeen("Новые клиенты — через общий выход");
    await page.waitForSelector("[data-name=ex-new] .switch.on");
    // Форма уже открывалась: сначала её снимок («reloading»), потом свежая — пишем в свежую
    await nav("/add", "#app:not(.reloading) input[placeholder=anna_phone]");
    await page.fill("#app:not(.reloading) input[placeholder=anna_phone]", "fred");
    await page.click("text=Создать");
    await page.waitForURL(/#\/client\/fred\/qr/);
    await page.waitForSelector("[data-name=route] .rchips button[data-v=shared].on");
    await nav("/tunnels/exits", "[data-name=ex-new] .switch.on");
    await page.waitForSelector(".exl .item[data-name=fred] >> text=общий выход");
    await page.click("[data-name=ex-new]");
    await toastSeen("Новые клиенты — напрямую");
    await nav("/clients", "[data-name=fred]");
    await page.click(".ctools button:has-text('Выбрать')");
    await page.click("[data-name=fred] .name");
    await page.click(".bar >> text=Удалить");
    await toastSeen("Удалён: fred");
    await nav("/client/alice", ".rcard .rchips button[data-v=n1].on");
    await page.click(".rcard .rchips button[data-v=off]");
    await page.waitForSelector(".rcard .rchips button[data-v=off].on");
    await page.click(".rcard .rchips button[data-v=shared]");
    await page.waitForSelector(".rcard .rchips button[data-v=shared].on");
    await nav("/tunnels/exits", ".exmode");
    await page.click(".exmode button:has-text('Все клиенты')");
    await page.waitForSelector("[data-tunnel=on] >> text=включён · все клиенты");
  });
  await step("exit-ноды: порядок нод и упавшая нода", async () => {
    const fs = require("fs"), R = "#app:not(.reloading) ", awg = `${sandboxRoot}/etc/amnezia/amneziawg`,
      hdir = `${sandboxRoot}/run/exits-health`;
    fs.writeFileSync(`${awg}/awg-exit-n2.conf`, "[Interface]\nPrivateKey = X\nTable = off\n\n[Peer]\nEndpoint = 1.2.3.5:51820\n");
    fs.mkdirSync(hdir, { recursive: true });
    fs.writeFileSync(`${hdir}/n1`, `down 3 0 ${Math.floor(Date.now() / 1000)} nonet\n`);
    try {
      // Сводку бот держит в кэше — нода и её здоровье появились мимо awg2
      await page.waitForTimeout(CACHE_WAIT);
      await nav("/tunnels/exits", R + "[data-name=ex-nodes] [data-node=n2]");
      await page.waitForSelector("[data-node=n1] >> text=основная");
      await page.waitForSelector("[data-node=n1] >> text=на связи, но выхода в интернет нет");
      await page.waitForSelector("[data-node=n1] >> text=выпала из общего выхода");
      await page.waitForSelector("[data-node=n2] >> text=запасная 1");
      if (await page.$("[data-node=n1] button[aria-label^='Выше']")) throw new Error("у основной ноды есть ⬆");
      await shot("36b-exit-order");
      await page.click("[data-node=n2] button[aria-label='Выше: n2']");
      await toastSeen("Порядок общего выхода: n2 → n1");
      await page.waitForSelector(R + "[data-node=n2] >> text=основная");
      const first = await page.$eval("[data-name=ex-nodes] .item", (e) => e.dataset.node);
      if (first !== "n2") throw new Error("после ⬆ первой должна быть n2, а не " + first);
      await page.click("[data-node=n1] button[aria-label='Выше: n1']");
      await toastSeen("Порядок общего выхода: n1 → n2");
    } finally {
      fs.unlinkSync(`${awg}/awg-exit-n2.conf`);
      fs.rmSync(`${hdir}/n1`, { force: true });
    }
  });
  await step("каскад: добавить", async () => {
    await nav("/tunnels/cascade/add", "input");
    await page.fill("input[placeholder='51820']", "5555");
    await page.fill("input[placeholder='5.6.7.8']", "5.6.7.8");
    await page.fill("input[placeholder^='например']", "de-server");
    await shot("37-cascade-add");
    await page.click("button:has-text('Добавить')");
    await toastSeen("UDP 5555 → 5.6.7.8:5555");
    await nav("/tunnels/cascade", ".item");
    await page.waitForSelector("text=UDP 5555 → 5.6.7.8:5555");
    await shot("38-cascade");
  });
  await step("каскад: удалить", async () => {
    await page.click(".item >> text=UDP 5555");
    await page.waitForSelector("text=Правил нет");
  });
  await step("DNS", async () => { await nav("/tunnels/dns", "text=Включить"); await shot("39-dns"); });
  await step("DNS: свои резолверы — отмечено «Вручную», подсказка популярных добавляет и убирает имя", async () => {
    const D = { installed: true, running: true, intercept: true, upstream: "adguard-dns-doh dns.sb",
      presets: [{ names: "cloudflare google cisco-doh", label: "Cloudflare + Google + Cisco" }, { names: "cloudflare", label: "Только Cloudflare" }],
      popular: [{ name: "cloudflare", label: "Cloudflare 1.1.1.1" }, { name: "quad9-doh-ip4-port443-nofilter-pri", label: "Quad9 без фильтра" },
        { name: "dns.sb", label: "DNS.SB" }] };
    const fake = (r) => ((r.request().postData() || "").includes('"dns","status"')
      ? r.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, data: D }) }) : r.continue());
    await page.route("**/api/call", fake);
    try {
      await nav("/tunnels/dns", "text=Вручную");
      const manual = page.locator(".item:has-text('Вручную')");
      if (!(await manual.locator(".radio.on").count()) || !(await manual.textContent()).includes("adguard-dns-doh dns.sb"))
        throw new Error("свои резолверы — без отметки «Вручную»: " + (await manual.textContent()));
      if (await page.locator(".item:not(:has-text('Вручную')) .radio.on").count()) throw new Error("отмечен и пресет");
      await nav("/tunnels/dns/manual", "text=Популярные резолверы");
      const input = page.locator("#app input");
      if ((await input.inputValue()) !== "adguard-dns-doh, dns.sb") throw new Error("поле: " + (await input.inputValue()));
      await page.click("summary:has-text('Популярные')");
      if (!(await page.locator(".item:has-text('dns.sb') .check.on").count())) throw new Error("dns.sb из поля — без отметки");
      await page.click(".item:has-text('quad9-doh-ip4-port443-nofilter-pri')");
      await page.click(".item:has-text('dns.sb')");
      if ((await input.inputValue()) !== "adguard-dns-doh, quad9-doh-ip4-port443-nofilter-pri")
        throw new Error("после нажатий: " + (await input.inputValue()));
      await shot("39b-dns-manual");
    } finally {
      await page.unroute("**/api/call", fake);
    }
  });
  await step("всё напрямую", async () => {
    await nav("/tunnels", ".kcard");
    await page.click("text=Всё напрямую");
    await toastSeen("клиенты идут напрямую");
  });

  await step("тема вручную", async () => {
    const before = await page.evaluate(() => document.documentElement.dataset.theme);
    await page.click(".top button[aria-label='Тема']");
    await page.waitForSelector(".drawer.on >> text=Тема");
    await page.click(`.drawer.on .chip:has-text('${before === "dark" ? "Светлая" : "Тёмная"}')`);
    await page.reload({ waitUntil: "domcontentloaded" }); await page.waitForSelector("h1");
    const after = await page.evaluate(() => document.documentElement.dataset.theme);
    if (after === before) throw new Error("тема не сменилась или не запомнилась");
    await page.click(".top button[aria-label='Тема']");
    await page.click(".drawer.on .chip:has-text('Как Telegram')");
    if (await page.evaluate(() => document.documentElement.dataset.theme) !== theme) throw new Error("«Как Telegram» не вернуло тему Telegram");
    await page.click(".drawer.on button:has-text('Готово')");
  });

  await step("тема: акцент, скругление, масштаб, клетка", async () => {
    const grid = () => page.evaluate(() => document.body.classList.contains("grid-bg"));
    if (await grid()) throw new Error("клетка на фоне включена по умолчанию");
    await page.click(".top button[aria-label='Тема']");
    // По умолчанию 75 %; окно при масштабе — во всю ширину телефона, без щели сбоку
    const z0 = await page.evaluate(() => [document.documentElement.style.zoom, innerWidth, Math.round(document.querySelector(".drawer.on").getBoundingClientRect().width)]);
    if (z0[0] !== "0.75" || (z0[1] <= 460 && Math.abs(z0[1] - z0[2]) > 1)) throw new Error("масштаб по умолчанию или ширина окна: " + z0);
    // Прежние 100 %, сохранённые вместе с темой, один раз сменяются на 75; выбранные заново — остаются
    const mig = await page.evaluate(() => { const k = "awg-look", was = localStorage.getItem(k), z = (v) => { localStorage.setItem(k, JSON.stringify(v)); return loadLook().zoom; };
      const r = [z({ skin: "toolza", zoom: 100 }), z({ skin: "toolza", zoom: 100, zv: 1 }), z({ skin: "toolza", zoom: 90 })];
      if (was == null) localStorage.removeItem(k); else localStorage.setItem(k, was); return r; });
    if (mig.join() !== "75,100,90") throw new Error("сохранённый масштаб: " + mig);
    await page.click(".drawer.on .tg[aria-label='Клетка на фоне']");
    await page.waitForSelector(".drawer.on .tg[aria-checked=true] .switch.on");
    if (!await grid()) throw new Error("клетка не включилась");
    await page.click(".drawer.on .swt[aria-label='Океан']");
    await page.$eval(".drawer.on input[aria-label='Масштаб']", (r) => { r.value = "90"; r.dispatchEvent(new Event("input")); });
    await page.$eval(".drawer.on input[aria-label='Скругление углов']", (r) => { r.value = "4"; r.dispatchEvent(new Event("input")); });
    await page.waitForSelector(".drawer.on .swt.on[aria-label='Океан']");
    await shot("25-look");
    const look = () => page.evaluate(() => { const st = document.documentElement.style;
      return [st.getPropertyValue("--acc").trim(), st.zoom, st.getPropertyValue("--rb").trim()]; });
    const a = await look();
    if (!/^hsl\(198/.test(a[0]) || a[1] !== "0.9" || a[2] !== "4px") throw new Error("акцент/масштаб/скругление не применились: " + a);
    // Знак Тулзы — в цвет акцента, как слово «toolza»: перекрашен в шапке и во вкладке
    const tz = () => page.evaluate(() => [document.querySelector(".top img.tz").src, document.getElementById("favicon").href]);
    const [logo, fav] = await tz();
    const dec = decodeURIComponent(logo.slice(logo.indexOf(",") + 1));
    if (!logo.startsWith("data:image/svg+xml;charset=utf-8,") || fav !== logo || /#2fe3ad|#27e57f/i.test(dec) || !/<svg/.test(dec))
      throw new Error("знак не перекрашен под акцент: " + logo.slice(0, 80));
    await page.reload({ waitUntil: "domcontentloaded" }); await page.waitForSelector("h1");
    const kept = await look();
    if (kept.join() !== a.join()) throw new Error("не запомнилось: " + kept);
    if (!await grid()) throw new Error("клетка не запомнилась");
    await page.click(".top button[aria-label='Тема']");
    await page.click(".drawer.on button:has-text('Сбросить')");
    await page.click(".drawer.on button:has-text('Готово')");
    const reset = await look();
    if (reset[0] !== "" || reset[1] !== "0.75" || reset[2] !== "16px" || await grid()) throw new Error("сброс не сработал: " + reset);
    const [logo0, fav0] = await tz();
    if (logo0 !== await page.evaluate(() => TZ_ICON) || fav0 !== logo0) throw new Error("после сброса знак не исходный");
  });

  await step("тема: флаг страны полотном на «Обзоре», яркость, потолок масштаба", async () => {
    await nav("/", ".head h1");
    const cloth = () => page.evaluate(() => { const c = document.querySelector("#cloth canvas"), H = document.documentElement;
      return { on: H.classList.contains("cloth"), fo: H.style.getPropertyValue("--fo"), mode: themeNow(), wide: H.scrollWidth <= H.clientWidth,
        fits: !c || Math.abs(c.getBoundingClientRect().bottom - document.querySelector(".head .day").getBoundingClientRect().bottom) < 12 }; });
    // Сумма точек у правого края — там сам флаг; 0 — холст пуст
    const ink = () => page.evaluate(() => { const c = document.querySelector("#cloth canvas"); if (!c || !c.width) return 0;
      return c.getContext("2d").getImageData(c.width >> 1, 0, c.width >> 1, c.height).data.reduce((s, x, i) => (s * 31 + x * (i % 251 + 1)) % 1e9, 0); });
    const drawn = async (what) => { for (let i = 0; i < 50; i++) { if (await ink()) return; await page.waitForTimeout(100); } throw new Error("полотно не нарисовано: " + what); };
    const bright = ".drawer.on input[aria-label='Яркость флага']", own = { dark: "0.3", light: "0.6" };
    const open = () => page.click(".top button[aria-label='Тема']");
    const set = (sel, v) => page.$eval(sel, (r, v) => { r.value = v; r.dispatchEvent(new Event("input")); }, v);
    if (profile === "none") {
      if ((await cloth()).on) throw new Error("страна не известна, а полотно есть");
      await open(); await page.waitForSelector(".drawer.on >> text=Страна сервера не определена");
    } else {
      await drawn("без WebGL");
      const a = await cloth();
      if (!a.on || a.fo !== own[a.mode] || !a.fits || !a.wide) throw new Error("полотно по умолчанию: " + JSON.stringify(a));
      // «· обновляю…» у даты рисунок не сдвигает: холст остаётся прежним
      const same = await page.evaluate(async () => { const c = document.querySelector("#cloth canvas"), e = document.querySelector(".head .eyebrow"), was = e.textContent, base = was.split(" · обновляю")[0];
        e.textContent = base; cloth.plan(); await Promise.resolve(); await Promise.resolve(); const a = document.querySelector("#cloth canvas");
        e.textContent = base + " · обновляю… данные 3 ч назад"; cloth.plan(); await Promise.resolve(); await Promise.resolve();
        const b = document.querySelector("#cloth canvas"); e.textContent = was; return a === b && !!c; });
      if (!same) throw new Error("флаг прыгает, пока «Обзор» обновляется");
      // Волна: кадры разные, а система просит меньше движения — один и тот же
      await page.evaluate(() => sessionStorage.setItem("gl", "1"));
      const reload = async () => { await page.reload({ waitUntil: "domcontentloaded" }); await page.waitForSelector(".head h1"); await drawn("WebGL"); };
      await reload();
      // Медленной машине (кадр дольше 64 мс) панель сама останавливает флаг: под нагрузкой он живёт
      // лишь первые кадры — поэтому кадры сверяются в самой странице и сразу, до трёх заходов
      const alive = () => page.evaluate(() => new Promise((ok) => { const t0 = performance.now(); let was = 0;
        const look = () => { const c = document.querySelector("#cloth canvas"), n = c && c.width ? c.getContext("2d").getImageData(c.width >> 1, 0, c.width >> 1, c.height).data.reduce((s, x, i) => (s * 31 + x * (i % 251 + 1)) % 1e9, 0) : 0;
          if (was && n && n !== was) ok(true); else if (performance.now() - t0 > 2500) ok(false); else { was = n || was; requestAnimationFrame(look); } };
        look(); }));
      let moved = await alive();
      for (let i = 0; i < 2 && !moved; i++) { await page.reload({ waitUntil: "domcontentloaded" }); await page.waitForSelector(".head h1"); moved = await alive(); }
      if (!moved) throw new Error("полотно не движется");
      await drawn("WebGL после движения");
      await shot("01c-cloth");
      await page.emulateMedia({ reducedMotion: "reduce" });
      await reload();
      const s0 = await ink(); await page.waitForTimeout(400);
      const calm = await ink() === s0;
      await page.emulateMedia({ reducedMotion: null });
      await page.evaluate(() => sessionStorage.removeItem("gl"));
      await page.reload({ waitUntil: "domcontentloaded" }); await page.waitForSelector(".head h1"); await drawn("после возврата");
      if (!calm) throw new Error("при «меньше движения» полотно колышется");
      // Своя яркость у каждой темы; 0 — без флага
      await open(); await page.waitForSelector("[data-name=cloth-prev] canvas");
      await set(bright, "50");
      if ((await cloth()).fo !== "0.5") throw new Error("яркость не меняется ползунком");
      const other = a.mode === "dark" ? "light" : "dark";
      await page.click(`.drawer.on .even3 button:has-text('${other === "light" ? "Светлая" : "Тёмная"}')`);
      await page.waitForFunction((m) => themeNow() === m, other, { timeout: T(3000) });
      if ((await cloth()).fo !== own[other]) throw new Error("у другой темы не своя яркость: " + (await cloth()).fo);
      await shot("01d-cloth-other");
      await set(bright, "0");
      await page.waitForFunction(() => !document.documentElement.classList.contains("cloth"), null, { timeout: T(3000) }).catch(() => { throw new Error("0 % — а флаг остался"); });
      await page.evaluate(() => { LOOK.mode = LOOK_DEF.mode; applyLook(true); });
    }
    // Телефон — от 75 до 100 %: больший масштаб, сохранённый на ПК, здесь не применяется
    const z = await page.$eval(".drawer.on input[aria-label='Масштаб']", (r) => [r.min, r.max]);
    if (z.join() !== "75,100") throw new Error("масштаб на телефоне: " + z);
    const big = await page.evaluate(() => { const was = LOOK.zoom; LOOK.zoom = 130; applyLook(); const v = document.documentElement.style.zoom; LOOK.zoom = was; applyLook(); return v; });
    if (big !== "") throw new Error("на телефоне применился масштаб ПК: " + big);
    await page.click(".drawer.on button:has-text('Сбросить')");
    await page.click(".drawer.on button:has-text('Готово')");
    if (profile !== "none") {
      const c = await cloth();
      if (c.fo !== own[c.mode] || !c.on) throw new Error("сброс не вернул яркость: " + JSON.stringify(c));
      await nav("/clients", "#app h1");
      await page.waitForFunction(() => !document.documentElement.classList.contains("cloth"), null, { timeout: T(3000) }).catch(() => { throw new Error("полотно видно не на «Обзоре»"); });
    }
  });

  await step("«Ещё»: остальные разделы снизу", async () => {
    await nav("/", ".head h1");
    await page.click("#tabbar a:has-text('Ещё')");
    await page.waitForSelector("#more.on .mg a >> nth=7");
    await shot("26-more");
    await page.click("#more .mg a:has-text('Бэкапы')");
    await page.waitForURL(/#\/backup$/);
    await page.waitForSelector("#tabbar a.on:has-text('Ещё')");      // раздел из «Ещё» — подсвечено «Ещё»
  });

  await step("нажатие на открытую вкладку обновляет экран", async () => {
    await nav("/clients", "[data-name]");
    await page.evaluate(() => { document.querySelector("#app h1").dataset.keep = "1"; });
    await page.click("#tabbar a:has-text('Клиенты')");
    await page.waitForFunction(() => document.querySelector("#app h1") && !document.querySelector("#app h1[data-keep]"), null, { timeout: T(5000) })
      .catch(() => { throw new Error("экран не обновился"); });
  });
  await step("ошибка: строки журнала, повторяющие её текст, не дублируются", async () => {
    const before = (await alerts()).length;
    await page.evaluate(() => { const e = new Error("Нет места на диске"); e.log = "→ Проверяю диск\n  × Нет места на диске"; fail(e); });
    const got = (await alerts()).slice(before).join("\n");
    await page.evaluate(() => { window.__log = window.__log.filter((l) => !l.startsWith("alert:")); });
    if (!/Проверяю диск/.test(got) || /×/.test(got) || got.split("Нет места на диске").length !== 2) throw new Error(JSON.stringify(got));
  });
  await step("длинный вопрос в окне Telegram режется с середины — вопрос в конце остаётся", async () => {
    const r = await page.evaluate(() => {
      const t = "Меняются: S1, S2.\nS1, S2 обязаны совпадать у клиентов: все клиенты потеряют связь.\n" + "▲ предупреждение. ".repeat(20)
        + "\nПеред записью — авто-бэкап. Применить?";
      const p = popupText(t);
      return [p.length, p.startsWith("Меняются"), p.endsWith("Применить?")];
    });
    if (r[0] > 256 || !r[1] || !r[2]) throw new Error(JSON.stringify(r));
  });
  await step("обрыв связи — «Нет связи с сервером», а не «Failed to fetch»", async () => {
    await nav("/client/alice/note", "textarea");
    await page.route(/\/api\/client\/note$/, (r) => r.abort());
    try { await expectAlert("Нет связи с сервером", () => page.click("button:has-text('Сохранить')")); }
    finally { await page.unroute(/\/api\/client\/note$/); }
  });
  await step("обзор: клиенты не загрузились — так и сказано, с повтором", async () => {
    await page.route(/\/api\/clients$/, (r) => r.abort());
    try {
      await nav("/", ".head h1");
      await page.waitForSelector("[data-name=clients-error] button:has-text('Повторить')");
      if (await page.locator("text=Клиентов пока нет").count() || await page.locator("text=/^Лимитов нет/").count())
        throw new Error("без списка клиентов — «Клиентов пока нет» / «Лимитов нет»");
    } finally { await page.unroute(/\/api\/clients$/); }
    await page.click("[data-name=clients-error] button:has-text('Повторить')");
    await page.waitForSelector(".topo svg .node[data-c=alice], .rlist");
  });
  await step("палитра команд", async () => {
    await page.click(".top .kbar");
    await page.waitForSelector(".pal.on input");
    await page.keyboard.type("сервер");
    await page.waitForSelector(".pal li.on:has-text('Сервер')");
    await page.keyboard.press("Enter");
    await page.waitForURL(/#\/server$/);
  });

  // ── Диагностика ──
  section("diag");
  await step("обзор: трафик за 14 дней — линией, чей — из списка, выбор запоминается", async () => {
    const T = "[data-name=traffic]", P = "[data-name=traffic-pick]";
    await nav("/", T + " .chart.line path.ln");
    const all = await page.textContent(T + " .tfpick");
    if (!/Все клиенты/.test(all) || !/больше всех alice, \d+%/.test(all)) throw new Error("подпись выбора: " + all);
    if (await page.locator(T + " .tfall").count()) throw new Error("сбросить нечего, а крестик есть");
    await shot("01b-traffic-clients");
    await page.click(T + " .tfpick");
    await page.waitForSelector(P);
    const rows = await page.locator(P + " .tfrow b").allTextContents();
    if (rows.join() !== "Все клиенты,alice,bob") throw new Error("в списке: " + rows.join());
    if (await page.locator(P + " input").count()) throw new Error("два клиента, а поиск есть");
    await page.click(P + " .tfrow >> text=bob");
    await page.waitForSelector(P, { state: "detached" });
    await page.waitForSelector(T + " .tfpick b >> text=bob");
    await nav("/", T + " .chart.line path.ln");
    if (!(await page.textContent(T + " .tfpick b")).includes("bob")) throw new Error("выбор клиента не запомнился");
    await shot("01c-traffic-client");
    await page.click(T + " .tfall");
    await page.waitForSelector(T + " .tfpick b >> text=Все клиенты");
    // Сорок клиентов: список с поиском, а на «Обзоре» — по-прежнему одна кнопка
    const many = await page.evaluate(() => {
      const list = Array.from({ length: 40 }, (_, i) => ({ name: "user-" + (i + 1), rx: 1e9 * (40 - i), tx: 1e7 })), got = [];
      trafficPick(list, "", 9e11, (n) => got.push(n)); window.__pick = got;
      return document.querySelectorAll("[data-name=traffic-pick] .tfrow").length;
    });
    if (many !== 41) throw new Error("строк в списке " + many + ", ждали 41");
    await page.fill(P + " input", "USER-39");
    if (await page.locator(P + " .tfrow").count() !== 1) throw new Error("поиск не сузил список");
    await page.fill(P + " input", "нет такого");
    await page.waitForSelector(P + " >> text=Такого клиента нет");
    await page.fill(P + " input", "user-39");
    await page.click(P + " .tfrow");
    await page.waitForSelector(P, { state: "detached" });
    if ((await page.evaluate(() => window.__pick)).join() !== "user-39") throw new Error("выбран не тот клиент");
  });
  await step("обзор: период трафика — от 7 дней до 6 месяцев, по неделям, выбор запоминается", async () => {
    const T = "[data-name=traffic]", total = () => page.textContent(T + " header b");
    const pick = async (n) => {
      await page.click(`${T} .kpills button[data-days="${n}"]`);
      await page.waitForSelector(`${T} .kpills button.on[data-days="${n}"]`);
      await page.waitForSelector(T + " [aria-busy]", { state: "detached" });
      await page.waitForSelector(T + " .chart");
    };
    // Перезагрузка, а не возврат с другого экрана: там сперва стоит прежний обзор, а в свежем
    // график может опоздать — между ними его нет вовсе. nav дождётся свежего, остаётся график
    const home = async () => { await nav("/", T); await page.waitForSelector(T + " .chart"); };
    await home();
    if (await page.locator(T + " .kpills button").count() !== 5) throw new Error("периодов не пять");
    if (await page.getAttribute(T + " .kpills button.on", "data-days") !== "14") throw new Error("по умолчанию не 14 дней");
    const t14 = await total();
    await pick(182);
    const all6 = await total();
    if (all6 === t14) throw new Error("за полгода столько же, сколько за 14 дней: " + t14);
    await page.waitForSelector(T + " [data-name=since] >> text=Данные с");
    await shot("01d-traffic-6m");
    await page.click(T + " .tfpick");
    await page.click("[data-name=traffic-pick] .tfrow >> text=alice");
    await page.waitForSelector(T + " .tfpick b >> text=alice");
    await page.waitForSelector(T + " [aria-busy]", { state: "detached" });
    if (await total() === all6) throw new Error("выбран один клиент, а итог — по всем");
    const week = async () => ({ n: await page.locator(T + " .chart .hit").count(), cap: await page.textContent(T + " .chart .cap") });
    let w = await week();
    if (w.n !== 26 || !/^\d\d\.\d\d–\d\d\.\d\d · /.test(w.cap)) throw new Error("6 месяцев — не 26 недель: " + JSON.stringify(w));
    await pick(91);
    await page.waitForFunction((s) => document.querySelectorAll(s + " .chart .hit").length === 13, T);
    if (await page.locator(T + " [data-name=since]").count()) throw new Error("три месяца заполнены, а пометка есть");
    await shot("01e-traffic-3m");
    await home();
    if (await page.getAttribute(T + " .kpills button.on", "data-days") !== "91") throw new Error("период не запомнился");
    await pick(7);
    await page.waitForFunction((s) => document.querySelectorAll(s + " .chart .hit").length === 7, T);
    await page.click(T + " .tfall");
    await pick(14);
    if (await total() !== t14) throw new Error("вернулись на 14 дней, а итог другой");
  });
  await step("карточка клиента: период графика", async () => {
    await nav("/client/alice", ".kpills button.on[data-days='30']");
    await page.waitForFunction(() => document.querySelectorAll(".chart .hit").length === 30);
    await page.click(".kpills button[data-days='182']");
    await page.waitForFunction(() => document.querySelectorAll(".chart .hit").length === 26);
    await shot("01f-client-6m");
    await page.click(".kpills button[data-days='30']");
    await page.waitForFunction(() => document.querySelectorAll(".chart .hit").length === 30);
  });
  await step("обзор: опоздавший график дорисовывается без новых запросов сводки и клиентов", async () => {
    await nav("/clients", "[data-name]");
    const seen = { status: 0, clients: 0 };
    const onReq = (r) => { const m = /\/api\/(status|clients)$/.exec(r.url()); if (m) seen[m[1]]++; };
    let release;
    const gate = new Promise((ok) => { release = ok; });
    const slow = async (r) => { if ((r.request().postData() || "").includes('"traffic","daily"')) await gate; await r.continue(); };
    page.on("request", onReq);
    await page.route("**/api/call", slow);
    try {
      await page.evaluate(() => { location.hash = "/"; });
      await page.waitForFunction(() => { const a = document.getElementById("app"); return !a.querySelector(".spin") && !a.classList.contains("reloading"); });
      await page.waitForTimeout(500);
      if (await page.locator("[data-name=traffic] .chart").count()) throw new Error("график ещё не пришёл, а он на экране");
      release();
      await page.waitForSelector("[data-name=traffic] .chart");
      await page.waitForTimeout(300);
      if (seen.status !== 1 || seen.clients !== 1) throw new Error("дорисовка запросила заново: " + JSON.stringify(seen));
    } finally {
      release();
      page.off("request", onReq);
      await page.unroute("**/api/call", slow);
    }
  });
  await step("диагностика", async () => { await nav("/diag", "text=Система"); await shot("40-diag"); });
  await step("скорость панели: экраны, вызовы awg2, замер и отчёт", async () => {
    await nav("/clients", "[data-name]");
    await nav("/server", "h1");
    // Server-Timing от бота дошёл до страницы: у запросов — время awg2
    const withAwg = await page.evaluate(() => PERF.req.some((r) => r.awg.length && r.bot > 0));
    if (!withAwg) throw new Error("в замере запросов нет времени awg2 (Server-Timing)");
    await nav("/diag", "text=Скорость панели");
    await page.click("text=Скорость панели");
    await page.waitForSelector("[data-name=perf-sys] >> text=Ядер процессора");
    const navText = await page.textContent("[data-name=perf-nav]");
    if (!/\/clients/.test(navText) || !/\/server/.test(navText)) throw new Error("экраны: " + navText);
    if (/alice|bob/.test(navText)) throw new Error("в замере имена клиентов: " + navText);
    await page.waitForSelector("[data-name=perf-stats] >> text=clients list");
    await page.click("button:has-text('Замерить')");
    await page.waitForSelector("[data-name=perf-run] >> text=Один вызов awg2", { timeout: 60000 });
    await page.waitForSelector("[data-name=perf-run] >> text=tunnels status");
    await page.click("button:has-text('По одному')");
    await page.waitForSelector("[data-name=perf-prof] >> text=Где время у", { timeout: 90000 });
    await page.click("[data-name=perf-copy]");
    await shot("40a-perf");
    await nav("/diag", "text=Система");          // следующие шаги — с экрана диагностики
  });
  await step("домены мимикрии", async () => {
    await page.click("text=Домены мимикрии: мир");
    await page.waitForFunction(() => /готово|ошибка/.test((document.querySelector("#app .jobhead .pill") || {}).textContent || ""),
      null, { timeout: 90000 });
    await shot("41-domains");
  });
  await step("задача: связь пропала — «нет связи», «Повторить проверку» доводит до итога", async () => {
    await nav("/diag", "text=Система");
    await page.evaluate(() => { window.AWG_JOB_LOST_MS = 2500; });
    await page.route(/\/api\/job\/status$/, (r) => r.abort());
    try {
      await page.click("text=Домены мимикрии: мир");
      await page.waitForSelector(".jobhead .pill:has-text('нет связи')", { timeout: T(20000) });
      await page.waitForSelector("text=задача могла продолжиться на сервере");
      await page.waitForSelector("button:has-text('Назад')");
    } finally { await page.unroute(/\/api\/job\/status$/); await page.evaluate(() => { delete window.AWG_JOB_LOST_MS; }); }
    await page.click("button:has-text('Повторить проверку')");
    await page.waitForFunction(() => /готово|ошибка/.test((document.querySelector("#app .jobhead .pill") || {}).textContent || ""),
      null, { timeout: 90000 });
  });
  await step("задача: ушли с экрана — итог подсказкой", async () => {
    await nav("/diag", "text=Система");
    // Первый ответ о задаче — уже после ухода с экрана
    await page.route(/\/api\/job\/status$/, async (r) => { await new Promise((ok) => setTimeout(ok, 2500)); r.continue().catch(() => {}); });
    try {
      await page.click("text=Домены мимикрии: мир");
      await page.waitForSelector(".jobhead .pill:has-text('идёт')");
      await page.evaluate(() => { location.hash = "/server"; });
      await page.waitForSelector("text=Endpoint");
      await toastSeen(/Домены мимикрии \(мир\): (готово|ошибка)/, { timeout: 90000 });
    } finally { await page.unroute(/\/api\/job\/status$/); }
  });
  await step("задача идёт: «Отменить» (у поиска) и «Назад»; итог «отменено»", async () => {
    await nav("/diag", "text=Система");
    // Ответы задачи подменены: отмену на сервере проверяет тест awg2 (job stop)
    let stopped = false, cancel = true;
    const json = (r, body) => r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    await page.route(/\/api\/job$/, (r) => json(r, { ok: true, data: { id: "20261204-000000-abcd", cancel } }));
    await page.route(/\/api\/job\/status$/, (r) => json(r, { ok: true, data: stopped
      ? { state: "done", ok: false, rc: 130, error: "Отменено", offset: 20, log: "  ▲ Отменено\n" }
      : { state: "running", offset: 10, log: "сканирую…\n" } }));
    await page.route(/\/api\/job\/stop$/, (r) => { stopped = true; json(r, { ok: true, data: null }); });
    try {
      await page.click("text=Домены мимикрии: мир");
      await page.waitForSelector("[data-name=job-cancel]");
      await page.waitForSelector("[data-name=job-leave]");
      await page.click("[data-name=job-cancel]");
      await page.waitForSelector(".jobhead .pill:has-text('отменено')", { timeout: T(10000) });
      await page.waitForSelector(".jobhead .jt >> text=Отменено — ничего не изменилось");
      const asked = (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("confirm:Отменить «Домены мимикрии"));
      if (!asked.length) throw new Error("отмена без вопроса");
      if (await page.$("[data-name=job-cancel]")) throw new Error("«Отменить» осталась после итога");
      // Не прерываемая задача — только «Назад»: уходит с экрана, задача идёт дальше
      await nav("/diag", "text=Система");
      stopped = false; cancel = false;
      await page.click("text=Домены мимикрии: мир");
      await page.waitForSelector("[data-name=job-leave]");
      if (await page.$("[data-name=job-cancel]")) throw new Error("«Отменить» у не прерываемой задачи");
      await page.click("[data-name=job-leave]");
      await page.waitForFunction(() => !document.querySelector("#app .jobhead"), null, { timeout: T(5000) });
      stopped = true;                 // итог пришёл, когда экран уже другой — подсказкой
      await toastSeen(/Домены мимикрии \(мир\): отменено/, { timeout: T(10000) });
    } finally {
      await page.unroute(/\/api\/job$/); await page.unroute(/\/api\/job\/status$/); await page.unroute(/\/api\/job\/stop$/);
    }
    const r = await page.evaluate(() => fetch("/api/job/stop", { method: "POST", headers: { "Content-Type": "application/json",
      Authorization: "tma " + Telegram.WebApp.initData }, body: JSON.stringify({ id: "20261204-000000-dead" }) }).then((x) => x.json()));
    if (r.ok !== false || !/нет/.test(r.error || "")) throw new Error("/api/job/stop с чужим номером: " + JSON.stringify(r));
  });
  await step("журналы", async () => {
    await nav("/diag/logs", ".item");
    const n = await page.locator(".item").count();
    if (n < 15) throw new Error("журналов в списке " + n);
    await page.click(".item >> text=Telegram-бот"); await page.waitForSelector("pre");
  });
  await step("тест мимикрии: клиенты", async () => { await nav("/diag/sniff", ".item"); await page.waitForSelector(".item >> text=alice"); });
  await step("DPI у клиента", async () => {
    await nav("/diag/dpi", "pre");
    await page.click("pre >> nth=0"); await toastSeen("Скопировано");
    await shot("42-dpi");
  });

  // ── Бэкапы ──
  section("backup");
  await step("бэкап: создать и в чат", async () => {
    await nav("/backup", "text=Бэкапов на сервере нет");
    await page.click("button:has-text('Создать')");
    await page.waitForSelector("text=Файл — в чате с ботом", { timeout: 90000 });
    await shot("43-backup-done");
  });
  await step("автобэкап", async () => {
    await nav("/backup", "[data-name=autobackup]");
    await page.click("[data-name=autobackup] button:has-text('Каждый день')");
    await page.waitForSelector("[data-name=autobackup] >> text=/ежедневно · хранить 7/");
    await page.click("[data-name=autobackup] button:has-text('14')");
    await page.waitForSelector("[data-name=autobackup] >> text=/хранить 14/");
    await shot("44a-autobackup");
    await page.click("[data-name=autobackup] button:has-text('Выкл')");
    await page.waitForSelector("[data-name=autobackup] >> text=выключен");
  });
  await step("бэкапы на сервере", async () => {
    await nav("/backup", ".item");
    if (await page.locator(".item").count() !== 2) throw new Error("ждали каталог и архив");
    await shot("44-backups");
    await page.click(".item >> nth=0");
    await page.click(".sheet >> text=Прислать в чат");
    await toastSeen("в чате с ботом");
  });
  await step("бэкап с телефона", async () => {
    const dir = `${sandboxRoot}/awg_backup`;
    const archive = fs.readdirSync(dir).find((f) => f.endsWith(".tar.gz"));
    await page.setInputFiles("input[type=file]", `${dir}/${archive}`);
    await page.waitForURL(/#\/backup\/restore$/);
    await page.waitForSelector("text=Клиентов");
    await shot("45-restore");
  });
  await step("восстановление не запустилось (awg2 занят) — файл остаётся: «Назад» ведёт к нему, в «Бэкапах» — «Продолжить»", async () => {
    await page.route(/api\/job$/, (r) => r.fulfill({ status: 200, contentType: "application/json",
      body: JSON.stringify({ ok: false, rc: 75, error: "Идёт другая операция" }) }));
    try {
      await page.click("button:has-text('Восстановить')");
      await page.waitForSelector(".jobhead .pill.bad");
    } finally { await page.unroute(/api\/job$/); }
    await page.click("button:has-text('Назад')");
    await page.waitForSelector("[data-name=backup-inspect] >> text=Клиентов");
    await page.evaluate(() => { location.hash = "/backup"; });
    await page.waitForSelector("#app:not(.reloading) [data-name=backup-resume]");
    await page.click("[data-name=backup-resume] .item");
    await page.waitForSelector("[data-name=backup-inspect] >> text=Клиентов");
  });
  await step("восстановление", async () => {
    await page.click("button:has-text('Восстановить')");
    await page.waitForSelector("h1:has-text('Восстановление из бэкапа') + .jobhead .pill.ok", { timeout: 90000 });
    await shot("46-restored");
  });
  await step("не бэкап — понятная ошибка", async () => {
    await nav("/backup", ".item");
    await page.setInputFiles("input[type=file]", { name: "photo.tar.gz", mimeType: "application/gzip", buffer: Buffer.from("not a tar") });
    await page.waitForSelector("text=Архив не распаковался");
    await page.waitForSelector("text=это не архив tar.gz");
  });
  const BPW = "S3cret-pass!", bkey = `${sandboxRoot}/var/lib/awg2/backup.key`;
  await step("пароль бэкапов: плохой — отказ; задан — файл в чат зашифрован; убран", async () => {
    // Экран уже открывался: сперва его снимок («reloading»), потом свежий — он стёр бы введённое
    await nav("/backup", "#app:not(.reloading) [data-name=backup-key]");
    await page.waitForSelector("#app:not(.reloading) [data-name=backup-key] >> text=не задан");
    const inp = "[data-name=backup-key] input[aria-label='Пароль бэкапов']";
    const inp2 = "[data-name=backup-key] input[aria-label='Пароль бэкапов ещё раз']";
    await page.fill(inp, "short1");
    await page.fill(inp2, "short1");
    await expectAlert("от 8 до 128", () => page.click("[data-name=backup-key] button:has-text('Задать')"));
    await page.fill(inp, BPW);
    await page.fill(inp2, BPW + "x");
    await expectAlert("Пароли не совпадают", () => page.click("[data-name=backup-key] button:has-text('Задать')"));
    if (fs.existsSync(bkey)) throw new Error("плохой пароль записан");
    await page.fill(inp2, BPW);
    await page.press(inp2, "Enter");
    await toastSeen("Пароль задан");
    await page.waitForSelector("[data-name=backup-key] >> text=задан");
    if (fs.readFileSync(bkey, "utf8") !== BPW + "\n") throw new Error("пароль не записан");
    if (await page.inputValue(inp) !== "" || await page.inputValue(inp2) !== "") throw new Error("пароль остался в поле");
    await page.click("button:has-text('Создать')");
    await page.waitForSelector("text=Зашифрован паролем бэкапов", { timeout: 90000 });
    await nav("/backup", "[data-name=backup-key]");
    await page.click("[data-name=backup-key] button:has-text('Убрать пароль')");
    await toastSeen("Пароль убран");
    const asked = (await page.evaluate(() => window.__log)).filter((l) => l.startsWith("confirm:Убрать пароль?"));
    if (!asked.length) throw new Error("убрать — без подтверждения");
    if (fs.existsSync(bkey)) throw new Error("пароль не убран");
    await page.waitForSelector("[data-name=backup-key] >> text=не задан");
  });
  await step("зашифрованный бэкап с телефона: пароль спрашивается, неверный — причина, верный — восстановление", async () => {
    const dir = `${sandboxRoot}/awg_backup`;
    const archive = fs.readdirSync(dir).find((f) => f.endsWith(".tar.gz"));
    const enc = `${sandboxRoot}/phone-backup.tar.gz.enc`;
    require("child_process").execFileSync("openssl", ["enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-md", "sha256",
      "-salt", "-in", `${dir}/${archive}`, "-out", enc, "-pass", "pass:" + BPW]);
    await nav("/backup", "[data-name=backup-key]");
    await page.setInputFiles("input[type=file]", enc);
    await page.waitForURL(/#\/backup\/restore$/);
    await page.waitForSelector("[data-name=backup-pass] >> text=Бэкап зашифрован");
    const inp = "[data-name=backup-pass] input[type=password]";
    await page.fill(inp, "wrong-password");
    await page.click("[data-name=backup-pass] button:has-text('Открыть')");
    await page.waitForSelector("[data-name=backup-pass] >> text=не подходит");
    await page.fill(inp, BPW);
    await page.press(inp, "Enter");
    await page.waitForSelector("[data-name=backup-inspect] >> text=Клиентов");
    await page.waitForSelector("[data-name=backup-inspect] >> text=🔐");
    await shot("45b-restore-enc");
    await page.click("button:has-text('Восстановить')");
    await page.waitForSelector("h1:has-text('Восстановление из бэкапа') + .jobhead .pill.ok", { timeout: 90000 });
    // eslint-disable-next-line no-undef
    const left = await page.evaluate(() => JSON.stringify(S.restore));
    if ((left || "").includes(BPW)) throw new Error("пароль остался в памяти страницы: " + left);
  });

  // ── Обновление ──
  section("update");
  // Главная сама заглядывает в канал — v9.9.9 может быть уже известна
  await step("обновление", async () => { await nav("/update", "text=Канал"); await page.waitForSelector("text=стабильный"); await shot("47-update"); });
  await step("обновление: счётчик установок — по умолчанию включён, выключается и включается, состояние в awg2", async () => {
    const row = ".card.item:has-text('Счётчик установок')";
    await nav("/update", row + " .switch.on");
    await page.waitForSelector(row + " >> text=только канал, версия и месяц");
    await page.click(row);
    await toastSeen("Счётчик установок выключен");
    await nav("/update", row + " .switch");
    if (await page.locator(row + " .switch.on").count()) throw new Error("после выключения переключатель снова включён");
    await page.click(row);
    await toastSeen("Счётчик установок включён");
    await nav("/update", row + " .switch.on");
  });
  await step("проверка обновлений — на месте, экран не перерисовывается", async () => {
    await page.evaluate(() => { document.querySelector("#app h1").dataset.keep = "1"; });
    await page.click("button:has-text('Проверить')");
    await toastSeen(/Доступно: awg2 v9\.9\.9/);
    // Одна кнопка «Обновить» — awg2, затем бот и панель; новая версия — рядом с установленной
    await page.waitForSelector("[data-name=update-go]");
    await page.waitForSelector("[data-name=versions] >> text=→ v9.9.9");
    if (await page.$("#app button:has-text('Обновить бота')")) throw new Error("на экране обновления осталась отдельная кнопка бота");
    if (!await page.$("#app h1[data-keep]")) throw new Error("экран обновления перерисовался целиком");
    // Список изменений из CHANGELOG.md канала — разметка без innerHTML
    await page.waitForSelector(".chlog-h >> text=Что нового в v9.9.9");
    await page.waitForSelector(".chlog b >> text=Новое");
    await page.waitForSelector(".chlog code >> text=сборка");
    await page.waitForSelector(".chlog li >> text=со второй строкой");
    await page.waitForSelector(".chlog h4 >> text=Туннели");
    if (/#|---/.test(await page.textContent(".chlog"))) throw new Error("в списке изменений видна разметка: " + await page.textContent(".chlog"));
    if (await page.locator(".chlog-v >> text=v1.1.1").count()) throw new Error("в списке изменений — уже установленная версия");
    await shot("48-update-available");
  });
  await step("обновление: анимация по этапам журнала, связь пропала — «жду связь», в конце — 100% и готово", async () => {
    // Задача подставная: настоящее обновление заменило бы awg2 стенда
    const ver = await page.evaluate(() => S.version);
    // null — бот перезапускается: запрос не доходит, задача на сервере идёт дальше
    const steps = [["running", "→ Канал: стабильный\n"], ["running", "→ Прежняя версия: /usr/local/bin/awg2.bak\n√ Установлено: " + ver + "\n"],
      ["running", "→ Бот и панель: 3.4.65 → 3.4.66\n→ Зависимости Python...\n"], null, null, null,
      ["done", "→ Код и зависимости: /opt/awg-bot\n√ Бот перезапущен на новом коде\n"]];
    let i = 0;
    await page.route("**/api/job", (r) => r.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, data: { id: "fake1" } }) }));
    await page.route("**/api/job/status", (r) => {
      const cur = steps[Math.min(i, steps.length - 1)]; i++;
      if (!cur) return r.abort();
      const [state, log] = cur;
      r.fulfill({ contentType: "application/json", body: JSON.stringify({ ok: true, data:
        { state, log, offset: i, ok: state === "done", data: { version: ver } } }) });
    });
    try {
      await page.click("[data-name=update-go]");
      // По умолчанию — логотип; тонкой шкалы у «Обновить» нет
      await page.waitForSelector("[data-name=upd-anim].ua--line");
      if (await page.$(".jobhead .jbar")) throw new Error("у «Обновить» и анимация, и шкала");
      await page.waitForFunction(() => +document.querySelector("[data-name=upd-anim]").getAttribute("aria-valuenow") >= 45, null, { timeout: T(15000) });
      await page.waitForSelector("[data-name=upd-anim].wait", { timeout: T(15000) });
      await page.waitForSelector(".jobhead .jt >> text=жду связь");
      const waitPct = +await page.getAttribute("[data-name=upd-anim]", "aria-valuenow");
      if (waitPct >= 85) throw new Error("без связи шкала ушла за следующий этап: " + waitPct);
      await shot("48a-update-wait");
      await page.waitForSelector("[data-name=upd-anim].done[aria-valuenow='100']", { timeout: T(15000) });
      if (await page.$("[data-name=upd-anim].wait")) throw new Error("связь вернулась, а «жду связь» осталось");
      // Конфетти по умолчанию: холст поверх экрана, нажатий не ловит и сам уходит
      const conf = await page.waitForSelector("body > canvas.fest:not(#ny-snow)", { state: "attached", timeout: T(5000) });
      if (await conf.evaluate((c) => getComputedStyle(c).pointerEvents) !== "none") throw new Error("конфетти перехватывают нажатия");
      // Знак налит целиком, полоса полная, процента нет, версия — в плашке вместо шагов
      await page.waitForTimeout(900);
      const geo = await page.evaluate(() => { const q = (s) => document.querySelector("[data-name=upd-anim] " + s), r = (s) => q(s).getBoundingClientRect(), o = (s) => +getComputedStyle(q(s)).opacity;
        return { bar: r(".ua-bar i").width / r(".ua-bar").width, ink: parseFloat((q(".ua-ink").style.webkitMaskSize || q(".ua-ink").style.maskSize).split(" ")[1]), n: r(".ua-n").width, steps: o(".ua-steps"), chip: o(".ua-chip"), text: q(".ua-chip").textContent }; });
      if (geo.bar < 0.99 || !(geo.ink >= 100) || geo.n > 0 || geo.steps > 0.05 || geo.chip < 0.95 || !geo.text.includes(ver)) throw new Error("конец обновления: " + JSON.stringify(geo));
      await page.waitForSelector("body > canvas.fest:not(#ny-snow)", { state: "detached", timeout: T(9000) });
      await page.waitForFunction(() => /^[^%]*\d+\s*с$/.test(document.querySelector(".jobhead .jt").textContent.trim()), null, { timeout: T(5000) })
        .catch(async () => { throw new Error("строка времени: " + await page.textContent(".jobhead .jt")); });
      await shot("48a-update-done");
    } finally {
      // Подмена задач — только для этого шага: иначе следующие задачи получили бы её ответы
      await page.unroute("**/api/job"); await page.unroute("**/api/job/status");
    }
    const r = await page.evaluate(() => [jobReached(JOB_STAGES["bot update"], "Скачиваю код бота\nЗависимости Python..."),
      jobReached(JOB_STAGES["bot update"], ""), jobReached(JOB_STAGES["update install"], "Установлено: v1\nБот и панель: 1 → 2"),
      jobReached(JOB_STAGES["update install"], "Бот и панель — уже последние (3.4.65)")]);
    if (JSON.stringify(r) !== "[[30,75],[0,5],[45,52],[96,100]]") throw new Error("этапы обновления: " + JSON.stringify(r));
    await nav("/update", "text=Канал");
  });
  await step("тема: анимация обновления — логотип, кольцо или капля, с предпросмотром", async () => {
    await page.click(".top button[aria-label='Тема']");
    const pick = ".drawer.on [data-name=upd-anim-pick]";
    await page.waitForSelector(pick + " button[data-v=line].on");
    await page.waitForSelector(".drawer.on .ua-prev .ua--line");
    // Прежнее «кольцо по умолчанию» из старых настроек — логотип; выбранное теперь — остаётся
    const old = await page.evaluate(() => { const k = "awg-look", was = localStorage.getItem(k), r = [{ upd: "ring" }, { upd: "ring", uv: 1 }, { upd: "wave" }].map((v) => { localStorage.setItem(k, JSON.stringify(v)); return loadLook().upd; });
      if (was == null) localStorage.removeItem(k); else localStorage.setItem(k, was); return r.join(); });
    if (old !== "line,ring,wave") throw new Error("вид из старых настроек: " + old);
    await page.click(pick + " button[data-v=wave]");
    await page.waitForSelector(".drawer.on .ua-prev .ua--wave");
    const saved = await page.evaluate(() => JSON.parse(localStorage.getItem("awg-look") || "{}").upd);
    if (saved !== "wave") throw new Error("выбор не запомнился: " + saved);
    await page.click(pick + " button[data-v=line]");
    await page.waitForSelector(".drawer.on .ua-prev .ua--line");
    // Кольцо: галочка — внутри, процента под ней не видно
    const ck = await page.evaluate(async () => { const a = updAnim("ring"); document.body.append(a.el); a.finish(true, "v1"); await new Promise((ok) => setTimeout(ok, 1900)); const q = (s) => a.el.querySelector(s);
      const r = { ic: q(".ua-ck").getBoundingClientRect().width / q(".ua-ring > svg").getBoundingClientRect().width, ck: +getComputedStyle(q(".ua-ck")).opacity, n: +getComputedStyle(q(".ua-n")).opacity }; a.el.remove(); return r; });
    if (!(ck.ic > 0 && ck.ic < 0.5) || ck.ck !== 1 || ck.n > 0.05) throw new Error("галочка в кольце: " + JSON.stringify(ck));
    // Все три вида: 0% сразу, до первого кадра; ошибка — красная и без «готово»; после конца — плашка с версией
    const kinds = await page.evaluate(async () => {
      const bad = [], box = document.createElement("div"); document.body.append(box);
      const wait = (ms) => new Promise((ok) => setTimeout(ok, ms)), acc = getComputedStyle(document.documentElement).getPropertyValue("--red").trim();
      for (const k of ["ring", "line", "wave"]) {
        const a = updAnim(k), e = updAnim(k), el = a.el, st = () => el.querySelectorAll(".ua-step.ok").length; box.append(el, e.el);
        const pct = () => (k === "wave" ? "" : [...el.querySelectorAll(".ua-n .dg > i:last-child")].map((x) => x.textContent).join(""));
        if (el.getAttribute("aria-valuenow") !== "0" || (k !== "wave" && pct() !== "0%") || st() !== 0) bad.push(k + ": начало " + pct() + "/" + st());
        a.set(60); e.set(30); await wait(2600);
        const v = +el.getAttribute("aria-valuenow");
        if (v < 45 || v > 60 || (k !== "wave" && Math.abs(parseInt(pct(), 10) - v) > 1) || st() !== 1) bad.push(k + ": 60% → " + v + ", " + pct() + ", шагов " + st());
        if (k === "line" && Math.abs(el.querySelector(".ua-bar i").offsetWidth / el.querySelector(".ua-bar").offsetWidth * 100 - v) > 3) bad.push("line: полоса не равна проценту");
        if (k === "wave") { const c = el.querySelector("canvas"), d = c.getContext("2d").getImageData(c.width / 2, c.height * 0.9, 1, 1).data; if (d[3] < 200) bad.push("wave: шар пуст внизу"); }
        e.finish(false); a.finish(true, "v9.9.9"); await wait(1500);
        if (!e.el.classList.contains("bad") || e.el.classList.contains("done") || e.el.querySelector(".ua-chip").textContent) bad.push(k + ": ошибка выглядит как готово");
        const part = e.el.querySelector(".ua-ring, .ua-bar, .ua-ball"); if (getComputedStyle(part).getPropertyValue("--acc").trim() !== acc) bad.push(k + ": ошибка не красная");
        if (!el.classList.contains("done") || el.getAttribute("aria-valuenow") !== "100" || st() !== 3 || !el.querySelector(".ua-chip").textContent.includes("v9.9.9")) bad.push(k + ": конец " + el.className + " " + st());
      }
      box.remove(); return bad;
    });
    if (kinds.length) throw new Error(kinds.join("; "));
    await page.click(pick + " button[data-v=ring]");
    await page.waitForSelector(".drawer.on .ua-prev .ua--ring");
    // Раздел анимации — ниже «Клетки на фоне»
    const below = await page.evaluate(() => { const t = (s) => document.querySelector(".drawer.on " + s).getBoundingClientRect().top;
      return t("[data-name=upd-anim-pick]") > t("[aria-label='Клетка на фоне']"); });
    if (!below) throw new Error("выбор анимации обновления — выше «Клетки на фоне»");
    // Конфетти в конце — переключатель, по умолчанию включён, выбор запоминается
    const cf = ".drawer.on [data-name=upd-confetti]";
    await page.waitForSelector(cf + "[aria-checked=true]");
    await page.click(cf);
    await page.waitForSelector(cf + "[aria-checked=false]");
    if (await page.evaluate(() => JSON.parse(localStorage.getItem("awg-look") || "{}").confetti) !== false) throw new Error("конфетти: выбор не запомнился");
    await page.click(cf);
    await page.waitForSelector(cf + "[aria-checked=true]");
    await page.keyboard.press("Escape");
    await nav("/update", "text=Канал");
  });
  await step("стрелка ↑ у версии в шапке", async () => {
    await page.waitForSelector(".top .lockup text >> text=↑");
    if (!/доступна v9\.9\.9/.test(await page.getAttribute(".top .lock", "title"))) throw new Error("у стрелки нет подсказки с версией");
    await page.waitForSelector("#tabbar .tdot");                       // точка на «Ещё»: обновление — там
    await nav("/", ".top .lockup");
    await shot("48b-update-arrow");
    await page.click(".top .lock");
    await page.waitForURL(/#\/update$/);
    await page.waitForSelector("text=Канал");
  });
  await step("бета-канал", async () => {
    // Сводка, запрошенная до переключения, приходит после него — прежний канал
    // не затирает выбранный (иначе шапка — «стабильный» до следующей сводки)
    let late = null;
    await page.route("**/api/status", async (r) => {
      const first = !late;
      if (first) late = new Promise((ok) => setTimeout(ok, 2500));
      const resp = await r.fetch();          // ответ сервера — на момент запроса
      if (first) await late;
      return r.fulfill({ response: resp });
    });
    await page.evaluate(() => { refreshStatus(); });
    await page.click("button:has-text('Бета-канал')");
    await page.waitForSelector("text=бета — ранние сборки");
    await page.waitForFunction(() => /beta/.test(document.querySelector(".top .lockup").getAttribute("aria-label")));
    await late;
    await page.waitForTimeout(300);
    await page.unroute("**/api/status");
    if (!/beta/.test(await page.getAttribute(".top .lockup", "aria-label"))) throw new Error("запоздалая сводка вернула шапке стабильный канал");
    await page.waitForSelector(".top .lockup text >> text=BETA");
    await shot("48c-beta");
    if (/null|undefined/.test(await page.textContent(".top"))) throw new Error("в шапке «null»");
    // Самая длинная надпись — версия, ↑ и BETA: флаг её не перекрывает, шапка не шире экрана
    const vp = page.viewportSize();
    for (const width of [320, 360, 375, 390, 412]) {
      await page.setViewportSize({ width, height: vp.height });
      const r = await page.evaluate(() => {
        drawTop();
        const box = (sel) => document.querySelector(sel).getBoundingClientRect();
        const l = box(".top .lockup"), f = box(".top .cflag"), k = box(".top .kbar");
        // Правый край шапки (кнопка «Тема») — не за экраном; и экран «Обновление» не шире окна
        const last = [...document.querySelector(".top").children].pop().getBoundingClientRect();
        return { lockR: Math.round(l.right), flagL: Math.round(f.left), flagR: Math.round(f.right), kbarL: Math.round(k.left), topR: Math.round(last.right),
          over: document.documentElement.scrollWidth - document.documentElement.clientWidth };
      });
      if (r.lockR > r.flagL || r.flagR > r.kbarL || r.topR > width || r.over > 0) throw new Error(`шапка на ${width}px: ` + JSON.stringify(r));
      if (SHOTS && width === 360) await page.screenshot({ path: `${out}/48d-beta-360.png` });
    }
    // Поворот телефона / окно Telegram Desktop: название выбирает размер при отрисовке,
    // а шапку никто не вызывал — после широкого окна оно оставалось крупным и теснило флаг
    await page.setViewportSize({ width: 844, height: 390 });
    await page.evaluate(() => drawTop());
    await page.setViewportSize({ width: 360, height: 844 });
    await page.waitForTimeout(500);
    const rot = await page.evaluate(() => {
      const box = (sel) => document.querySelector(sel).getBoundingClientRect();
      const l = box(".top .lockup"), f = box(".top .cflag"), k = box(".top .kbar");
      return { lockR: Math.round(l.right), flagL: Math.round(f.left), flagR: Math.round(f.right), kbarL: Math.round(k.left),
        over: document.documentElement.scrollWidth - document.documentElement.clientWidth };
    });
    if (rot.lockR > rot.flagL || rot.flagR > rot.kbarL || rot.over > 0) throw new Error("шапка после поворота: " + JSON.stringify(rot));
    await page.setViewportSize(vp);
    await page.evaluate(() => drawTop());
  });
  // ── WG + обфускатор ──
  section("wgobf");
  await step("обфускатор: клиент ob1 в сети, трафик в карточке", async () => {
    await nav("/wgobf", "[data-name=wgobf]");
    await page.waitForSelector("[data-name=ob1] >> text=онлайн");
    await page.waitForSelector("[data-name=ob1] >> text=↓ 3.0 МБ ↑ 1.0 МБ");
    await shot("50-wgobf");
  });
  await step("обфускатор: маскировка", async () => {
    await page.click(".seg button:has-text('NONE')");
    await toastSeen("NONE");
  });
  await step("обзор: «нужна перезагрузка» — коротко, убирается крестиком до нового ядра", async () => {
    const fs = require("fs"), f = `${sandboxRoot}/reboot.txt`, R = "#app:not(.reloading) ";
    fs.writeFileSync(f, "новое ядро 6.8.0-146 — нужна перезагрузка\n");
    try {
      // Сводку бот держит в кэше — повод появился мимо awg2
      await page.waitForTimeout(CACHE_WAIT);
      await nav("/", R + "[data-name=alerts] >> text=новое ядро 6.8.0-146 — нужна перезагрузка");
      await shot("04-reboot-alert");
      await nav("/server", R + "[data-name=alerts] >> text=новое ядро 6.8.0-146");
      await page.click("[data-name=alerts] .row:has-text('новое ядро') button[aria-label=Убрать]");
      await page.waitForSelector("text=новое ядро 6.8.0-146", { state: "detached" });
      await nav("/", R + "[data-name=routes]");
      if (await page.$("text=новое ядро 6.8.0-146")) throw new Error("на обзоре убранное замечание вернулось");
      // Ещё более новое ядро — другой текст: замечание снова на месте
      fs.writeFileSync(f, "новое ядро 6.8.0-150 — нужна перезагрузка\n");
      await page.waitForTimeout(CACHE_WAIT);
      await nav("/", R + "[data-name=alerts] >> text=новое ядро 6.8.0-150 — нужна перезагрузка");
    } finally {
      fs.unlinkSync(f);
      await page.evaluate(() => localStorage.removeItem("awg-hidden-alerts"));
    }
  });
  await step("обзор: убранное «обновлены пакеты» забывается, когда повод сменился или пропал, — такой же позже покажется", async () => {
    const fs = require("fs"), f = `${sandboxRoot}/reboot.txt`, R = "#app:not(.reloading) ", t = "обновлены пакеты — нужна перезагрузка";
    fs.writeFileSync(f, t + "\n");
    try {
      await page.waitForTimeout(CACHE_WAIT);
      await nav("/", R + `[data-name=alerts] >> text=${t}`);
      await page.click("[data-name=alerts] .row:has-text('обновлены пакеты') button[aria-label=Убрать]");
      await page.waitForSelector(`text=${t}`, { state: "detached" });
    } finally { fs.unlinkSync(f); }
    // Перезагрузились — повод другой (в песочнице — «модуль не загружен»); потом пакеты обновились снова: текст тот же, замечание должно вернуться
    await page.waitForTimeout(CACHE_WAIT);
    await nav("/", R + "[data-name=routes]");
    fs.writeFileSync(f, t + "\n");
    try {
      await page.waitForTimeout(CACHE_WAIT);
      await nav("/", R + `[data-name=alerts] >> text=${t}`);
    } finally { fs.unlinkSync(f); await page.evaluate(() => localStorage.removeItem("awg-hidden-alerts")); }
  });
  await step("обзор: испорченный список убранных замечаний (не массив) не роняет экран", async () => {
    await page.evaluate(() => localStorage.setItem("awg-hidden-alerts", "{}"));
    try {
      await nav("/", "#app:not(.reloading) [data-name=routes]");
    } finally { await page.evaluate(() => localStorage.removeItem("awg-hidden-alerts")); }
  });
  await step("обфускатор: выход клиентов — напрямую или через туннель, всем и своему", async () => {
    const R = "#app:not(.reloading) ";
    await nav("/wgobf", "[data-name=wgobf-route]");
    // На выбор — только настроенные туннели: работают exit-ноды, WARP не настроен
    await page.waitForSelector(".rchips button[data-v=direct].on");
    await page.waitForSelector(".rchips button[data-v=exits]");
    if (await page.$(".rchips button[data-v=warp]")) throw new Error("WARP не настроен, а на выбор есть");
    // Профиль WARP есть, но туннель не поднят: выход сохраняется, клиенты пока напрямую
    const fs = require("fs"), warpConf = `${sandboxRoot}/etc/wireguard/warp0.conf`;
    fs.writeFileSync(warpConf, "[Interface]\nPrivateKey = P\nAddress = 172.16.0.2/32\n");
    try {
      // Сводку обфускатора бот держит в кэше — профиль WARP появился мимо awg2
      await page.waitForTimeout(CACHE_WAIT);
      await nav("/wgobf", R + ".rchips button[data-v=warp]");
      // Туннель выхода выключен — сразу вопрос «включить?»; работают exit-ноды — «выключить их и включить WARP».
      // Здесь — «Нет»: выход сохранён, туннели как были
      await page.evaluate(() => { window.Telegram.WebApp.showConfirm = (t, cb) => { window.__log.push("confirm:" + t); cb(false); }; });
      await page.click(".rchips button[data-v=warp]");
      await toastSeen("через WARP");
      await page.waitForFunction(() => window.__log.some((l) => l.startsWith("confirm:WARP выключен — клиенты пока идут напрямую. "
        + "Сейчас работает Exit-ноды WG, а одновременно — только один туннель.")));
      await page.waitForSelector(R + ".rchips button[data-v=warp].on");
      await page.waitForSelector("text=WARP выключен — клиенты пока идут напрямую");
      await page.waitForSelector("button:has-text('Включить WARP')");
      if (!await page.locator(R + ".rchips button[data-v=exits]").count()) throw new Error("exit-ноды пропали после «Нет»");
      await page.waitForSelector("[data-name=ob1] >> text=через WARP");
      await nav("/wgobf/client/ob1", "[data-name=wgobf-status]");
      await page.waitForSelector("[data-name=wgobf-status] >> text=WARP выключен — пока напрямую");
      await nav("/", R + "[data-name=routes] .ptabs");
      await page.waitForFunction(() => /WARP выключен — пока напрямую/.test(document.querySelector("[data-name=wgobf-routes]").textContent));
      // Своему клиенту — через работающие exit-ноды: в карточке, на обзоре — «идут через Exit WG»
      await nav("/wgobf/client/ob1", R + "[data-name=wgobf-client-route] button[data-v=warp].on");
      await page.waitForSelector("[data-name=wgobf-client-route] >> text=WARP выключен — клиент пока идёт напрямую");
      await page.click("[data-name=wgobf-client-route] button[data-v=exits]");
      await toastSeen("Выход ob1: через exit-ноды");
      await page.waitForSelector(R + "[data-name=wgobf-client-route] button[data-v=exits].on");
      await page.waitForSelector("[data-name=wgobf-status] >> text=через exit-ноды");
      await shot("50-wgobf-client-route");
      await nav("/", R + "[data-name=routes] .ptabs");
      await page.waitForFunction(() => /идут через Exit WG/.test(document.querySelector("[data-name=wgobf-routes]").textContent));
      await nav("/wgobf", R + ".rchips button[data-v=warp].on");
      await page.click(".rchips button[data-v=direct]");
      await toastSeen("напрямую");
      await page.waitForSelector(R + ".rchips button[data-v=direct].on");
      await nav("/wgobf/client/ob1", R + "[data-name=wgobf-client-route] button[data-v=direct].on");
    } finally {
      fs.unlinkSync(warpConf);
      await page.evaluate(() => { window.Telegram.WebApp.showConfirm = (t, cb) => { window.__log.push("confirm:" + t); cb(true); }; });
    }
  });
  await step("обфускатор: клиент и комплект", async () => {
    await nav("/wgobf/add", "input");
    if (await page.locator("button[aria-label='Случайное имя'][title='Случайное имя']").count() !== 1) throw new Error("кнопка «🎲» без подписи");
    await page.fill("input", "kn1");
    await page.click("button:has-text('Создать')");
    await page.waitForURL(/#\/wgobf\/client\/kn1$/);
    await page.waitForSelector("text=Ссылка для Keenetic");
    await page.waitForSelector("pre >> text=[instance]");
    await page.waitForSelector("img.qr");
    await page.waitForSelector("[data-name=wgobf-status] >> text=не подключался");
    await shot("51-wgobf-client");
    await page.click("button:has-text('Всё в чат')");
    await toastSeen("в чате с ботом");
  });
  await step("обфускатор: мониторинг клиента включается и запоминается", async () => {
    await page.click(".card.item:has-text('Мониторинг')");
    await page.waitForSelector(".card.item:has-text('Мониторинг') .switch.on");
    await nav("/wgobf/client/kn1", "text=Ссылка для Keenetic");
    await page.waitForSelector(".card.item:has-text('Мониторинг') .switch.on");
  });
  await step("обфускатор: переименовать клиента — карточка под новым именем, мониторинг переехал", async () => {
    const rename = async (from, to) => {
      await nav("/wgobf/client/" + from, "text=Ссылка для Keenetic");
      await page.click("button:has-text('Переименовать')");
      await page.waitForURL(new RegExp("#/wgobf/client/" + from + "/rename$"));
      await page.fill("[data-name=wgobf-rename-input]", to);
      await page.click("[data-name=wgobf-rename-save]");
      await page.waitForURL(new RegExp("#/wgobf/client/" + to + "$"));
      await page.waitForSelector("text=Ссылка для Keenetic");
      await page.waitForSelector(".card.item:has-text('Мониторинг') .switch.on");
    };
    await rename("kn1", "kn2");
    await nav("/wgobf", "[data-name=kn2]");
    if (await page.locator("[data-name=kn1]").count()) throw new Error("старое имя осталось в списке");
    await rename("kn2", "kn1");
  });
  await step("обфускатор: ссылка установки — только для AWG Manager: браузер видит подсказку, curl скрипта не получает, архив — один раз", async () => {
    const make = async () => {
      await nav("/wgobf/client/kn1", "text=Ссылка для Keenetic");
      await page.click("button:has-text('Ссылка установки')");
      await page.waitForSelector("[data-name=install-url]");
      const url = (await page.textContent("[data-name=install-url]")).trim();
      if (!new RegExp("^https://127\\.0\\.0\\.1:" + port + "/api/install/[A-Za-z0-9_-]{32}$").test(url)) throw new Error("ссылка: " + url);
      const box = await page.textContent("[data-name=wgobf-install-link]");
      if (/curl|sudo bash/.test(box) || !box.includes("Ссылка установки Phobos")) throw new Error("карточка ссылки: " + box);
      return url;
    };
    const url = await make();
    await shot("51d-wgobf-install-link");
    const p2 = await ctx.newPage();
    await p2.goto(url);
    await p2.waitForSelector("text=Установка клиента kn1");
    if (await p2.locator("text=PrivateKey").count()) throw new Error("конфиг в браузере");
    await p2.close();
    const curl = { headers: { "User-Agent": "curl/8.5.0" } };
    let r = await ctx.request.get(url, curl);
    if (r.status() !== 404 || (await r.text()).includes("#!/bin/bash")) throw new Error("curl получил скрипт: " + r.status());
    // AWG Manager: …/package.tar.gz; предпросмотр Telegram ссылку не тратит
    r = await ctx.request.get(url + "/package.tar.gz", { headers: { "User-Agent": "TelegramBot (like TwitterBot)" } });
    if (r.status() !== 404) throw new Error("предпросмотр получил архив: " + r.status());
    r = await ctx.request.get(url + "/package.tar.gz", { headers: { "User-Agent": "Go-http-client/1.1" } });
    const tar = require("zlib").gunzipSync(await r.body()).toString("latin1");
    if (r.status() !== 200 || tar.slice(0, 8) !== "kn1.conf" || !tar.includes("[instance]") || !tar.includes("idle-timeout = ")
      || tar.includes("#!/bin/bash")) throw new Error("архив: " + r.status() + " " + tar.slice(0, 120));
    r = await ctx.request.get(url + "/package.tar.gz", { headers: { "User-Agent": "Go-http-client/1.1" } });
    if (r.status() !== 404) throw new Error("архив отдан второй раз: " + r.status());
    // Уже сработала — «Отозвать» не ошибка («HTTP 200»), а честное «уже не действует»
    await page.click("[data-name=wgobf-install-link] button:has-text('Отозвать')");
    await toastSeen("Ссылка уже не действует");
    if (await page.locator("text=HTTP 200").count()) throw new Error("ошибка HTTP 200 при отзыве");
    // Отозвать живую
    const url3 = await make();
    await page.click("[data-name=wgobf-install-link] button:has-text('Отозвать')");
    await toastSeen("Ссылка отозвана");
    r = await ctx.request.get(url3 + "/package.tar.gz", { headers: { "User-Agent": "Go-http-client/1.1" } });
    if (r.status() !== 404) throw new Error("отозванная ссылка работает");
  });
  await step("обфускатор: профили — список, IPv6 без IPv6 у сервера, max-dummy основного, профиль клиента, новый профиль", async () => {
    await nav("/wgobf", "[data-name=preset-media]");
    await page.waitForSelector("[data-name=preset-main]");
    await page.waitForSelector("[data-name=wgobf-ipv6] >> text=нет IPv6");
    if (await page.locator("[data-name=wgobf-ipv6] button").count()) throw new Error("кнопка IPv6 без IPv6 у сервера");
    await shot("52-wgobf-presets");
    await nav("/wgobf/preset/main", "[data-name=preset-dummy]");
    await page.fill("[data-name=preset-dummy]", "40");
    await page.click("button:has-text('Сохранить')");
    await toastSeen("max-dummy 40");
    await nav("/wgobf/preset/main", "[data-name=preset-dummy]");
    if (await page.inputValue("[data-name=preset-dummy]") !== "40") throw new Error("max-dummy не сохранился");
    await nav("/wgobf/client/kn1", "[data-name=wgobf-client-preset]");
    await page.click("[data-name=wgobf-client-preset] button:has-text('media')");
    await toastSeen("новый комплект готов");
    await page.waitForSelector("[data-name=wgobf-status] >> text=media");
    await page.waitForSelector("pre >> text=masking = MEDIA");
    await page.waitForSelector("pre >> text=obfuscate-bytes = 16");
    await shot("52b-wgobf-client-preset");
    await nav("/wgobf", "[data-name=kn1]");
    await page.waitForSelector("[data-name=kn1] >> text=профиль media");
    await nav("/wgobf/preset-add", "[data-name=preset-name]");
    await page.fill("[data-name=preset-name]", "stun2");
    await page.click(".seg button:has-text('STUN')");
    await page.click("button:has-text('Создать')");
    await page.waitForSelector("button:has-text('Профиль stun2')", { timeout: 60000 });
    await page.click("button:has-text('Профиль stun2')");
    await page.waitForSelector("[data-name=preset-info] >> text=ClusterM");
    await page.click("button:has-text('Удалить профиль')");
    await toastSeen("Профиль stun2 удалён");
    await nav("/wgobf", "[data-name=preset-main]");
    if (await page.locator("[data-name=preset-stun2]").count()) throw new Error("удалённый профиль в списке");
    await nav("/wgobf/client/kn1", "text=Ссылка для Keenetic");
  });
  await step("обфускатор: удалить клиента", async () => {
    await page.click("button:has-text('Удалить клиента')");
    await page.waitForURL(/#\/wgobf$/);
    await page.waitForSelector("[data-name=kn1]", { state: "detached" });
    await page.waitForSelector("[data-name=ob1]");
  });
  await step("обзор: маршруты — два окна, AWG и Phobos, листаются свайпом и вкладками", async () => {
    await nav("/", "[data-name=routes] .ptabs");
    const st = () => page.evaluate(() => {
      const tabs = [...document.querySelectorAll("[data-name=routes] .ptabs button")];
      const sl = [...document.querySelectorAll("[data-name=routes] .ptrack > *")];
      return { tabs: tabs.map((b) => b.textContent.trim()), on: tabs.findIndex((b) => b.classList.contains("on")),
        off: sl.map((x) => x.classList.contains("off")), link: document.querySelector("[data-name=routes] > header .r").textContent.trim(),
        pane: localStorage.getItem("awg-routes-pane") };
    });
    let x = await st();
    if (x.on !== 0 || x.off.join() !== "false,true" || x.link !== "туннели →") throw new Error("сначала окно AWG: " + JSON.stringify(x));
    if (!/^AWG \d+\/\d+$/.test(x.tabs[0]) || x.tabs[1] !== "Phobos 1/1") throw new Error("вкладки: " + JSON.stringify(x.tabs));
    if (!/обфускатор: 1 из 1 в сети/.test(await page.textContent(".head"))) throw new Error("нет обфускатора в подзаголовке");
    // Окно листается только вбок; щипок-масштаб страницы на нём работает (веб-панель в браузере)
    const ta = await page.evaluate(() => getComputedStyle(document.querySelector("[data-name=routes] .pager")).touchAction);
    if (!/pinch-zoom/.test(ta) || !/pan-y/.test(ta)) throw new Error("touch-action окна маршрутов: " + ta);
    // Палец влево по окну — следующее окно: Phobos
    const swipe = (dx, dy) => page.evaluate(([dx, dy]) => {
      const el = document.querySelector("[data-name=routes] .pager"), r = el.getBoundingClientRect();
      const x0 = r.left + r.width / 2, y0 = r.top + 60;
      const t = (x, y) => new Touch({ identifier: 1, target: el, clientX: x, clientY: y });
      const fire = (type, x, y) => el.dispatchEvent(new TouchEvent(type, { bubbles: true, cancelable: true,
        touches: type === "touchend" ? [] : [t(x, y)], changedTouches: [t(x, y)] }));
      fire("touchstart", x0, y0);
      for (let i = 1; i <= 5; i++) fire("touchmove", x0 + dx * i / 5, y0 + dy * i / 5);
      fire("touchend", x0 + dx, y0 + dy);
    }, [dx, dy]);
    await swipe(-30, -120);
    await page.waitForTimeout(450);
    if ((await st()).on !== 0) throw new Error("вертикальный жест перелистнул окно");
    await swipe(-140, 10);
    await page.waitForFunction(() => {
      const sl = document.querySelectorAll("[data-name=routes] .ptrack > *");
      return !sl[1].classList.contains("off") && sl[0].classList.contains("off");
    }, null, { timeout: T(3000) });
    x = await st();
    if (x.on !== 1 || x.link !== "обфускатор →" || x.pane !== "w") throw new Error("после свайпа — Phobos: " + JSON.stringify(x));
    const t = await page.textContent("[data-name=wgobf-routes]");
    if (!/1 из 1 клиента в сети/.test(t)) throw new Error("подпись окна: " + t);
    const topo = page.locator("[data-name=wgobf-routes] .topo");
    await topo.locator("text=wgobf0").waitFor();
    // Окно AWG свёрнуто — блок по высоте окна Phobos
    const hh = await page.evaluate(() => [document.querySelector("[data-name=routes] .pager").offsetHeight,
      document.querySelector("[data-name=wgobf-routes]").offsetHeight]);
    if (Math.abs(hh[0] - hh[1] - 6) > 2) throw new Error("высота блока не по окну Phobos: " + hh);
    await shot("51b-overview-wgobf");
    const vp = page.viewportSize();
    await page.setViewportSize({ width: 1366, height: 900 });
    await page.waitForTimeout(400);
    await shot("51c-overview-wgobf-pc");
    await page.setViewportSize(vp);
    await page.waitForTimeout(400);
    // За последнее окно не листается
    await swipe(-140, 0);
    await page.waitForTimeout(450);
    if ((await st()).on !== 1) throw new Error("пролистнул за последнее окно");
    // Узел внизу экрана — под нижней панелью разделов: нажатие событием, тот же обработчик
    await topo.locator(".node[data-c=ob1]").first().dispatchEvent("click");
    await page.waitForURL(/#\/wgobf\/client\/ob1$/);
    await page.waitForSelector("[data-name=wgobf-status] >> text=онлайн");
    // Обзор снова — открыто то же окно; вкладка AWG возвращает маршруты AWG
    await nav("/", "[data-name=routes] .ptabs");
    x = await st();
    if (x.on !== 1 || x.off.join() !== "true,false") throw new Error("окно не запомнилось: " + JSON.stringify(x));
    await page.click("[data-name=routes] .ptabs button:has-text('AWG')");
    await page.waitForFunction(() => !document.querySelector("[data-name=routes] .ptrack > *").classList.contains("off"), null, { timeout: T(3000) });
    await page.waitForTimeout(450);
    x = await st();
    if (x.on !== 0 || x.off.join() !== "false,true" || x.pane !== "awg" || x.link !== "туннели →") throw new Error("вкладка AWG: " + JSON.stringify(x));
    // Сенсорный экран без touch-событий (Edge) — тот же жест указателем; мышью не листается
    const pswipe = (dx, type) => page.evaluate(([dx, type]) => {
      const el = document.querySelector("[data-name=routes] .pager"), r = el.getBoundingClientRect();
      const x0 = r.left + r.width / 2, y0 = r.top + 60;
      const fire = (ev, x) => el.dispatchEvent(new PointerEvent(ev, { bubbles: true, cancelable: true, pointerId: 7, pointerType: type,
        isPrimary: true, clientX: x, clientY: y0 }));
      fire("pointerdown", x0);
      for (let i = 1; i <= 5; i++) fire("pointermove", x0 + dx * i / 5);
      fire("pointerup", x0 + dx);
    }, [dx, type]);
    await pswipe(-140, "mouse");
    await page.waitForTimeout(450);
    if ((await st()).on !== 0) throw new Error("мышь перелистнула окно");
    await pswipe(-140, "touch");
    await page.waitForFunction(() => document.querySelectorAll("[data-name=routes] .ptabs button")[1].classList.contains("on"), null, { timeout: T(3000) });
    await page.click("[data-name=routes] .ptabs button:has-text('AWG')");
    await page.waitForTimeout(450);
  });

  // ── Бот ──
  section("bot");
  await step("бот", async () => { await nav("/bot", "[data-name=bot]"); await page.waitForSelector(".sgrid"); await shot("52-bot"); });
  await step("уведомления", async () => {
    await nav("/bot", "text=Уведомления");
    await page.click("text=Уведомления");
    await page.waitForSelector("h1:has-text('Уведомления')");
    if (await page.locator(".switch.on").count() !== 12) throw new Error("ждали 11 включённых уведомлений и чистку чата");
    await page.waitForSelector(".card.item:has-text('🧹 Чистка чата') >> text=старше 25 часов");
    await page.waitForSelector(".card.item:has-text('Xray: через выход трафик не идёт и снова работает')");
    await page.waitForSelector(".card.item:has-text('Exit-нода не отвечает и снова работает')");
    await page.waitForSelector(".card.item:has-text('WARP упал или не отвечает и снова работает')");
    await page.waitForSelector(".card.item:has-text('Пятница: поддержать проект') >> text=только владельцу");
    await page.waitForSelector(".card.item:has-text('1 января в 00:01: поздравление с Новым годом') >> text=по их времени");
    await page.click(".card.item >> text=Диск заполнен");
    await page.waitForFunction(() => document.querySelectorAll(".switch.on").length === 11);
    await page.click(".card.item >> text=Чистка чата");
    await page.waitForFunction(() => document.querySelectorAll(".switch.on").length === 10);
    await nav("/bot/alerts", ".switch");
    if (await page.locator(".switch.on").count() !== 10) throw new Error("выключенное уведомление и чистка не сохранились");
    await page.click(".card.item >> text=Чистка чата");
    await page.waitForFunction(() => document.querySelectorAll(".switch.on").length === 11);
    await shot("52a-alerts");
  });
  await step("меню бота в чат", async () => {
    await page.click("#tabbar a:has-text('Ещё')");
    await page.click("#more .mg a:has-text('Меню бота')");
    await page.waitForFunction(() => window.__log.includes("close"));
  });
  await step("админы: отозвать", async () => {
    await nav("/bot/admins", "text=@helper");
    await shot("53-admins");
    await page.click("[data-uid='333']");
    await page.waitForSelector("text=Приглашённых нет");
  });
  await step("админы: приглашение", async () => {
    await page.click("button:has-text('Пригласить')");
    await page.waitForSelector(".sheet pre >> text=/t\\.me\\/toolza_test_bot\\?start=inv_/");
    await shot("54-invite");
    await page.click(".sheet button:has-text('Готово')");
    await page.waitForSelector("text=Погасить приглашения: 1");
  });
  await step("оформление: набор иконок", async () => {
    await nav("/bot/look", "text=Иконки в боте");
    await page.click("button:has-text('Набор TgAndroidIcons')");
    await toastSeen("Иконки включены");
    await page.waitForSelector(".pill >> text=включены");
    await page.click("button:has-text('Выключить')");
    await page.waitForSelector(".pill >> text=выключены");
  });
  await step("прокси", async () => {
    await nav("/bot/proxy", "input");
    await expectAlert("схема", async () => { await page.fill("input", "1.2.3.4:1080"); await page.click("button:has-text('Сохранить')"); });
    await page.click("button:has-text('Найти на сервере')");
    await page.waitForSelector(".card.empty, .item >> nth=0", { timeout: 60000 });
    await shot("55-proxy");
  });
  await step("прокси: awg2 занят — просто ошибка; «всё равно» — только когда не ответила сама проверка", async () => {
    await nav("/bot/proxy", "input");
    let rc = 75, sent = 0;
    await page.route(/api\/call$/, (r) => {
      if (!/"proxy","set"/.test(r.request().postData() || "")) return r.continue();
      sent++;
      return r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ok: false, rc,
        error: rc === 5 ? "Через socks5://***@1.2.3.4:1 Telegram не отвечает — не сохраняю" : "Идёт другая операция" }) });
    });
    const asked = () => page.evaluate(() => window.__log.filter((l) => /^confirm:.*всё равно/s.test(l)).length);
    try {
      await page.evaluate(() => { window.__sc = Telegram.WebApp.showConfirm;
        Telegram.WebApp.showConfirm = (t, cb) => { window.__log.push("confirm:" + t); cb(false); }; });
      const was = await asked();
      await page.fill("input", "socks5://u:p@1.2.3.4:1");
      await expectAlert("Идёт другая операция", () => page.click("button:has-text('Сохранить')"));
      if (await asked() !== was) throw new Error("занятый awg2 — а предложено сохранить без проверки");
      rc = 5;
      await expectAlert("не отвечает", () => page.click("button:has-text('Сохранить')"));
      if (await asked() !== was + 1 || sent !== 2) throw new Error(`вопросов ${await asked() - was}, запросов ${sent}`);
    } finally {
      await page.evaluate(() => { Telegram.WebApp.showConfirm = window.__sc; });
      await page.unroute(/api\/call$/);
    }
  });
  await step("окно Telegram не открылось (уже открыто другое, старый клиент) — вопрос и ошибка своим листом", async () => {
    await page.evaluate(() => {
      const w = Telegram.WebApp;
      window.__sc = w.showConfirm; window.__sa = w.showAlert;
      w.showConfirm = w.showAlert = () => { throw new Error("WebAppPopupOpened"); };
      window.__res = [];
      confirmTg("Перезапустить awg0?").then((v) => window.__res.push(v));
    });
    await page.click("[data-name=confirm] button:has-text('Да')");
    await page.evaluate(() => { confirmTg("Ещё раз?").then((v) => window.__res.push(v)); });
    await page.click("[data-name=confirm] button:has-text('Отмена')");
    await page.waitForFunction(() => JSON.stringify(window.__res) === "[true,false]");
    await page.evaluate(() => { fail(new Error("что-то сломалось")); });
    await page.waitForSelector(".sheet:has-text('что-то сломалось')");
    await page.click(".sheet button:has-text('Закрыть')");
    await page.evaluate(() => { Telegram.WebApp.showConfirm = window.__sc; Telegram.WebApp.showAlert = window.__sa; });
  });
  await step("бот перезапустился, а открыт уже другой экран — ввод в форме цел", async () => {
    await nav("/bot", "[data-name=bot]");
    await page.evaluate(() => { botRestarting("прежний", "Перезапуск", true, typeof stay === "function" ? stay() : null); });
    await page.evaluate(() => { location.hash = "/tunnels/cascade/add"; });
    await page.waitForSelector("h1:has-text('роброс'), #app input >> nth=0");
    await page.waitForTimeout(500);
    await page.locator("#app input").first().fill("9999");
    await toastSeen("Бот снова на связи");
    await page.waitForTimeout(800);
    if (await page.locator("#app input").first().inputValue() !== "9999") throw new Error("введённое стёрто");
  });
  await step("Mini App: сертификат на IP", async () => {
    await nav("/bot/app", "text=Сервер панели");
    await shot("56-app");
    await page.click("button:has-text('На IP')");
    await page.waitForSelector("h1:has-text('Сертификат на IP') + .jobhead .pill.ok", { timeout: 60000 });
    // Сервер Mini App перезапускается через секунду после выпуска — дальше идём, когда он снова на месте
    await page.waitForTimeout(3000);
    for (let i = 0; i < 100 && !await page.request.get(base + "icons.js").then((r) => r.ok(), () => false); i++) await page.waitForTimeout(200);
  });
  await step("все разделы — в нижней панели и «Ещё»", async () => {
    await nav("/", ".head h1");
    const labels = await page.evaluate(() => [...document.querySelectorAll("#tabbar a, #more .mg a")].map((a) => a.textContent.trim()));
    for (const t of ["Обзор", "Клиенты", "Туннели", "Сервер", "Диагностика", "Обновление", "Бэкапы", "Обфускатор", "Бот", "Тема"]) {
      if (!labels.some((l) => l.startsWith(t))) throw new Error("нет раздела " + t + ": " + labels.join(", "));
    }
  });

  // ── Стиль «Карточки»: включается в «Теме», меню в шапке, туннели и клиенты карточками ──
  section("cards");
  await step("«Карточки»: включаются в «Теме», шрифт Plex, меню в шапке вместо нижней панели", async () => {
    await nav("/", "h1");
    await page.click(".top button[aria-label='Тема']");
    await page.click(".drawer.on [data-name=skin] button:has-text('Карточки')");
    await page.waitForSelector(".drawer.on [data-name=skin] button.on:has-text('Карточки')");
    await page.click(".drawer.on button:has-text('Готово')");
    const st = await page.evaluate(() => ({ skin: document.documentElement.dataset.skin, rb: document.documentElement.style.getPropertyValue("--rb").trim(),
      font: getComputedStyle(document.body).fontFamily, tabs: getComputedStyle(document.getElementById("tabbar")).display }));
    if (st.skin !== "cards" || st.rb !== "20px" || !/IBM Plex Sans/.test(st.font) || st.tabs !== "none") throw new Error(JSON.stringify(st));
    await page.waitForFunction(() => [...document.fonts].some((f) => f.family.indexOf("IBM Plex Sans") >= 0 && f.status === "loaded"), null, { timeout: T(5000) })
      .catch(() => { throw new Error("шрифт Plex не загрузился"); });
    await page.click(".top .kburger");
    await page.waitForSelector("#more.on .kmenu a:has-text('Бэкапы')");
    if (await page.getAttribute(".top .kburger", "aria-expanded") !== "true") throw new Error("aria-expanded у меню");
    await shot("80-cards-menu");
    await page.click("#more .kmenu a:has-text('Бэкапы')");
    await page.waitForURL(/#\/backup$/);
    if (await page.locator("#more.on").count()) throw new Error("меню не закрылось");
  });
  await step("«Карточки»: туннели — вкладки, сводка, карточки, вид, скрытый адрес ноды", async () => {
    await nav("/tunnels", ".kstats");
    if (await page.locator(".ktabs button").count() !== 3 || await page.locator(".kstats > div").count() !== 4) throw new Error("вкладки/сводка");
    for (const t of ["WARP", "Xray", "tun2socks", "Exit-ноды WG"]) await page.waitForSelector(`.kcard[data-name='${t}']`);
    await page.waitForSelector(".kcard[data-name='Шифрованный DNS']");
    await shot("81-cards-tunnels");
    // Вид «Список» — без подробностей, запоминается
    await page.click(".ktools .seg button[aria-label='Список']");
    if (await page.locator(".kcard .kc-kv").count()) throw new Error("в списке — подробности");
    await nav("/tunnels", ".kstats");
    if (await page.locator(".ktools .seg button.on[aria-label='Список']").count() !== 1) throw new Error("вид не запомнился");
    await page.click(".ktools .seg button[aria-label='Сетка']");
    await page.waitForSelector(".kcard .kc-kv.g2", { state: "attached" }).catch(() => {});
    await page.click(".ktools .seg button[aria-label='Подробно']");
    // Поиск по карточкам
    await page.fill(".ktools input[type=search]", "warp");
    if (await page.locator(".klist .kcard").count() !== 1) throw new Error("поиск: " + await page.locator(".klist .kcard").count());
    await page.fill(".ktools input[type=search]", "");
    if (profile !== "none") {
      await page.waitForSelector(".kcard.on[data-tunnel=exits] .kswitch[aria-checked=true]");
      await page.click(".ktabs button[data-tab=nodes]");
      const node = page.locator(".kcard[data-name=node-n1]");
      await node.waitFor();
      if ((await node.textContent()).includes("1.2.3.4")) throw new Error("адрес ноды не скрыт");
      await node.locator(".eyeb").click();
      await node.locator("text=1.2.3.4:51820").waitFor();
      await shot("82-cards-nodes");
      await page.click(".ktabs button[data-tab=xray]");
      await page.waitForSelector(".kempty button:has-text('Установить Xray')");
      await page.click(".ktabs button[data-tab=tun]");
    }
  });
  await step("«Карточки»: клиенты — сводка, карточка с графиком, окно графика, выбор", async () => {
    await nav("/clients", ".kstats");
    if (await page.locator(".ktabs button").count() !== 4) throw new Error("вкладки фильтров");
    const first = page.locator(".klist .kcard").first();
    if (!await first.count()) { await page.waitForSelector(".kempty"); return; }
    await first.locator(".kc-ch svg path.ln").waitFor({ timeout: T(10000) });
    await page.waitForSelector(".kstats .lb >> text=За 14 дней");
    await shot("83-cards-clients");
    await first.locator(".kc-ch").click();
    await page.waitForSelector(".kchs .chart svg");
    await page.click(".kchs .kpills button:has-text('7 дн.')");
    await page.waitForSelector(".kchs .kpills button.on:has-text('7 дн.')");
    await page.waitForFunction(() => /последние 7/.test(document.querySelector(".kchs").textContent));
    await page.click(".kchs .kpills button:has-text('6 мес.')");
    await page.waitForFunction(() => /последние 6 мес/.test(document.querySelector(".kchs").textContent)
      && document.querySelectorAll(".kchs .chart .hit").length === 26);
    await shot("84-cards-chart");
    await page.keyboard.press("Escape");
    await page.click(".kline button[aria-label='Выбрать несколько']");
    await first.locator(".kc-h").click();
    await page.waitForSelector(".klist .kcard.sel");
    await page.waitForSelector(".bar button:has-text('Удалить 1')");
    await page.click(".bar button:has-text('Отмена')");
    if (await page.locator(".klist .kcard.sel").count()) throw new Error("выбор не снялся");
  });
  await step("«Карточки» в старом движке (Edge 18): туннели, клиенты, меню — без ошибок", async () => {
    const p4 = await ctx.newPage();
    const errs = [];
    p4.on("pageerror", (e) => errs.push(String(e)));
    await p4.addInitScript(() => {
      window.AWG_FORCE_NOGAP = true;
      delete Array.prototype.flat; delete Object.fromEntries; delete String.prototype.trimStart;
      [Element, Document, DocumentFragment].forEach((C) => { delete C.prototype.replaceChildren; });
      try { Object.defineProperty(document, "fonts", { get: () => undefined }); } catch (_) { /* нет — так нет */ }
    });
    await p4.goto(base + "#/tunnels", { waitUntil: "domcontentloaded" });
    await p4.waitForSelector(".kstats .lb");
    if (await p4.locator(".boot-fail").count()) throw new Error(await p4.textContent(".boot-fail"));
    if (!await p4.locator(".kcard [data-gapm], .ktabs [data-gapm]").count()) throw new Error("обход gap у flex в карточках не сработал");
    await p4.click(".ktabs button[data-tab=nodes]");
    await p4.evaluate(() => { location.hash = "#/clients"; });
    await p4.waitForSelector(".kstats .lb");
    await p4.click(".top .kburger");
    await p4.waitForSelector("#more.on .kmenu a");
    if (errs.length) throw new Error(errs.join(" | "));
    await p4.close();
  });
  if (profile !== "none") {
    await step("«Карточки»: переключатель выключает туннель (с вопросом), awg2 отвечает", async () => {
      await nav("/tunnels", ".kstats");
      await page.click(".ktabs button[data-tab=tun]");          // вкладка запоминается — прошлый шаг мог оставить другую
      // systemctl песочницы — заглушка: служба «работает» и после остановки, поэтому
      // проверяем вопрос и ответ awg2 на exits down, а не состояние после
      await page.click(".kcard[data-tunnel=exits] .kswitch");
      await toastSeen("Exit-ноды выключены", { timeout: 30000 });
      const asked = (await page.evaluate(() => window.__log)).some((l) => l.startsWith("confirm:Выключить Exit-ноды WG?"));
      if (!asked) throw new Error("не спросил");
      await page.waitForSelector(".kstats");                     // экран перерисован после действия
    });
  }

  // ── Все экраны: низ содержимого не под нижней панелью и плашкой действий, страница не шире экрана ──
  section("screens");
  if (profile === "lite") {
    await step("все экраны: ничего не уходит под нижнюю панель и плашку действий, нет прокрутки вбок", async () => {
      const routes = ("/ /add /backup /backup/restore /bot /bot/admins /bot/alerts /bot/app /bot/look /bot/proxy /bulk /client/alice "
        + "/client/alice/date /client/alice/limit /client/alice/mimicry /client/alice/note /client/alice/qr /client/alice/rename /client/alice/speed /clients "
        + "/diag /diag/dpi /diag/logs /diag/sniff /log/warp /server /server/amnezia /server/antiscan /server/create /server/endpoint /server/module "
        + "/server/vkblock /server/entries /tunnels/rudirect /tunnels/fail /diag/route /diag/route/alice "
        + "/server/params /server/proto /tunnels /tunnels/cascade /tunnels/cascade/add /tunnels/dns /tunnels/dns/manual /tunnels/exits "
        + "/tunnels/exits/add /tunnels/tun2socks /tunnels/warp /tunnels/warp/clients /tunnels/warp/endpoint /tunnels/warp/import "
        + "/tunnels/warp/key /tunnels/xray /tunnels/xray/add /tunnels/xray/clients /tunnels/xray/observatory /tunnels/xray/observatory/url /update /wgobf /wgobf/add /wgobf/client/ob1 /wgobf/preset/main /wgobf/preset/media /wgobf/preset-add").split(" ");
      const bad = [];
      // Три вида — разом, каждый в своём окне; экран готов, когда запросы к серверу
      // стихли (fetch считается в странице) и нет «Загрузка…» — без ожидания вслепую
      const frames = (p) => p.evaluate(() => new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(ok))));
      await Promise.all([["toolza", 390, 844], ["cards", 390, 844], ["toolza", 320, 640]].map(async ([skin, w, hgt]) => {
        const c = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: w, height: hgt } });
        await c.addInitScript(noGl);
        await c.route(/telegram\.org/, (r) => r.abort());
        await c.addInitScript(({ initData, theme, skin }) => {
          const noop = () => {};
          window.Telegram = { WebApp: { initData, colorScheme: theme, ready: noop, expand: noop, onEvent: noop, close: noop,
            BackButton: { show: noop, hide: noop, onClick: noop }, HapticFeedback: { notificationOccurred: noop },
            showConfirm: (t, cb) => cb(false), showAlert: noop } };
          try { localStorage.setItem("awg-look", JSON.stringify({ skin })); } catch (_) { /* без localStorage — как есть */ }
          let busy = 0, last = Date.now();
          const f = window.fetch.bind(window);
          window.fetch = (...a) => { busy++; last = Date.now(); return f(...a).finally(() => { busy--; last = Date.now(); }); };
          window.__quiet = (ms) => busy === 0 && Date.now() - last >= ms;
        }, { initData, theme, skin });
        const p = await c.newPage();
        p.on("pageerror", (e) => bad.push(`${skin} ${w} ${p.url().split("#")[1]}: ${e}`));
        for (const r of routes) {
          await p.goto(base + "#" + r, { waitUntil: "domcontentloaded" });
          await p.waitForFunction(() => { const a = document.getElementById("app");
            return a && a.childElementCount && !a.querySelector(":scope > .spin") && !a.classList.contains("reloading") && window.__quiet(250); },
          null, { timeout: T(15000), polling: 50 }).catch(() => {});
          await p.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
          await frames(p);
          const m = await p.evaluate(() => {
            const vis = (el) => { const cs = getComputedStyle(el); return cs.display !== "none" && cs.visibility !== "hidden"; };
            const pinned = (el) => { for (let x = el; x && x !== document.body; x = x.parentElement) {
              const pos = getComputedStyle(x).position; if (pos === "fixed" || pos === "sticky") return true; } return false; };
            let bottom = 0, who = "";
            document.querySelectorAll("#app *").forEach((el) => {
              if (!vis(el) || pinned(el) || el instanceof SVGElement && el.tagName !== "svg") return;
              if (el.closest("details:not([open]) > :not(summary)")) return;   // свёрнутое — не на экране
              const b = el.getBoundingClientRect();
              if (b.width > 0 && b.height > 0 && b.bottom > bottom) { bottom = b.bottom; who = el.tagName.toLowerCase() + "." + String(el.className).split(" ")[0]; }
            });
            // Нижняя панель разделов и плашка «Сбросить / Применить» стоят поверх страницы
            let top = innerHeight;
            const tb = document.getElementById("tabbar");
            if (tb && vis(tb) && tb.childElementCount) top = Math.min(top, tb.getBoundingClientRect().top);
            document.querySelectorAll("#app > .bar").forEach((b) => { if (vis(b)) top = Math.min(top, b.getBoundingClientRect().top); });
            return { over: Math.round(bottom - top), who, wide: document.documentElement.scrollWidth - document.documentElement.clientWidth };
          });
          if (m.over > 0) bad.push(`${skin} ${w} ${r}: ${m.who} под панелью на ${m.over}px`);
          if (m.wide > 0) bad.push(`${skin} ${w} ${r}: шире экрана на ${m.wide}px`);
        }
        await c.close();
      }));
      if (bad.length) throw new Error(bad.join("; "));
    });
  }

  // ── Плавность (fx.js): жесты и переходы. Мышь ведёт так же, как палец ──
  section("motion");
  const drag = async (x0, y0, x1, y1, o = {}) => {
    const n = o.steps || 12;
    await page.mouse.move(x0, y0); await page.mouse.down();
    for (let i = 1; i <= n; i++) { await page.mouse.move(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n); await page.waitForTimeout(16); }
    if (o.hold) await page.waitForTimeout(o.hold);
    if (o.mid) await o.mid();
    await page.mouse.up();
  };
  // Панель могла перерисоваться прямо в момент замера — рамки нет, берём ещё раз
  const mid = async (sel) => { let b = null;
    for (let i = 0; i < 20 && !b; i++) { b = await page.locator(sel).first().boundingBox(); if (!b) await page.waitForTimeout(50); }
    return [b.x + b.width / 2, b.y + b.height / 2, b]; };
  // Лист доехал: три замера подряд одинаковы
  const still = async (sel) => { let was = null, n = 0;
    for (let i = 0; i < 80 && n < 3; i++) { const b = JSON.stringify(await page.locator(sel).boundingBox()); n = b === was ? n + 1 : 0; was = b; await page.waitForTimeout(40); } };
  const settled = () => page.waitForFunction(() => !document.querySelector(".fxg, .fxout") && !document.getElementById("app").style.transform, null, { timeout: T(5000) });
  await step("плавность: лист тянется за пальцем, от короткого движения возвращается, от длинного закрывается", async () => {
    await nav("/", ".head h1");
    await page.evaluate(() => { const w = window.Telegram.WebApp; w.isVersionAtLeast = () => true; w.__v = [];
      w.disableVerticalSwipes = () => w.__v.push("off"); w.enableVerticalSwipes = () => w.__v.push("on"); });
    if (!await page.evaluate(() => document.documentElement.classList.contains("fx"))) throw new Error("слой плавности не включился");
    const box = "[data-name=server-info]";
    await page.click(".top .cflag");
    await page.waitForSelector(box);
    await still(box);
    const [x, , b] = await mid(box);
    // Первые 8 px жест решает, лист это или список; дальше — за пальцем один к одному
    const at = async () => (await page.locator(box).boundingBox()).y;
    let half = 0, full = 0;
    await page.mouse.move(x, b.y + 14); await page.mouse.down();
    for (let i = 1; i <= 16; i++) { await page.mouse.move(x, b.y + 14 + i * 5); await page.waitForTimeout(16); if (i === 6) half = await at(); }
    await page.waitForTimeout(160);
    full = await at();
    await page.mouse.up();
    if (Math.abs(full - half - 50) > 2 || half - b.y < 15) throw new Error(`палец прошёл 50 px, лист — ${full - half} (в начале ${half - b.y})`);
    await still(box);
    if (Math.abs((await page.locator(box).boundingBox()).y - b.y) > 1) throw new Error("после короткого движения лист не вернулся");
    await drag(x, b.y + 14, x, b.y + b.height * 0.8, { steps: 6 });
    await page.waitForSelector(box, { state: "detached", timeout: T(4000) });
    const v = await page.evaluate(() => window.Telegram.WebApp.__v.join());
    if (v !== "off,on") throw new Error("свайп Telegram на время листа: " + v);
  });
  await step("плавность: переход вглубь и назад, прежний экран не остаётся, прокрутка возвращается", async () => {
    await nav("/", ".head h1");
    await page.click("#tabbar a >> text=Клиенты");
    await page.waitForSelector(".head h1 >> text=Клиенты");
    await settled();
    if (profile === "none") return;
    await page.waitForSelector("#app:not(.reloading) [data-name=alice]");
    await page.evaluate(() => { location.hash = "/client/alice"; });
    await page.waitForFunction(() => document.querySelector(".fxg"), null, { timeout: T(3000), polling: 10 });
    await page.waitForSelector("#app:not(.reloading) .actions");
    await settled();
    // Заголовок ушёл под шапку — его имя встаёт в неё
    await page.evaluate(() => window.scrollTo(0, 400));
    await page.waitForSelector(".top.fxn .fxt >> text=alice");
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.waitForFunction(() => !document.querySelector(".top.fxn"));
    // От левого края вправо — назад; короткое движение возвращает экран на место
    await drag(8, 420, 90, 424, { hold: 160 });
    await settled();
    if (!/#\/client\/alice$/.test(page.url())) throw new Error("короткое движение увело с экрана: " + page.url());
    await drag(8, 420, 330, 430);
    await page.waitForURL(/#\/clients$/);
    await settled();
    await page.waitForSelector(".head h1 >> text=Клиенты");
  });
  await step("плавность: линзу нижней панели можно вести, отпустил — раздел открыт", async () => {
    await nav("/", ".head h1");
    await page.waitForSelector("#tabbar .lens");
    const a = await mid("#tabbar a >> nth=0"), t = await mid("#tabbar a >> nth=2");
    await drag(a[0], a[1], t[0], t[1], { hold: 160, mid: async () => {
      if (await page.locator("#tabbar a.hot").textContent() !== "Туннели") throw new Error("под линзой не «Туннели»"); } });
    await page.waitForURL(/#\/tunnels$/);
    await settled();
    await page.waitForFunction(() => !document.querySelector("#tabbar a.hot") && document.querySelectorAll("#tabbar a")[2].classList.contains("on"));
  });
  // Круг смены темы раньше рисовал скрипт — и Chromium время от времени ронял вкладку целиком
  await step("плавность: тема меняется кругом от кнопки, десять раз подряд вкладка жива", async () => {
    const p = await ctx.newPage();
    try {
      await p.goto(base + "#/", { waitUntil: "domcontentloaded" });
      await p.waitForSelector(".head h1");
      await p.click(".top button[aria-label='Тема']");
      await p.waitForSelector(".drawer.on .even3");
      if (!await p.evaluate(() => !!document.startViewTransition)) return;
      let round = 0;
      for (let i = 0; i < 10; i++) {
        const mode = i % 2 ? "light" : "dark";
        await p.click(`.drawer.on .even3 button:has-text('${i % 2 ? "Светлая" : "Тёмная"}')`);
        await p.waitForFunction((m) => document.documentElement.dataset.theme === m, mode, { timeout: T(4000) });
        await p.waitForTimeout(60 + i * 40);
        round += await p.evaluate(() => document.getAnimations().filter((a) => a.animationName === "fxround").length);
      }
      if (!round) throw new Error("круга нет: тема сменилась рывком");
    } finally { await p.close().catch(() => {}); }
  });
  await step("телефон: точка на углу флага, «Тема» листается мимо ползунков, действия сервера помещаются", async () => {
    const c = await browser.newContext({ viewport: { width: 360, height: 780 }, hasTouch: true, isMobile: true, ignoreHTTPSErrors: true });
    try {
      await c.addInitScript(noGl);
      await c.route(/telegram\.org/, (r) => r.abort());
      await c.addInitScript(({ initData, theme }) => {
        const noop = () => {};
        window.Telegram = { WebApp: { initData, colorScheme: theme, ready: noop, expand: noop, onEvent: noop, close: noop,
          BackButton: { show: noop, hide: noop, onClick: noop }, HapticFeedback: { notificationOccurred: noop },
          showConfirm: (t, cb) => cb(false), showAlert: noop } };
      }, { initData, theme });
      const p = await c.newPage(), cdp = await c.newCDPSession(p);
      const touch = (type, x, y) => cdp.send("Input.dispatchTouchEvent", { type, touchPoints: type === "touchEnd" ? [] : [{ x, y }] });
      await p.goto(base + "#/", { waitUntil: "domcontentloaded" });
      await p.waitForSelector(".top .cflag .pulse");
      for (const z of [75, 100]) {
        const d = await p.evaluate((z) => { LOOK.zoom = z; applyLook();
          const f = document.querySelector(".top .fbox").firstChild.getBoundingClientRect(), e = document.querySelector(".top .cflag .pulse").getBoundingClientRect();
          return [e.left + e.width / 2 - f.right, e.top + e.height / 2 - f.bottom]; }, z);
        if (d.some((v) => Math.abs(v) > 1.5)) throw new Error(`масштаб ${z}: точка не на углу флага, мимо на ${d}`);
      }
      await p.evaluate(() => { LOOK.zoom = 75; applyLook(true); });
      await p.click(".top button[aria-label='Тема']");
      const sel = ".drawer.on input[aria-label='Масштаб']";
      await p.waitForSelector(sel);
      await p.waitForTimeout(700);
      const swipe = async (dx, dy) => {
        const [x, y] = await p.$eval(sel, (e) => { e.scrollIntoView({ block: "center" }); const r = e.getBoundingClientRect(); return [r.left + r.width * 0.6, r.top + r.height / 2]; });
        await touch("touchStart", x, y);
        for (let i = 1; i <= 12; i++) { await touch("touchMove", x + dx * i / 12, y + dy * i / 12); await p.waitForTimeout(16); }
        await touch("touchEnd"); await p.waitForTimeout(400);
        return p.evaluate((q) => [LOOK.zoom, +document.querySelector(q).value], sel);
      };
      for (const dy of [140, -140]) { const v = await swipe(2, dy); if (v.join() !== "75,75") throw new Error("панель листали, а масштаб сменился: " + v); }
      const v = await swipe(40, 3);
      if (v[0] < 80 || v[0] !== v[1]) throw new Error("ползунок не идёт за пальцем вбок: " + v);
      await p.evaluate(() => { LOOK.zoom = 100; applyLook(true); go("/server"); });
      await p.waitForSelector(".ecard[data-name=awg0] .acts button");
      const a = await p.$eval(".ecard[data-name=awg0] .acts", (e) => e.scrollWidth - e.clientWidth);
      if (a > 0) throw new Error(`действия сервера шире карточки на ${a}px`);
      if (/(^|\s)none(\s|$)/.test(await p.innerText("#app"))) throw new Error("на экране сервера «none»");
    } finally { await c.close().catch(() => {}); }
  });
  await step("плавность: «Уменьшить движение» в системе — переходы и листы без движения", async () => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    try {
      await nav("/", ".head h1");
      const r = await page.evaluate(() => { location.hash = "/server"; return new Promise((ok) => setTimeout(() => ok(!!document.querySelector(".fxg")), 40)); });
      if (r) throw new Error("экран едет, хотя движение убрано");
      await page.waitForSelector("#app:not(.reloading) >> text=" + (profile === "none" ? "Сервер" : "Endpoint"));
      await page.click(".top .cflag");
      await page.waitForSelector("[data-name=server-info]");
      await page.waitForTimeout(30);
      if (await page.evaluate(() => document.querySelector("[data-name=server-info]").style.transform)) throw new Error("лист едет, хотя движение убрано");
      await page.keyboard.press("Escape");
      await page.waitForSelector("[data-name=server-info]", { state: "detached" });
    } finally { await page.emulateMedia({ reducedMotion: null }); }
  });
  await step("плавность: без color-mix или без самого fx.js панель работает по-прежнему", async () => {
    for (const how of ["старый движок", "файл не загрузился"]) {
      const p = await ctx.newPage(), errs = [];
      p.on("pageerror", (e) => errs.push(String(e)));
      if (how === "старый движок") await p.addInitScript(() => { const f = CSS.supports.bind(CSS); CSS.supports = (...a) => (/color-mix/.test(a.join()) ? false : f(...a)); });
      else await p.route(/\/fx\.js/, (r) => r.abort());
      await p.goto(base + "#/", { waitUntil: "domcontentloaded" });
      await p.waitForSelector(".head h1");
      if (await p.evaluate(() => document.documentElement.classList.contains("fx"))) throw new Error(how + ": слой включён");
      await p.click(".top .cflag");
      await p.waitForSelector("[data-name=server-info]");
      await p.keyboard.press("Escape");
      await p.waitForSelector("[data-name=server-info]", { state: "detached" });
      await p.click("#tabbar a >> text=Клиенты");
      await p.waitForSelector(".head h1 >> text=Клиенты");
      if (errs.length) throw new Error(how + ": " + errs.join(" | "));
      await p.close();
    }
  });

  section("newyear");
  // Новый год — по дате устройства (часы и пояс браузера подменены: Новосибирск, UTC+7 — даты
  // у края суток не совпадают с UTC сервера): 29.12–8.01 сугробы
  // на карточках, отсчёт и лёгкий снег на «Обзоре»; на всех экранах снегопад — только 31 декабря и 1 января
  await step("Новый год: сугробы и отсчёт 29.12–8.01, снегопад в новогоднюю ночь, приветствие; /api/me несёт часовой пояс", async () => {
    const bad = [];
    for (const [when, want] of [
      [new Date("2026-12-28T23:50:00+07:00"), { on: false }],
      [new Date("2026-12-29T00:10:00+07:00"), { on: true, snow: false, text: "С наступающим 2027!", left: /^дня час(а|ов)? минут[аы]?$/ }],
      [new Date("2026-12-31T23:50:00+07:00"), { on: true, snow: true, text: "С наступающим 2027!", left: /^часов минут секунд$/ }],
      [new Date("2027-01-01T00:30:00+07:00"), { on: true, snow: true, text: "С Новым 2027 годом!" }],
      [new Date("2027-01-08T23:50:00+07:00"), { on: true, snow: false, text: "С Новым 2027 годом!" }],
      [new Date("2027-01-09T00:05:00+07:00"), { on: false }]]) {
      const c = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 390, height: 844 }, timezoneId: "Asia/Novosibirsk" });
      await c.addInitScript(noGl);
      await c.clock.setFixedTime(when);
      await c.route(/telegram\.org/, (r) => r.abort());
      await c.addInitScript(({ initData, theme }) => {
        const noop = () => {};
        window.Telegram = { WebApp: { initData, colorScheme: theme, ready: noop, expand: noop, onEvent: noop, close: noop,
          BackButton: { show: noop, hide: noop, onClick: noop }, HapticFeedback: { notificationOccurred: noop },
          showConfirm: (t, cb) => cb(false), showAlert: noop } };
        try { localStorage.setItem("awg-look", JSON.stringify({ skin: "toolza" })); } catch (_) { /* как есть */ }
      }, { initData, theme });
      const p = await c.newPage();
      const me = [];
      p.on("request", (r) => { if (r.url().endsWith("/api/me")) me.push(r.postData() || ""); });
      p.on("pageerror", (e) => bad.push(`${when.toDateString()}: ${e}`));
      await p.goto(base + "#/", { waitUntil: "domcontentloaded" });
      await p.waitForSelector(".head h1");
      await p.waitForTimeout(300);
      const got = await p.evaluate(() => {
        const card = document.querySelector("#app > .ny-card"), kp = document.querySelector("#app > .kpis"), caps = [...document.querySelectorAll("#app > .ny-caps svg")];
        // Сугроб лежит ровно на верхнем крае плиток
        const kr = kp && kp.getBoundingClientRect(), cap = !!kp && caps.some((c) => { const q = c.getBoundingClientRect(); return Math.abs(q.left - kr.left) < 1.5 && Math.abs(q.top - kr.top) < 1.5 && c.querySelector("path[d]"); });
        return { on: document.documentElement.classList.contains("ny-on"),
          snow: !!document.getElementById("ny-snow"),
          text: card ? card.textContent : "", cap, caps: caps.length,
          left: [...document.querySelectorAll(".ny-row .ny-u > span")].map((x) => x.textContent).join(" "), salute: document.querySelectorAll(".ny-night").length };
      });
      const tag = when.toLocaleString("ru-RU", { timeZone: "Asia/Novosibirsk" });
      if (got.on !== want.on) bad.push(`${tag}: оформление ${JSON.stringify(got)}`);
      if (got.snow !== want.on) bad.push(`${tag}: снег на «Обзоре» ${got.snow}, ждали ${want.on}`);
      if (want.left != null && !want.left.test(got.left)) bad.push(`${tag}: отсчёт «${got.left}»`);
      if (want.on ? !got.text.includes(want.text) || !got.text.includes("Спасибо, что ты с Тулзой") : got.text) bad.push(`${tag}: приветствие «${got.text}»`);
      if (want.on !== got.cap || (!want.on && got.caps)) bad.push(`${tag}: снег на карточках ${got.cap}, сугробов ${got.caps}`);
      // Салют сам — только в новом году и один раз на год
      if (want.on) {
        const auto = /С Новым/.test(want.text), sal = () => p.waitForSelector(".ny-night", { state: "attached", timeout: T(auto ? 4000 : 900) }).then(() => true, () => false);
        if (await sal() !== auto) bad.push(`${tag}: салют сам — ${!auto}`);
        if (auto) {
          await p.waitForTimeout(400); await p.mouse.click(200, 5);       // касание гасит
          await p.waitForSelector(".ny-night", { state: "detached", timeout: T(6000) }).catch(() => bad.push(`${tag}: салют не погас от касания`));
          await p.reload({ waitUntil: "domcontentloaded" }); await p.waitForSelector("#app > .ny-card"); await p.waitForTimeout(1200);
          if (await p.$(".ny-night")) bad.push(`${tag}: салют повторился после перезагрузки`);
        }
        // Кнопка «Салют»: до полуночи 1 января не нажимается, дальше — до 8 января
        const dis = await p.isDisabled(".ny-card .ny-go");
        if (dis === auto) bad.push(`${tag}: кнопка «Салют» ${dis ? "не " : ""}нажимается`);
        await p.click(".ny-card .ny-go", { force: true });
        const fired = await p.waitForSelector(".ny-night.on", { timeout: T(auto ? 3000 : 700) }).then(() => true, () => false);
        if (fired !== auto) bad.push(`${tag}: салют по кнопке — ${fired}`);
        if (fired) await p.waitForSelector(".ny-night", { state: "detached", timeout: T(20000) }).catch(() => bad.push(`${tag}: салют не закончился`));
      }
      // Обычный день праздников: снег только на «Обзоре», на других экранах — сугробы без снегопада
      if (want.on && !want.snow) {
        await p.evaluate(() => { location.hash = "/server"; });
        await p.waitForSelector("text=Endpoint");
        await p.waitForFunction(() => !document.getElementById("ny-snow"), null, { timeout: T(4000) }).catch(() => bad.push(`${tag}: снег идёт на «Сервере»`));
      }
      if (!me.some((b) => b.includes('"tz":"Asia/Novosibirsk"'))) bad.push(`${tag}: /api/me без часового пояса: ${me.join(" | ")}`);
      // Снегопад не мешает нажатиям: «Проверить» нажимается сквозь снег
      if (want.snow) {
        await p.click("button:has-text('Проверить')");
        await p.waitForURL(/#\/diag$/).catch(() => bad.push(`${tag}: сквозь снег кнопка не нажалась`));
        await p.evaluate(() => { location.hash = "/server"; });
        await p.waitForSelector("text=Endpoint");
        if (!await p.evaluate(() => document.querySelectorAll("#ny-snow").length === 1 && document.querySelectorAll("#app > .ny-caps").length === 1)) bad.push(`${tag}: при переходе снег или сугробы задвоились`);
      }
      await c.close();
    }
    // Тумблер в «Теме»: 30 декабря выключил — украшений нет и после перезагрузки; 2 декабря
    // включил заранее — украшения уже сейчас; выбор — до 9 января, потом снова само
    const tgl = async (when, want) => {
      const c = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 390, height: 844 } });
      await c.addInitScript(noGl);
      await c.clock.setFixedTime(when);
      await c.route(/telegram\.org/, (r) => r.abort());
      await c.addInitScript(({ initData, theme }) => {
        const noop = () => {};
        window.Telegram = { WebApp: { initData, colorScheme: theme, ready: noop, expand: noop, onEvent: noop, close: noop,
          BackButton: { show: noop, hide: noop, onClick: noop }, HapticFeedback: { notificationOccurred: noop },
          showConfirm: (t, cb) => cb(false), showAlert: noop } };
        try { if (!localStorage.getItem("awg-look")) localStorage.setItem("awg-look", JSON.stringify({ skin: "toolza" })); } catch (_) { /* как есть */ }
      }, { initData, theme });
      const p = await c.newPage();
      p.on("pageerror", (e) => bad.push(`тумблер: ${e}`));
      await p.goto(base + "#/", { waitUntil: "domcontentloaded" });
      await p.waitForSelector(".head h1");
      const state = () => p.evaluate(() => ({ on: document.documentElement.classList.contains("ny-on"),
        card: !!document.querySelector("#app > .ny-card") }));
      const s0 = await state();
      await p.click(".top button[aria-label='Тема']");
      await p.waitForSelector(".drawer.on .tg[aria-label='Новогоднее настроение']");
      const sw0 = await p.getAttribute(".drawer.on .tg[aria-label='Новогоднее настроение']", "aria-checked");
      await p.click(".drawer.on .tg[aria-label='Новогоднее настроение']");
      await p.waitForSelector(`.drawer.on .tg[aria-label='Новогоднее настроение'][aria-checked=${want}]`);
      // «Обзор» перерисовывается с запросами к серверу — приветствие появится (или уйдёт) следом
      await p.waitForFunction((w) => document.documentElement.classList.contains("ny-on") === w
        && !!document.querySelector("#app > .ny-card") === w, want, { timeout: T(10000) }).catch(() => {});
      const s1 = await state();
      await p.reload({ waitUntil: "domcontentloaded" }); await p.waitForSelector(".head h1"); await p.waitForTimeout(300);
      const s2 = await state();
      const until = await p.evaluate(() => (JSON.parse(localStorage.getItem("awg-look") || "{}").ny || {}).until);
      await c.close();
      return { s0, sw0, s1, s2, until };
    };
    const off = await tgl(new Date("2026-12-30T12:00:00"), false);
    if (!off.s0.on || off.sw0 !== "true" || off.s1.on || off.s1.card || off.s2.on || off.s2.card
      || off.until !== new Date(2027, 0, 9).getTime()) bad.push("тумблер выкл 30.12: " + JSON.stringify(off));
    const on = await tgl(new Date("2026-12-02T12:00:00"), true);
    if (on.s0.on || on.sw0 !== "false" || !on.s1.on || !on.s1.card || !on.s2.on || !on.s2.card)
      bad.push("тумблер вкл 2.12: " + JSON.stringify(on));
    // «Меньше движения»: сугробы и отсчёт — на месте, холстов и кнопки «Салют» нет
    {
      const c = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 390, height: 844 }, reducedMotion: "reduce", timezoneId: "Asia/Novosibirsk" });
      await c.addInitScript(noGl); await c.clock.setFixedTime(new Date("2026-12-31T20:00:00+07:00")); await c.route(/telegram\.org/, (r) => r.abort());
      await c.addInitScript(({ initData, theme }) => { const noop = () => {};
        window.Telegram = { WebApp: { initData, colorScheme: theme, ready: noop, expand: noop, onEvent: noop, close: noop,
          BackButton: { show: noop, hide: noop, onClick: noop }, HapticFeedback: { notificationOccurred: noop }, showConfirm: (t, cb) => cb(false), showAlert: noop } }; }, { initData, theme });
      const p = await c.newPage(); p.on("pageerror", (e) => bad.push(`меньше движения: ${e}`));
      await p.goto(base + "#/", { waitUntil: "domcontentloaded" }); await p.waitForSelector("#app > .ny-card"); await p.waitForTimeout(400);
      const q = await p.evaluate(() => ({ caps: document.querySelectorAll(".ny-caps svg").length > 0, fest: document.querySelectorAll(".fest").length, go: document.querySelector(".ny-go").offsetWidth }));
      if (!q.caps || q.fest || q.go) bad.push("меньше движения: " + JSON.stringify(q));
      await c.close();
    }
    if (bad.length) throw new Error(bad.join("; "));
  });

  const log = await page.evaluate(() => window.__log);
  say("ALERTS", JSON.stringify(log.filter((l) => l.startsWith("alert:"))));
  say("ERRORS", JSON.stringify(errors));
  await browser.close();
})();
