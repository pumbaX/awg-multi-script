// Плавность панели: движение на пружинах, жесты, стекло у навигации. Слой поверх app.js: его
// функции (show, sheetOpen, toast, drawNav…) обёрнуты здесь, стили — под классом fx на <html>.
// Файл не загрузился или движок не умеет нужного — класса нет, панель работает по-прежнему.
"use strict";
(() => {
  const H = document.documentElement;
  // Стекло — на color-mix: без него листы и нижняя панель остались бы прозрачными
  if (!FLEX_GAP || !window.CSS || !CSS.supports || !CSS.supports("color", "color-mix(in srgb, red 50%, blue)")
    || !Element.prototype.animate || !window.matchMedia) return;
  H.classList.add("fx");
  const RM = matchMedia("(prefers-reduced-motion: reduce)"), calm = () => RM.matches;
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v)), now = () => performance.now();
  // Не window.inner*: на телефоне они растут, когда экран выезжает вбок
  // Всё считается в точках самой панели: при масштабе 75 % их на экране больше, чем экранных
  const vw = () => H.offsetWidth, vh = () => H.clientHeight * H.offsetWidth / H.clientWidth;
  const scrY = () => window.scrollY / zoomK(), toY = (y) => window.scrollTo(0, y * zoomK());
  const rc = (el) => { const q = el.getBoundingClientRect(), k = zoomRect(); return { left: q.left / k, top: q.top / k, right: q.right / k, bottom: q.bottom / k, width: q.width / k, height: q.height / k }; };
  const wide = () => document.body.classList.contains("rail-on");
  const tick = () => { const f = tg && tg.HapticFeedback; if (f && f.selectionChanged) f.selectionChanged(); };

  // ── Пружина: затухание и отклик. Цель меняется на лету — скорость сохраняется ──
  const live = new Set();
  let raf = 0, last = 0;
  function frame(t) {
    const dt = Math.min(0.034, (t - last) / 1000 || 0.016); last = t;
    for (const s of [...live]) s.step(dt);
    raf = live.size ? requestAnimationFrame(frame) : 0;
  }
  function spring(v0, paint) {
    const s = { v: v0, to: v0, vel: 0, d: 1, r: 0.36, end: null,
      set(v) { live.delete(s); s.v = s.to = v; s.vel = 0; paint(v); },
      stop() { live.delete(s); s.end = null; },
      go(to, o = {}) {
        s.to = to; s.d = o.d || 1; s.r = o.r || 0.36; s.end = o.end || null;
        if (o.vel != null) s.vel = o.vel;
        if (calm()) { const e = s.end; s.set(to); if (e) e(); return; }
        if (!live.has(s)) live.add(s);
        if (!raf) { last = now(); raf = requestAnimationFrame(frame); }
      },
      step(dt) {
        const w = 2 * Math.PI / s.r, n = Math.max(1, Math.ceil(dt / 0.004)), k = dt / n;
        for (let i = 0; i < n; i++) { s.vel += (-w * w * (s.v - s.to) - 2 * s.d * w * s.vel) * k; s.v += s.vel * k; }
        const eps = s.eps || 0.3;
        if (Math.abs(s.v - s.to) < eps && Math.abs(s.vel) < eps * 12) {
          live.delete(s); s.v = s.to; s.vel = 0; paint(s.v);
          const e = s.end; s.end = null; if (e) e();
        } else paint(s.v);
      } };
    return s;
  }
  // Куда докатится брошенное и насколько туго тянется за край
  const project = (v, d = 0.998) => v / 1000 * d / (1 - d);
  const rubber = (x, dim) => x * dim * 0.55 / (dim + 0.55 * Math.abs(x));

  // ── Палец или мышь: жест наш, только если o.want согласился после первых 8 px ──
  const swallow = () => {
    const stop = (e) => { e.stopPropagation(); e.preventDefault(); };
    window.addEventListener("click", stop, true); setTimeout(() => window.removeEventListener("click", stop, true), 60);
  };
  function pan(el, o) {
    let p = null;
    const down = (x, y, t) => { p = { x, y, t, mine: false, hist: [[now(), x, y]] }; if (o.down) o.down(x, y, t); };
    const move = (x, y, ev) => {
      if (!p) return;
      if (!p.mine) {
        const dx = x - p.x, dy = y - p.y;
        if (Math.hypot(dx, dy) < 8) return;
        if (!o.want(dx, dy, p)) { p = null; if (o.drop) o.drop(); return; }
        p.mine = true; document.body.style.userSelect = document.body.style.webkitUserSelect = "none"; getSelection().removeAllRanges(); p.x0 = p.x; p.y0 = p.y; p.x = x; p.y = y; o.start(p);
      }
      if (ev.cancelable) ev.preventDefault();
      p.hist.push([now(), x, y]);
      while (p.hist.length > 2 && now() - p.hist[0][0] > 90) p.hist.shift();
      o.move(x - p.x, y - p.y, x, y);
    };
    const up = () => {
      const q = p; p = null;
      if (!q) return;
      if (q.mine) document.body.style.userSelect = document.body.style.webkitUserSelect = "";
      if (!q.mine) { if (o.drop) o.drop(); return; }
      const a = q.hist[0], b = q.hist[q.hist.length - 1], dt = Math.max(8, now() - a[0]) / 1000;
      swallow(); o.end((b[1] - a[1]) / dt, (b[2] - a[2]) / dt);
    };
    el.addEventListener("touchstart", (e) => { if (e.touches.length === 1) down(e.touches[0].clientX / zoomK(), e.touches[0].clientY / zoomK(), e.target); else up(); }, { passive: true });
    el.addEventListener("touchmove", (e) => { if (e.touches.length === 1) move(e.touches[0].clientX / zoomK(), e.touches[0].clientY / zoomK(), e); }, { passive: false });
    el.addEventListener("touchend", up); el.addEventListener("touchcancel", up);
    el.addEventListener("pointerdown", (e) => {
      if (e.pointerType !== "mouse" || e.button) return;
      down(e.clientX / zoomK(), e.clientY / zoomK(), e.target);
      const mv = (ev) => move(ev.clientX / zoomK(), ev.clientY / zoomK(), ev);
      const end = () => { window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", end); up(); };
      window.addEventListener("pointermove", mv); window.addEventListener("pointerup", end);
    });
  }
  // Откуда нажали — оттуда растут окна и расходится смена темы
  let tap = [vw() / 2, vh() / 2];
  document.addEventListener("pointerdown", (e) => { tap = [e.clientX / zoomK(), e.clientY / zoomK()]; }, true);
  document.addEventListener("touchstart", () => {}, { passive: true });      // iOS: без слушателя :active молчит
  const FIELD = "input, textarea, select, .lsvg";
  // Внутри ещё есть что прокрутить вверх — жест вниз принадлежит списку, а не листу
  const scrolled = (t, top) => { for (let e = t; e && e !== top.parentNode; e = e.parentNode) if (e.scrollTop > 0) return true; return false; };

  // То же вниз: есть прокрутка у самого листа или у списка в нём — палец листает, а не тянет лист
  const canDown = (t, top) => { for (let e = t; e && e !== top.parentNode; e = e.parentNode) if (e.scrollHeight - e.clientHeight > 1 && /auto|scroll/.test(getComputedStyle(e).overflowY)) return true; return false; };

  // Telegram сворачивает панель смахиванием вниз. Пока открыт лист или «Тема», этот жест — их
  const vswipe = () => {
    if (!tg || !tg.disableVerticalSwipes || !tg.isVersionAtLeast || !tg.isVersionAtLeast("7.7")) return;
    const own = !!document.querySelector(".sheet-bg, .drawer.on");
    if (own !== vswipe.own) { vswipe.own = own; tg[own ? "disableVerticalSwipes" : "enableVerticalSwipes"](); }
  };

  // ── Листы: выезжают пружиной, тянутся за палец, смахиваются ──
  const _sheet = sheetOpen;
  window.sheetOpen = function (box, onClose) {
    const close0 = _sheet(box, onClose), bg = box.parentNode;
    vswipe();
    let gone = false, h = 0;
    const pop = () => box.classList.contains("pop"), mid = () => wide() || pop();
    const y = spring(0, (v) => {
      if (mid()) {
        const k = clamp(1 - v / 100, 0, 1);
        box.style.opacity = k; box.style.transform = k === 1 ? "" : `scale(${0.9 + 0.1 * k})`; bg.style.setProperty("--k", k);
        return;
      }
      box.style.transform = v > 0 ? `translateY(${v}px)` : "";
      box.style.setProperty("--over", (v < 0 ? -v : 0) + "px");
      bg.style.setProperty("--k", clamp(1 - v / (h || 1), 0, 1));
    });
    // serverInfo ставит место окна сразу после открытия — старт в следующей микрозадаче
    box.style.opacity = "0";
    Promise.resolve().then(() => {
      if (gone) return;
      h = box.offsetHeight; box.style.opacity = "";
      if (mid()) {
        const r = rc(box);
        box.style.transformOrigin = pop() ? `${tap[0] - r.left}px ${tap[1] - r.top}px` : "50% 50%";
        y.set(100);
      } else y.set(h);
      y.go(0, { r: mid() ? 0.3 : 0.42 });
    });
    const shut = (nav, vel) => {
      if (gone) return;
      gone = true;
      const top = box.scrollTop;
      close0(nav);                             // выбор уже сделан — картинка доезжает сама
      vswipe();
      bg.className = bg.className.replace("sheet-bg", "fxout"); bg.close = () => bg.remove();
      document.body.append(bg); box.scrollTop = top; box.setAttribute("aria-hidden", "true");
      y.go(mid() ? 100 : h + 10, { r: mid() ? 0.22 : 0.34, vel: vel || y.vel, end: () => bg.remove() });
    };
    bg.close = shut;
    bg.addEventListener("click", (e) => { if (e.target === bg) { e.stopImmediatePropagation(); shut(); } }, true);
    let y0 = 0;
    pan(box, {
      want: (dx, dy, p) => !mid() && Math.abs(dy) > Math.abs(dx) && !p.t.closest(FIELD)
        && (p.y - rc(box).top < 40 || (dy > 0 ? !scrolled(p.t, box) : !canDown(p.t, box))),
      start: () => { y.stop(); y0 = y.v; box.classList.add("held"); },
      move: (_, d) => { const v = y0 + d; y.set(v < 0 ? rubber(v, h) : v); },
      end: (_, v) => {
        box.classList.remove("held");
        if (y.v + project(v) > h * 0.55) shut(false, Math.max(v, 0)); else y.go(0, { vel: v, d: Math.abs(v) > 300 ? 0.8 : 1, r: 0.36 });
      } });
    return (nav) => shut(nav);
  };

  // ── «Тема» и карточка клиента на ПК: тот же язык; app.js лишь вешает .on ──
  function drawer(el, dismiss) {
    let shown = el.classList.contains("on"), side = false, size = 0, v0 = null, y0 = 0;
    const measure = () => { side = H.clientWidth > 720; size = (side ? el.offsetWidth : el.offsetHeight) + 12; };
    const s = spring(0, (v) => {
      const t = Math.abs(v) < 0.4 ? "none" : side ? `translateX(${v}px)` : `translateY(${v}px)`;
      el.style.transform = t; scrim.style.opacity = moreEl.classList.contains("on") ? "" : clamp(1 - v / size, 0, 1);
    });
    new MutationObserver(() => {
      const want = el.classList.contains("on");
      if (want === shown) return;
      shown = want; vswipe();
      const mid = el.classList.contains("fxm");
      el.classList.add("fxm"); measure(); scrim.style.transition = "none";
      const done = () => { if (!shown) el.classList.remove("fxm"); else el.style.transform = "none"; scrim.style.opacity = scrim.style.transition = ""; };
      if (want && !mid) s.set(size);
      s.go(want ? 0 : size, { r: want ? 0.42 : 0.34, vel: v0 != null ? v0 : s.vel, end: done });
      v0 = null;
    }).observe(el, { attributes: true, attributeFilter: ["class"] });
    pan(el, {
      want: (dx, dy, p) => {
        measure();
        const head = !!p.t.closest("header");
        if (p.t.closest(FIELD)) return false;
        return side ? head && Math.abs(dx) > Math.abs(dy) : Math.abs(dy) > Math.abs(dx) && (head || (dy > 0 && !scrolled(p.t, el)));
      },
      start: () => { s.stop(); y0 = s.v; el.classList.add("held", "fxm"); scrim.style.transition = "none"; },
      move: (dx, dy) => { const v = y0 + (side ? dx : dy); s.set(v < 0 ? rubber(v, size) : v); },
      end: (vx, vy) => {
        const v = side ? vx : vy;
        el.classList.remove("held");
        if (s.v + project(v) > size * 0.5) { v0 = Math.max(v, 0); dismiss(); }
        else s.go(0, { vel: v, d: Math.abs(v) > 300 ? 0.8 : 1, end: () => { el.style.transform = "none"; scrim.style.opacity = scrim.style.transition = ""; } });
      } });
  }
  drawer(tpanel, () => closeLook());
  drawer(drawerEl, () => go("/clients"));

  // ── Нижняя панель: линзу можно взять и вести ──
  const lens = h("i", { class: "lens", "aria-hidden": "true" });
  let held = false, hot = -1, lw = 0;
  const lx = spring(0, (v) => { lens.style.transform = `translateX(${v}px)`; });
  const tabs = () => [...tabEl.querySelectorAll("a")];
  const tabX = (a) => a.offsetLeft;
  function drawLens() {
    if (tabEl.style.display === "none" || !tabEl.firstChild) { lens.remove(); return; }
    const list = tabs(), i = moreEl.classList.contains("on") ? list.length - 1 : list.findIndex((a) => a.classList.contains("on")), a = list[i];
    const fresh = !lens.isConnected;
    if (lens.parentNode !== tabEl || tabEl.firstChild !== lens) tabEl.prepend(lens);
    if (!a) { lens.style.opacity = "0"; return; }
    if (held) return;
    const was = lens.style.opacity === "0" || !lw;
    lw = a.offsetWidth; lens.style.width = lw + "px"; lens.style.opacity = "1";
    if (fresh && was) lx.set(tabX(a)); else lx.go(tabX(a), { r: 0.38, d: 0.86 });
  }
  const _nav = drawNav;
  window.drawNav = function () { _nav(); drawLens(); };
  new MutationObserver(drawLens).observe(moreEl, { attributes: true, attributeFilter: ["class"] });
  let off = null, px = 0;
  const follow = () => {
    const max = tabEl.clientWidth - lw - 5, x = px + off.v;
    lx.set(x < 5 ? 5 + rubber(x - 5, lw) : x > max ? max + rubber(x - max, lw) : x);
    const list = tabs(), c = lx.v + lw / 2;
    const i = list.reduce((b, a, k) => (Math.abs(tabX(a) + lw / 2 - c) < Math.abs(tabX(list[b]) + lw / 2 - c) ? k : b), 0);
    if (i !== hot) { if (hot >= 0) tick(); hot = i; list.forEach((a, k) => a.classList.toggle("hot", k === i)); }
  };
  tabEl.addEventListener("dragstart", (e) => e.preventDefault());
  const scaleOf = (el) => rc(el).width / (el.offsetWidth || 1) || 1;
  pan(tabEl, {
    want: (dx, dy) => Math.abs(dx) > Math.abs(dy) && lens.isConnected && lens.style.opacity !== "0",
    start: (p) => {
      const r = rc(tabEl), k = scaleOf(tabEl);
      held = true; hot = -1; px = (p.x - r.left) / k;
      const grab = px >= lx.v && px <= lx.v + lw;
      off = spring(lx.v - px, () => { if (held) follow(); });
      if (!grab) off.go(-lw / 2, { r: 0.3 });
      tabEl.classList.add("held");
    },
    move: (_, __, x) => { const r = rc(tabEl); px = (x - r.left) / scaleOf(tabEl); follow(); },
    end: (vx) => {
      held = false; off.stop(); tabEl.classList.remove("held");
      const list = tabs(), c = lx.v + lw / 2 + clamp(project(vx, 0.99), -lw, lw);
      const i = list.reduce((b, a, k) => (Math.abs(tabX(a) + lw / 2 - c) < Math.abs(tabX(list[b]) + lw / 2 - c) ? k : b), 0);
      list.forEach((a) => a.classList.remove("hot"));
      lx.go(tabX(list[i]), { vel: vx, d: 0.8, r: 0.36 });
      if (i === list.length - 1) { if (!moreEl.classList.contains("on")) toggleMore(); }
      else if (!list[i].classList.contains("on") || moreEl.classList.contains("on")) { closeMore(); go(TABS[i][0]); }
    } });

  // ── Шапка: уехавший заголовок экрана встаёт на место названия ──
  let ghostTop = 0;
  const ttl = h("span", { class: "fxt", "aria-hidden": "true" });
  function headSync() {
    const y = scrY(), h1 = root.querySelector("h1"), hb = rc(topEl).bottom;
    topEl.classList.toggle("fxs", y > 6 || ghostTop > 6);
    const past = !!h1 && rc(h1).bottom < hb - 4 && y > 6;
    if (past && ttl.textContent !== h1.textContent) ttl.textContent = h1.textContent;
    topEl.classList.toggle("fxn", past);
  }
  let hr = 0;
  const headSoon = () => { if (!hr) hr = requestAnimationFrame(() => { hr = 0; headSync(); }); };
  window.addEventListener("scroll", headSoon, { passive: true });
  const _top = drawTop;
  window.drawTop = function () {
    _top();
    const b = topEl.querySelector(".lock, .kbrand"); if (!b) return;
    const img = b.querySelector("img"), left = img && img.offsetWidth ? img.offsetWidth + 10 : 0, g = b.nextElementSibling;
    ttl.style.left = left + "px";
    ttl.style.maxWidth = Math.max(60, b.offsetWidth - left + (g && g.classList.contains("grow") ? g.offsetWidth - 8 : 0)) + "px";
    b.append(ttl); headSync();
  };

  // ── Свет состояния ──
  function light() {
    const d = S.status || {}, s = d.server || {}, t = d.tunnels || {}, c = d.components || {};
    H.dataset.st = !S.status ? "" : s.exists && !s.up ? "bad" : t.xray_fail || c.kernel_gap || (c.reboot && !alertHidden(c.reboot)) ? "warn" : "";
  }
  const _status = setStatus;
  window.setStatus = function (d, gen) { _status(d, gen); light(); };

  // ── Смена экрана: глубже — вправо, назад — туда, откуда пришёл; разделы — мягкая подмена ──
  const seenY = new Map(), trail = [];
  setTimeout(() => { if (!trail.length) note(curPath()); });
  const depth = (p) => (NAV.some(([q]) => q === p) ? 0 : /^\/(add|bulk|account)/.test(p) || /^\/client\/[^/]+$/.test(p) ? 1 : p.split("/").length - 1);
  let cut = null, swipe = null, uaBack = false;
  // Браузер сам показал переход «назад» своим жестом — второй раз экран не едет
  window.addEventListener("popstate", (e) => { uaBack = !!e.hasUAVisualTransition; if (uaBack) setTimeout(() => { uaBack = false; }, 100); });
  const solid = (el, top) => { el.classList.add("fxr", "fxsolid"); el.style.setProperty("--gy", top + "px"); };
  const plain = () => { root.classList.remove("fxr", "fxsolid"); root.style.transform = root.style.zIndex = root.style.opacity = ""; root.style.removeProperty("--gy"); };
  // Прежний экран — настоящими узлами, на том же месте, где был
  function ghost(nodes, scroll) {
    const g = h("div", { class: "fxg", "aria-hidden": "true" }), m = h("main", { id: "app", class: "fxr" }, nodes);
    const cs = getComputedStyle(root);
    m.style.cssText = `width:${root.offsetWidth}px;max-width:none;margin:${root.offsetTop}px 0 0 ${root.offsetLeft}px;min-height:calc(100vh / var(--z, 1));top:${-scroll}px;padding:${cs.padding}`;
    g.m = m; g.append(m); document.body.append(g);
    return g;
  }
  const _show = show;
  window.show = function (path, target, my) {
    const from = target.dataset.path;
    if (target !== root || !from || from === path || calm() || uaBack) { const p = _show(path, target, my); if (target === root) { note(path); headSoon(); } return p; }
    if (cut) cut();
    const sy = scrY(), old = [...root.childNodes], a = depth(from), b = depth(path);
    const kind = swipe ? "pop" : wide() || a === b ? "fade" : b > a ? "push" : "pop";
    seenY.set(from, sy); ghostTop = sy;
    const sw = swipe; swipe = null;
    if (sw) sw.g.remove();
    const p = _show(path, target, my);
    note(path);
    if (kind === "pop" && seenY.has(path)) toY(seenY.get(path));
    const g = ghost(old, sy), W = vw(), dim = h("div", { class: "fxdim" });
    const end = () => { cut = null; s.stop(); g.remove(); plain(); ghostTop = 0; headSync(); };
    const s = spring(sw ? clamp(sw.x / W, 0, 1) : 0, (k) => {
      if (kind === "fade") { root.style.opacity = clamp(k * 1.15 - 0.15, 0, 1); g.m.style.opacity = clamp(1 - k * 1.9, 0, 1); return; }
      const push = kind === "push", up = push ? root : g.m, dn = push ? g.m : root;
      up.style.transform = `translateX(${(push ? 1 - k : k) * W}px)`;
      dn.style.transform = `translateX(${-0.28 * (push ? k : 1 - k) * W}px)`;
      dim.style.opacity = 0.22 * (push ? k : 1 - k);
    });
    s.eps = 0.002; cut = end;
    if (kind === "push") { g.append(dim); g.style.zIndex = 1; solid(root, -root.offsetTop); root.style.zIndex = 2; }
    if (kind === "pop") { g.prepend(dim); g.style.zIndex = 3; solid(g.m, sy - root.offsetTop); root.classList.add("fxr"); }
    if (kind === "fade") g.style.zIndex = 0;
    s.set(s.v); s.go(1, { r: kind === "fade" ? 0.3 : 0.4, vel: sw ? Math.max(0, sw.v / W) : 0, end });
    headSync();
    return p;
  };
  function note(path) { const i = trail.lastIndexOf(path); if (i >= 0) trail.length = i + 1; else trail.push(path); if (depth(path) === 0) trail.splice(0, trail.length, path === "/" ? "/" : "/", ...(path === "/" ? [] : [path])); }

  // Таблица или журнал под пальцем прокручены вбок — движение вправо листает их обратно
  const shifted = (t) => { for (let e = t; e && e !== root; e = e.parentNode) if (e.scrollLeft > 0) return true; return false; };
  // От левого края вправо — назад; прежний экран виден под пальцем. Только в Telegram:
  // у браузера этот жест свой
  let ed = null;
  pan(document, {
    want: (dx, dy, p) => {
      const prev = trail[trail.length - 2];
      return !!tg && p.x < 34 && dx > 0 && Math.abs(dx) > Math.abs(dy) * 1.2 && !wide() && !calm() && !!prev && SNAP.has(prev)
        && curPath() !== "/" && !document.querySelector(".sheet-bg") && !scrim.classList.contains("on") && !p.t.closest(FIELD + ", .plotw") && !shifted(p.t);
    },
    start: () => {
      if (cut) cut();
      const prev = trail[trail.length - 2], y = seenY.get(prev) || 0, g = ghost(SNAP.get(prev), y), dim = h("div", { class: "fxdim" });
      g.append(dim); g.style.zIndex = 1; solid(root, scrY() - root.offsetTop); root.style.zIndex = 2; ghostTop = Math.max(scrY(), y); headSync();
      const W = vw();
      ed = { g, s: spring(0, (x) => { root.style.transform = `translateX(${x}px)`; g.m.style.transform = `translateX(${-0.28 * (W - x)}px)`; dim.style.opacity = 0.22 * (1 - x / W); }) };
      ed.s.set(0);
    },
    move: (dx) => ed.s.set(dx < 0 ? rubber(dx, vw()) : dx),
    end: (vx) => {
      const e = ed; ed = null;
      if (e.s.v + project(vx, 0.99) > vw() * 0.45) {
        const my = swipe = { x: e.s.v, v: vx, g: e.g }; tick(); back();
        // Возвращаться оказалось некуда — экран встаёт на место, а не остаётся сдвинутым
        setTimeout(() => { if (swipe === my) { swipe = null; my.g.remove(); plain(); ghostTop = 0; headSync(); } }, 800);
        return;
      }
      cut = () => { cut = null; e.s.stop(); e.g.remove(); plain(); ghostTop = 0; headSync(); };
      e.s.go(0, { vel: vx, r: 0.34, end: cut });
    } });

  // ── Появление: вместо «Загрузка…» блоки поднимаются друг за другом ──
  const rise = (els, dy = 12) => { if (!calm()) [...els].slice(0, 9).forEach((el, i) => el.animate && el.animate(
    [{ opacity: 0, transform: `translateY(${dy}px)` }, { opacity: 1, transform: "none" }],
    { duration: 460, delay: i * 32, easing: "cubic-bezier(.22,1,.36,1)", fill: "backwards" })); };
  const grow = (els) => { if (!calm()) els.forEach((el, i) => el.animate && el.animate([{ transform: "scaleX(0)" }, { transform: "none" }],
    { duration: 700, delay: 160 + i * 45, easing: "cubic-bezier(.22,1,.36,1)", fill: "backwards" })); };

  // ── Бегунки, тумблеры, числа и графики: app.js рисует их заново — слой помнит прежнее ──
  const thumbs = new Map(), toggles = new Map(), drawn = new Map(), textWas = new WeakMap();
  const GROUP = ".seg, .kpills, .ktabs";
  const gkey = (g) => [...g.children].filter((x) => x.tagName === "BUTTON").map((x) => x.textContent.replace(/[\d/]+/g, "")).join("|") + (g.getAttribute("aria-label") || "");
  function thumb(g) {
    const a = [...g.children].find((x) => x.classList.contains("on"));
    let t = g.querySelector(":scope > .fxth");
    if (!a || !a.offsetWidth) { if (t) t.remove(); g.classList.remove("fxon"); return; }
    const u = g.classList.contains("ktabs"), pos = [a.offsetLeft, u ? a.offsetTop + a.offsetHeight - 2.5 : a.offsetTop, a.offsetWidth, a.offsetHeight], id = pos.join();
    const put = (p) => { t.style.transform = `translate(${p[0]}px, ${p[1]}px)`; t.style.width = p[2] + "px"; t.style.height = p[3] + "px"; };
    const k = gkey(g);
    if (!t) {
      t = h("i", { class: "fxth", "aria-hidden": "true" }); g.append(t); g.classList.add("fxon");
      const was = thumbs.get(k);
      put(was && was[4] === g.offsetWidth ? was : pos); void t.offsetWidth; t.classList.add("go");
    }
    if (t.dataset.p !== id) { t.dataset.p = id; put(pos); }
    thumbs.set(k, pos.concat(g.offsetWidth));
  }
  function toggle(sw) {
    const w = sw.closest("[role=switch], .item, .tg, label, button") || sw.parentNode, b = w.querySelector("b, .title");
    const k = curPath() + (w.getAttribute("aria-label") || (b || w).textContent.trim().slice(0, 24)), is = sw.classList.contains("on");
    if (!sw.fx && toggles.has(k) && toggles.get(k) !== is) { sw.classList.toggle("on", !is); void getComputedStyle(sw, "::after").transform; sw.classList.toggle("on", is); }
    sw.fx = true; toggles.set(k, is);
  }
  function chart(c) {
    if (c.fx) return;
    c.fx = true;
    const line = c.querySelector(".ln");
    if (!line) return;
    const sig = line.getAttribute("d"), k = curPath(), same = drawn.get(k) === sig;
    drawn.set(k, sig);
    if (!same && !calm()) {
      line.closest("svg").animate([{ clipPath: "inset(-10px 100% -10px 0)" }, { clipPath: "inset(-10px -2px -10px 0)" }], { duration: 760, easing: "cubic-bezier(.35,0,.15,1)" });
      const pt = c.querySelector(".pt"); if (pt) pt.animate([{ transform: "scale(0)" }, { transform: "scale(0)", offset: 0.75 }, { transform: "scale(1)" }], { duration: 960, easing: "ease-out" });
    }
    // Палец ведёт по графику — подпись и точка идут за ним
    const plot = c.querySelector("svg"), hits = [...plot.querySelectorAll(".hit")];
    if (hits.length < 2) return;
    let i0 = -1;
    const at = (x) => { const r = rc(plot), i = clamp(Math.round((x - r.left) / r.width * (hits.length - 1)), 0, hits.length - 1);
      if (i !== i0) { if (i0 >= 0) tick(); i0 = i; hits[i].dispatchEvent(new Event("pointerenter")); } };
    pan(plot.parentNode, { want: (dx, dy) => Math.abs(dx) > Math.abs(dy), start: (p) => { c.classList.add("scrub"); at(p.x); },
      move: (_, __, x) => at(x), end: () => { c.classList.remove("scrub"); i0 = -1; } });
  }
  // Цифры перекатываются: меняется только то, что изменилось
  const NUM = ".live .big .dn > span, .live .big .up > span, .kpi .v > span";
  function roll(el) {
    if (el.querySelector("small, .dgt")) return;
    const a = textWas.get(el), b = el.textContent;
    textWas.set(el, b);
    if (a == null || a === b || calm() || a === "—" || b === "—" || b.length > 9) return;
    const up = parseFloat(b.replace(",", ".")) >= parseFloat(a.replace(",", ".")) ? 1 : -1, d = b.length - a.length;
    el.replaceChildren(...[...b].map((ch, i) => {
      const was = a[i - d] || "";
      if (was === ch) return document.createTextNode(ch);
      const n = h("span", { class: "dgt" }, h("span", { style: "display:inline-block" }, ch), was ? h("i", { "aria-hidden": "true" }, was) : null), ease = { duration: 420, delay: i * 18, easing: "cubic-bezier(.22,1,.36,1)", fill: "both" };
      n.firstChild.animate([{ transform: `translateY(${up * 60}%)`, opacity: 0, filter: "blur(3px)" }, { transform: "none", opacity: 1, filter: "none" }], ease);
      if (was) n.lastChild.animate([{ transform: "none", opacity: 1 }, { transform: `translateY(${-up * 60}%)`, opacity: 0, filter: "blur(3px)" }], ease);
      return n;
    }));
    clearTimeout(el.fxT); el.fxT = setTimeout(() => { if (el.querySelector(".dgt") && textWas.get(el) === b) { el.textContent = b; mo.takeRecords(); } }, 620);
  }
  const scan = (n) => {
    const all = (q) => (n.matches && n.matches(q) ? [n] : []).concat([...n.querySelectorAll(q)]);
    all(GROUP).forEach(thumb); all(".switch").forEach(toggle); all(".chart").forEach(chart); all(NUM).forEach((x) => { if (!textWas.has(x)) textWas.set(x, x.textContent); });
  };
  const mo = new MutationObserver((ms) => {
    const add = new Set(), grp = new Set(), num = new Set();
    let entered = null;
    for (const m of ms) {
      const t = m.target;
      if (m.type === "attributes") { const g = t.parentNode && t.parentNode.matches && t.parentNode.matches(GROUP) ? t.parentNode : null; if (g && !t.classList.contains("fxth")) grp.add(g); continue; }
      if (t.matches && t.matches(NUM)) { num.add(t); continue; }
      if (t.classList && t.classList.contains("dgt")) continue;
      if (t === root && [...m.removedNodes].some((x) => x.classList && x.classList.contains("spin"))) entered = root;
      m.addedNodes.forEach((x) => { if (x.nodeType === 1 && x.isConnected && !x.classList.contains("fxth") && !x.classList.contains("lens")) add.add(x); });
    }
    add.forEach(scan); grp.forEach((g) => { if (g.isConnected) thumb(g); }); num.forEach(roll);
    if (entered && !entered.querySelector(":scope > .spin")) { rise(entered.children); grow([...entered.querySelectorAll(".tbar i, .meter i")].slice(0, 14)); }
    if (add.size) headSoon();
    mo.takeRecords();
  });
  mo.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
  window.addEventListener("resize", () => { document.querySelectorAll(GROUP).forEach((g) => { const t = g.querySelector(":scope > .fxth"); if (t) { t.classList.remove("go"); } thumb(g); if (t) { void t.offsetWidth; t.classList.add("go"); } }); lw = 0; drawLens(); });

  // ── Подсказка: выплывает, смахивается вниз ──
  window.toast = function (text, ms = 2000) {
    if (toastEl) (toastEl.bye || toastEl.remove).call(toastEl);
    const t = toastEl = h("div", { class: "toast", role: "status" }, text);
    document.body.append(t);
    const s = spring(1, (k) => { t.style.transform = `translateY(${k * 36}px) scale(${1 - 0.08 * Math.abs(k)})`; t.style.opacity = clamp(1 - Math.abs(k), 0, 1); });
    s.eps = 0.004;
    let out = false, tm = 0;
    t.bye = (v) => { if (out) return; out = true; clearTimeout(tm); if (toastEl === t) toastEl = null; t.style.pointerEvents = "none"; s.go(1, { r: 0.26, vel: v || 0, end: () => t.remove() }); };
    s.set(1); s.go(0, { r: 0.4, d: 0.82 });
    tm = setTimeout(() => t.bye(), ms);
    pan(t, { want: (dx, dy) => Math.abs(dy) > Math.abs(dx), start: () => { s.stop(); clearTimeout(tm); }, move: (_, dy) => s.set(dy > 0 ? dy / 60 : rubber(dy, 60) / 160),
      end: (_, v) => { if (s.v > 0.35 || v > 250) t.bye(v / 60); else { s.go(0, { d: 0.8, vel: v / 60 }); tm = setTimeout(() => t.bye(), 1200); } } });
  };

  // ── Тема: новый свет расходится кругом от нажатой кнопки ──
  const _look = applyLook;
  window.applyLook = function (save = false) {
    if (calm() || !save || !document.startViewTransition || H.dataset.theme === themeNow() || document.hidden) return _look(save);
    const [x, y] = tap, W = vw(), Y = vh(), R = Math.hypot(Math.max(x, W - x), Math.max(y, Y - y)) / Math.hypot(W, Y) * Math.SQRT2;
    // Сам круг — стилями (fxround): анимация ::view-transition-new из скрипта роняла вкладку Chromium
    [["--vx", x / W], ["--vy", y / Y], ["--vr", R]].forEach(([k, v]) => H.style.setProperty(k, v * 100 + "%"));
    const vt = document.startViewTransition(() => _look(save));
    vt.ready.catch(() => {}); vt.finished.catch(() => {});
    return undefined;
  };

  // ── Живая скорость: кривая плывёт, а не перескакивает раз в три секунды ──
  let peak = 0;
  window.liveSvg = function (L) {
    const W = 300, Hh = 120, N = 40, st = W / (N - 1), rx = L.rx.slice(-N - 1), tx = L.tx.slice(-N - 1);
    const max = Math.max(1, ...rx, ...tx) * 1.18, was = peak || max; peak = max;
    const pts = (a) => a.map((v, i) => [W - (a.length - 1 - i) * st, Hh - 2 - v * (Hh - 6) / max]);
    // Гладкая монотонная кривая: без выбросов выше настоящих значений
    const curve = (p) => {
      const n = p.length, m = p.map((q, i) => { if (!i || i === n - 1) return 0; const a = q[1] - p[i - 1][1], b = p[i + 1][1] - q[1]; return a * b <= 0 ? 0 : 2 * a * b / (a + b); });
      return p.map((q, i) => (i ? `C${(p[i - 1][0] + st / 3).toFixed(1)},${(p[i - 1][1] + m[i - 1] / 3).toFixed(1)} ${(q[0] - st / 3).toFixed(1)},${(q[1] - m[i] / 3).toFixed(1)} ${q[0].toFixed(1)},${q[1].toFixed(1)}` : `M${q[0].toFixed(1)},${q[1].toFixed(1)}`)).join("");
    };
    const el = svg("svg", { viewBox: `0 0 ${W} ${Hh}`, preserveAspectRatio: "none", "aria-hidden": "true" });
    if (rx.length < 2) { el.innerHTML = `<line x1="0" x2="${W}" y1="${Hh - 1}" y2="${Hh - 1}" stroke="var(--line2)" vector-effect="non-scaling-stroke"/>`; return el; }
    const a = pts(rx), b = pts(tx), A = curve(a), B = curve(b), z = a[a.length - 1], y = b[b.length - 1];
    el.innerHTML = `<defs><linearGradient id="lg" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="var(--cyan)" stop-opacity=".34"/><stop offset="1" stop-color="var(--cyan)" stop-opacity="0"/></linearGradient></defs>
      <g class="mv"><g class="sc"><path d="${A}L${W},${Hh}L${a[0][0].toFixed(1)},${Hh}Z" fill="url(#lg)"/><path class="l" d="${A}" stroke="var(--cyan)"/><path class="l" d="${B}" stroke="var(--acc)"/>
      <path class="l" d="M${z[0]},${z[1].toFixed(1)}h.01" stroke="var(--cyan)" style="stroke-width:7"/><path class="l" d="M${y[0]},${y[1].toFixed(1)}h.01" stroke="var(--acc)" style="stroke-width:7"/></g></g>`;
    if (!calm() && rx.length > 2) {
      el.querySelector(".mv").animate([{ transform: `translateX(${st}px)` }, { transform: "none" }], { duration: 3050, easing: "linear" });
      if (was !== max) { const g = el.querySelector(".sc"); g.style.transformOrigin = `0 ${Hh}px`; g.animate([{ transform: `scaleY(${max / was})` }, { transform: "none" }], { duration: 700, easing: "cubic-bezier(.22,1,.36,1)" }); }
    }
    return el;
  };

  // ── Маршруты: свет идёт по линиям — чем больше скорость клиента, тем чаще ──
  const _topo = topology;
  window.topology = function (el, rows, mdl, label, opt) {
    _topo(el, rows, mdl, label, opt);
    if (!calm()) comets(el, rows, mdl, opt || {});
  };
  function comets(el, rows, mdl, opt) {
    const base = el.querySelector("svg"); if (!base) return;
    const W = base.viewBox.baseVal.width, Hh = base.viewBox.baseVal.height, dpr = Math.min(2, devicePixelRatio || 1);
    const cv = h("canvas", { width: Math.round(W * dpr), height: Math.round(Hh * dpr), "aria-hidden": "true", style: `width:100%;height:${Hh}px` });
    el.append(cv);
    const g = cv.getContext("2d"), dark = () => H.dataset.theme === "dark";
    const hubEl = base.querySelector("[data-srv] rect"), hb = hubEl ? ["x", "y", "width", "height"].map((k) => +hubEl.getAttribute(k)) : null;
    let paths = {}, sprites = {}, hub = 0, fly = [], t0 = 0, id = 0, seen = true;
    const read = () => {
      paths = {};
      el.querySelectorAll(".link:not(.off):not(.idle)").forEach((p) => {
        const len = p.getTotalLength(), n = 56, pt = [];
        for (let i = 0; i <= n; i++) { const q = p.getPointAtLength(len * i / n); pt.push(q.x, q.y); }
        paths[p.dataset.c ? "c:" + p.dataset.c : "e:" + p.dataset.e] = { p, pt, n, len, col: getComputedStyle(p).stroke };
      });
    };
    read();
    const cl = base.querySelector("g.cl"); if (cl) new MutationObserver(read).observe(cl, { childList: true });
    const sprite = (c) => {
      const k = c + dark(); if (sprites[k]) return sprites[k];
      const s = document.createElement("canvas"), R = 18 * dpr; s.width = s.height = R * 2;
      const x = s.getContext("2d"), gr = x.createRadialGradient(R, R, 0, R, R, R);
      const q = c.match(/[\d.]+/g) || [120, 200, 160], mix = (a) => (/^rgb/.test(c) ? `rgba(${q[0]}, ${q[1]}, ${q[2]}, ${a})` : a > 0.5 ? c : "transparent");
      gr.addColorStop(0, mix(dark() ? 0.75 : 0.8)); gr.addColorStop(0.24, mix(0.26)); gr.addColorStop(1, mix(0)); x.fillStyle = gr; x.fillRect(0, 0, R * 2, R * 2);
      return (sprites[k] = s);
    };
    const act = rows.filter((c) => c.online && !c.blocked), next = {}, tmax = Math.max(1, ...act.map((c) => c.today || 0));
    act.forEach((c) => { next[c.name] = Math.random() * 1.4; });
    const rate = (c) => { const L = S.live, p = L && L.per && L.per[c.name]; return p ? p : [2e5 * ((c.today || 0) / tmax), 3e4 * ((c.today || 0) / tmax)]; };
    const emit = (c) => {
      const [r, t] = rate(c), sum = r + t, k = clamp(Math.log10(Math.max(10, sum)) / 6.5, 0.12, 1);
      next[c.name] = (0.7 + 4 * Math.pow(1 - k, 1.4)) * (0.75 + Math.random() * 0.5);
      if (sum < 40 || fly.length > 70) return;
      const inn = Math.random() < clamp(r / (sum || 1), 0.15, 0.85), e = mdl.of[c.name];
      fly.push({ c: c.name, e, leg: inn ? 0 : 1, dir: inn ? 1 : -1, t: 0, v: 0.5 + 0.55 * k, sz: 0.7 + 0.6 * k });
    };
    const vis = window.IntersectionObserver ? new IntersectionObserver((x) => { seen = x[x.length - 1].isIntersecting; if (seen && !id) { t0 = 0; id = requestAnimationFrame(draw); } }) : null;
    if (vis) vis.observe(cv);
    function draw(t) {
      id = 0;
      if (!cv.isConnected) { if (vis) vis.disconnect(); cv.remove(); return; }
      if (!seen) return;
      const dt = t0 ? Math.min(0.05, (t - t0) / 1000) : 0.016; t0 = t;
      act.forEach((c) => { if ((next[c.name] -= dt) <= 0) emit(c); });
      g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, Hh); g.globalCompositeOperation = dark() ? "lighter" : "source-over"; g.lineCap = "butt";
      const dim = el.classList.contains("dimmed");
      fly = fly.filter((q) => {
        const L = paths[(q.leg ? "e:" : "c:") + (q.leg ? q.e : q.c)];
        q.t += dt * q.v * 130 / clamp(L ? L.len : 100, 60, 260);
        if (q.t >= 1 && !q.gone) {            // голова дошла: узел вспыхивает, свет идёт дальше
          q.gone = true;
          if ((q.dir > 0) === (q.leg === 0)) { hub = Math.min(1, hub + 0.3); if (fly.length < 90) soon.push({ c: q.c, e: q.e, leg: q.leg ? 0 : 1, dir: q.dir, t: 0, v: q.v, sz: q.sz }); }
        }
        if (q.t >= 1.25) return false;        // хвост догнал голову
        if (!L || (dim && !L.p.classList.contains("hl"))) return true;
        const at = (k) => { const u = clamp(q.dir > 0 ? k : 1 - k, 0, 1) * L.n, i = Math.min(L.n - 1, Math.floor(u)), f = u - i; return [L.pt[i * 2] + (L.pt[i * 2 + 2] - L.pt[i * 2]) * f, L.pt[i * 2 + 1] + (L.pt[i * 2 + 3] - L.pt[i * 2 + 1]) * f]; };
        g.strokeStyle = L.col;
        const tail = 0.25, n = 9; let a = at(q.t - tail);
        for (let i = 1; i <= n; i++) {
          const b = at(q.t - tail + tail * i / n);
          g.globalAlpha = Math.pow(i / n, 1.7) * (dark() ? 0.85 : 0.95); g.lineWidth = q.sz * (0.8 + 1.7 * i / n);
          g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke(); a = b;
        }
        if (q.t < 1) { const r = 7.5 * q.sz; g.globalAlpha = 1; g.drawImage(sprite(L.col), a[0] - r, a[1] - r, r * 2, r * 2); }
        return true;
      }).concat(soon); soon = [];
      hub *= Math.exp(-dt * 2.6);
      if (hb && hub > 0.02 && g.roundRect) {
        const acc = getComputedStyle(hubEl).stroke;
        for (let i = 3; i > 0; i--) { g.globalAlpha = hub * 0.17 * (4 - i) / 2; g.strokeStyle = acc; g.lineWidth = i * 3.2; g.beginPath(); g.roundRect(hb[0], hb[1], hb[2], hb[3], 16); g.stroke(); }
      }
      g.globalAlpha = 1;
      id = requestAnimationFrame(draw);
    }
    let soon = [];
    id = requestAnimationFrame(draw);
  }

  // ── Праздник: холсты частиц — конфетти, салют, снег. «Меньше движения» — ничего из этого ──
  const rnd = (a, b) => a + Math.random() * (b - a), PARTY = ["#ff453a", "#ff9f0a", "#ffd60a", "#30d158", "#64d2ff", "#0a84ff", "#bf5af2", "#ff375f"];
  // step вернул false — холст убран; box — внутри него, без box — весь экран
  function film(box, step, attrs) {
    const cv = h("canvas", Object.assign({ class: "fest", "aria-hidden": "true" }, attrs)), g = cv.getContext("2d");
    (box || document.body).append(cv);
    let W = 0, Hh = 0, k = 1, t0 = 0, id = 0;
    const fit = () => { const w = box ? box.clientWidth : vw(), hh = box ? box.clientHeight : vh(); if (w === W && hh === Hh) return; W = w; Hh = hh; k = Math.min(2, (window.devicePixelRatio || 1) * zoomRect()); cv.width = W * k; cv.height = Hh * k; };
    const off = () => { cancelAnimationFrame(id); window.removeEventListener("resize", fit); cv.remove(); };
    const loop = (t) => {
      const dt = t0 ? Math.min(0.05, (t - t0) / 1000) : 0.016; t0 = t;
      g.setTransform(k, 0, 0, k, 0, 0);
      if (!cv.isConnected || step(g, dt, W, Hh) === false) { off(); return; }
      id = requestAnimationFrame(loop);
    };
    fit(); window.addEventListener("resize", fit); id = requestAnimationFrame(loop);
    return { cv, off };
  }
  // Хлопок из центра: вылетают разом, воздух тормозит, дальше бумага порхает вниз
  function confetti(from) {
    if (calm() || !from.isConnected) return;
    const box = from.closest(".ua-prev"), big = !box, a = rc(from), o = big ? { left: 0, top: 0 } : rc(box), life = big ? 3.4 : 1.9;
    const x = a.left + a.width / 2 - o.left, y = a.top + Math.min(a.height, big ? 220 : 150) / 2 - o.top;
    const ps = Array.from({ length: big ? 120 : 36 }, (_, i) => { const an = rnd(-Math.PI * 0.95, -Math.PI * 0.05), v = rnd(0.3, 1) * (big ? 1250 : 460);
      return { x, y, vx: Math.cos(an) * v * 0.8, vy: Math.sin(an) * v, r: rnd(0, 6.3), vr: rnd(-6, 6), f: rnd(0, 6.3), vf: rnd(5, 12), s: big ? rnd(5, 9) : rnd(3, 5), c: PARTY[i % 8], k: i % 6 }; });
    let t = 0;
    film(box, (g, dt, W, Hh) => {
      t += dt; g.clearRect(0, 0, W, Hh);
      const al = clamp((life - t) / 0.7, 0, 1), dr = Math.exp(-dt * 2.4);
      for (const p of ps) {
        p.vx *= dr; p.vy = p.vy * dr + (big ? 520 : 260) * dt; p.f += p.vf * dt; p.r += p.vr * dt * 0.5;
        p.x += (p.vx + Math.sin(p.f * 0.6) * 34) * dt; p.y += p.vy * dt;
        const face = Math.cos(p.f), s = p.s;
        g.save(); g.translate(p.x, p.y); g.rotate(p.r); g.scale(1, Math.max(0.12, Math.abs(face))); g.globalAlpha = al; g.fillStyle = p.c;
        g.beginPath();
        if (p.k === 4) g.arc(0, 0, s * 0.55, 0, 7); else if (p.k === 5) g.rect(-s * 0.22, -s * 1.5, s * 0.44, s * 3); else g.rect(-s / 2, -s * 0.75, s, s * 1.5);
        g.fill(); if (face < 0) { g.fillStyle = "rgba(0,0,0,.24)"; g.fill(); }
        g.restore();
      }
      return al > 0;
    });
  }

  // Салют: ракеты с хвостом, раскрытие; последняя складывает искры в год. Нажатия проходят сквозь, любое — гасит
  let sky = null;
  function salute(year) {
    if (calm() || sky) return;
    const night = sky = h("div", { class: "ny-night", "aria-hidden": "true" }); document.body.append(night);
    night.getBoundingClientRect(); night.classList.add("on");
    const buzz = (k) => { const f = tg && tg.HapticFeedback; if (f && f.impactOccurred) f.impactOccurred(k); };
    const plan = [[0.25, 0.3, 0.3], [0.65, 0.72, 0.22], [1.05, 0.5, 0.36], [1.4, 0.2, 0.2], [1.65, 0.82, 0.33], [1.95, 0.42, 0.18], [2.35, 0.5, 0.36, true]];
    const kinds = ["ball", "willow", "ring"], up = []; let sp = [], t = 0, out = 0, n = 0;
    const quit = () => { if (!out) out = t || 0.01; night.classList.remove("on"); };
    setTimeout(() => window.addEventListener("pointerdown", quit, true), 350);
    const spark = (x, y, vx, vy, c, life, w, o) => sp.push(Object.assign({ x, y, px: x, py: y, vx, vy, c, life, max: life, w, dr: 1.7, gr: 95 }, o));
    function burst(x, y, W) {
      const kind = kinds[n++ % 3], c = PARTY[Math.floor(rnd(0, 8))], c2 = PARTY[Math.floor(rnd(0, 8))], R = clamp(W * 0.62, 210, 420);
      buzz(kind === "willow" ? "medium" : "light");
      for (let i = 0; i < 90; i++) {
        const a = i / 90 * 6.283 + rnd(-0.05, 0.05), v = kind === "ring" ? R * rnd(0.94, 1.02) : R * Math.sqrt(rnd(0.02, 1)) * 1.1;
        if (kind === "willow") spark(x, y, Math.cos(a) * v * 0.9, Math.sin(a) * v * 0.9, "#ffcf7a", rnd(1.5, 2.3), 1.5, { dr: 1.5, gr: 120, tw: 1 });
        else spark(x, y, Math.cos(a) * v, Math.sin(a) * v, i % 3 ? c : c2, rnd(0.9, 1.5), 2);
      }
      sp.push({ flash: 1, x, y, r: R * 0.55, c, life: 0.28, max: 0.28 });
    }
    // Точки года — с буквы, нарисованной в сторонке
    function letters(x, y, W) {
      const q = document.createElement("canvas"), g = q.getContext("2d", { willReadFrequently: true }), fs = Math.min(190, W * 0.36), w = q.width = Math.ceil(fs * 2.7), hh = q.height = Math.ceil(fs * 1.1), st = clamp(fs / 25, 4, 7);
      g.font = `800 ${fs}px ${getComputedStyle(document.body).fontFamily}`; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText(String(year), w / 2, hh / 2);
      const d = g.getImageData(0, 0, w, hh).data; buzz("heavy");
      for (let j = st / 2; j < hh; j += st) for (let i = st / 2; i < w; i += st) {
        if (d[(Math.floor(j) * w + Math.floor(i)) * 4 + 3] < 130) continue;
        const u = i / w, tx = x + i - w / 2, ty = y + j - hh / 2;
        sp.push({ x, y, px: x, py: y, vx: rnd(-14, 14), vy: rnd(-10, 26), tx, ty, x0: x, y0: y, t: 0, hold: rnd(1.75, 2.25), c: u < 0.3 ? "#ffd60a" : u < 0.52 ? "#ff9f0a" : u < 0.76 ? "#ff5e7e" : "#bf8cff", life: rnd(1, 1.6), max: 1.6, w: st * 0.44, dr: 0.8, gr: 130, ph: rnd(0, 6) });
      }
      sp.push({ flash: 1, x, y, r: Math.min(W * 0.5, 240), c: "#8a6a1c", life: 0.45, max: 0.45 });
    }
    film(null, (g, dt, W, Hh) => {
      t += dt;
      // Хвосты: прошлый кадр не стирается, а тает
      g.globalCompositeOperation = "destination-out"; g.globalAlpha = 1; g.fillStyle = `rgba(0,0,0,${(1 - Math.exp(-dt * (out ? 14 : 8.5))).toFixed(3)})`; g.fillRect(0, 0, W, Hh);
      g.globalCompositeOperation = "lighter"; g.lineCap = "round";
      while (plan.length && t > plan[0][0] && !out) { const [, x, y, last] = plan.shift(); up.push({ x0: W * (0.5 + (x - 0.5) * 0.35), x: W * x, y: Hh * y, u: 0, last }); }
      for (let i = up.length; i--;) {
        const r = up[i]; r.u += dt / 0.72;
        const e = 1 - Math.pow(1 - Math.min(1, r.u), 2.1), x = r.x0 + (r.x - r.x0) * e, y = Hh + (r.y - Hh) * e;
        g.globalAlpha = 1; g.fillStyle = "#fff3d6"; g.beginPath(); g.arc(x, y, 1.9, 0, 7); g.fill();
        if (!out) spark(x, y, rnd(-16, 16), rnd(20, 70), "#ffc46b", rnd(0.25, 0.5), 1.1);
        if (r.u >= 1 || out) { up.splice(i, 1); if (!out) (r.last ? letters : burst)(r.x, r.y, W); }
      }
      sp = sp.filter((p) => {
        if (p.flash) { p.life -= dt; const a = Math.max(0, p.life / p.max), gr = g.createRadialGradient(p.x, p.y, 0, p.x, p.y, p.r); gr.addColorStop(0, p.c); gr.addColorStop(1, "rgba(0,0,0,0)"); g.globalAlpha = a * a * 0.5; g.fillStyle = gr; g.fillRect(p.x - p.r, p.y - p.r, p.r * 2, p.r * 2); return p.life > 0; }
        p.px = p.x; p.py = p.y;
        if (p.tx != null && !out && p.t < p.hold) {
          p.t += dt; const e = 1 - Math.pow(1 - Math.min(1, p.t / 0.75), 4);
          p.x = p.x0 + (p.tx - p.x0) * e; p.y = p.y0 + (p.ty - p.y0) * e - Math.sin(e * 3.14) * 16;
          g.globalAlpha = 0.62 + 0.38 * Math.sin(t * 7 + p.ph);
        } else {
          p.life -= dt * (out ? 3 : 1); if (p.life <= 0) return false;
          const d = Math.exp(-p.dr * dt); p.vx *= d; p.vy = p.vy * d + p.gr * dt; p.x += p.vx * dt; p.y += p.vy * dt;
          g.globalAlpha = Math.pow(p.life / p.max, 0.8) * (p.tw && p.life < p.max * 0.6 ? 0.35 + 0.65 * Math.random() : 1);
        }
        g.globalCompositeOperation = p.tx != null ? "source-over" : "lighter"; g.strokeStyle = p.c; g.lineWidth = p.w * 2 * (p.tx != null ? 1 : 0.4 + 0.6 * p.life / p.max); g.beginPath(); g.moveTo(p.px, p.py); g.lineTo(p.x + 0.01, p.y); g.stroke();
        return true;
      });
      if (!plan.length && !up.length && !sp.some((p) => p.tx != null && (p.t < p.hold || p.life > 0.55))) night.classList.remove("on");
      if ((!plan.length || out) && !up.length && !sp.length && !night.dataset.end) { night.dataset.end = "1"; setTimeout(() => { night.remove(); sky = null; }, 600); window.removeEventListener("pointerdown", quit, true); }
      return !night.dataset.end;
    });
  }
  window.fest = { confetti, salute };

  // Снег, как в «Погоде»: хлопья в трёх планах, ветер то есть, то нет; ближние ложатся на карточки
  let snow = null, capL = null, land = [];
  const CAPS = ["> .card", "> .kpis", "> .sgrid", "> .ecard", "> .ny-card", ".box", ".clist > .ecard"].map((s) => "#app " + s).join(", "), capOf = new WeakMap();
  function flurry() {
    const flake = document.createElement("canvas"); flake.width = flake.height = 32;
    let tint = "", fl = [], half = 0, T = rnd(0, 60), sy = scrY(), slow = 0;
    const paint = () => { const lt = H.dataset.theme === "light"; tint = H.dataset.theme; const q = flake.getContext("2d"), gr = q.createRadialGradient(16, 16, 0, 16, 16, 16);
      q.clearRect(0, 0, 32, 32); gr.addColorStop(0, lt ? "rgba(255,255,255,1)" : "#fff"); gr.addColorStop(0.45, lt ? "rgba(196,214,240,.95)" : "rgba(255,255,255,.9)"); gr.addColorStop(1, lt ? "rgba(150,178,218,0)" : "rgba(255,255,255,0)"); q.fillStyle = gr; q.fillRect(0, 0, 32, 32); };
    const make = (W, y) => { const z = Math.pow(Math.random(), 1.7); return { x: rnd(-30, W + 30), y, z, r: 1.3 + z * 3.6, v: 24 + z * 52, p: rnd(0, 6.3), a: rnd(5, 15), l: z > 0.3 && Math.random() < 0.75 }; };
    const f = film(null, (g, dt, W, Hh) => {
      half += dt; if (half < 0.03 || sky) return;                // тридцать кадров в секунду снегу хватает
      dt = half; half = 0; T += dt;
      if (tint !== H.dataset.theme) paint();
      // Слабый телефон: кадры идут дольше 45 мс — хлопьев вдвое меньше
      slow = slow * 0.97 + dt * 0.03; const want = Math.round((f.heavy ? 95 : 40) * clamp(W / 420, 0.8, 2.4) * (slow > 0.045 ? 0.5 : 1));
      while (fl.length < want) fl.push(make(W, fl.first ? rnd(-60, -8) : rnd(-40, Hh)));
      fl.first = true; if (fl.length > want) fl.length = want;
      const y1 = scrY(), ds = y1 - sy, wind = 13 * Math.sin(T * 0.21) + 9 * Math.sin(T * 0.53 + 1); sy = y1;
      g.clearRect(0, 0, W, Hh);
      fl.forEach((q, i) => {
        const was = q.y; q.y += q.v * dt; q.x += (wind * (0.4 + q.z) + Math.cos(T * 1.1 + q.p) * q.a) * dt;
        if (q.l) for (const c of land) { const at = c.y - y1; if (was < at && q.y >= at && q.x > c.x && q.x < c.x + c.w) { c.cap.add(q.x - c.x, q.r); fl[i] = make(W, rnd(-40, -8)); return; } }
        q.y -= ds * (0.35 + 0.5 * q.z);
        if (q.y > Hh + 10) { fl[i] = make(W, rnd(-40, -8)); return; }
        if (q.y < -80) q.y += Hh + 80;
        g.globalAlpha = 0.28 + 0.66 * q.z; g.drawImage(flake, q.x - q.r, q.y - q.r, q.r * 2, q.r * 2);
      });
    }, { id: "ny-snow" });
    return f;
  }
  // Сугроб: высоты через каждые 7 точек, к скруглённым углам сходит на нет
  function makeCap(w, r) {
    const n = Math.ceil(w / 7) + 1, dx = w / (n - 1), a = rnd(0, 6), b = rnd(0, 6), hh = new Float32Array(n), body = svg("path", { fill: "url(#nysnow)" }), shade = svg("path", { class: "sh" });
    const el = svg("svg", { width: w, height: 1 }, shade, body); let dirty = 0;
    for (let i = 0; i < n; i++) { const x = i * dx; hh[i] = Math.max(0.8, 3 + 1.5 * Math.sin(x / 29 + a) + 1.1 * Math.sin(x / 11 + b) + 0.5 * Math.sin(x / 5 + a)); }
    const curve = (p) => p.slice(1, -1).reduce((s, q, i) => s + `Q${q[0].toFixed(1)} ${q[1].toFixed(1)} ${((q[0] + p[i + 2][0]) / 2).toFixed(1)} ${((q[1] + p[i + 2][1]) / 2).toFixed(1)}`, "");
    function draw() {
      dirty = 0; const top = [], bot = [];
      for (let i = 0; i < n; i++) {
        const x = i * dx, d = Math.min(x, w - x), u = clamp((d - r * 0.3) / (r * 1.1), 0, 1), k = u * u * (3 - 2 * u); if (d < r * 0.3) continue;
        const e = d < r ? r - Math.sqrt(r * r - (r - d) * (r - d)) : 0;
        top.push([x, e - hh[i] * k]); bot.unshift([x, e + (0.7 + 1.5 * Math.pow(Math.sin(x / 19 + b), 2) + hh[i] * 0.12) * k]);
      }
      if (top.length < 4) return;
      const s = `M${top[0]}${curve(top)}L${top[top.length - 1]}L${bot[0]}${curve(bot)}Z`; body.setAttribute("d", s); shade.setAttribute("d", s);
    }
    const soon = () => { if (!dirty) dirty = setTimeout(() => requestAnimationFrame(draw), 160); };
    draw();
    return { el, w, r, add(x, s) { const i = Math.round(x / dx), g = s * 0.16; for (let j = -2; j <= 2; j++) if (hh[i + j] != null) hh[i + j] += g * (1 - hh[i + j] / 11) * (1 - Math.abs(j) * 0.3); soon(); },
      // Коснулись карточки — снег под пальцем осыпается
      shake(x) { let lost = 0; for (let i = 0; i < n; i++) { const q = hh[i] * 0.92 * Math.exp(-Math.pow((i * dx - x) / 44, 2)); hh[i] -= q; lost += q; } draw(); return lost; } };
  }
  function caps() {
    const list = H.classList.contains("ny-on") ? [...document.querySelectorAll(CAPS)].filter((c) => root.contains(c) && c.offsetWidth > 120 && c.offsetHeight > 44).slice(0, 40) : [];
    land = [];
    if (!capL || capL.parentNode !== root) { root.querySelectorAll(".ny-caps").forEach((x) => x.remove()); if (!list.length) { capL = null; return; } root.append(capL = h("div", { class: "ny-caps", "aria-hidden": "true" })); }
    const z = [];
    list.forEach((c) => {
      // Место — по вёрстке, а не по экрану: карточка может ещё въезжать
      const q = { left: 0, top: 0, width: c.offsetWidth }; for (let e = c; e && e !== root; e = e.offsetParent) { q.left += e.offsetLeft; q.top += e.offsetTop; }
      const r = Math.min(30, parseFloat(getComputedStyle(c).borderTopLeftRadius) || 0); let cap = capOf.get(c);
      if (!cap || Math.abs(cap.w - q.width) > 0.5) {
        const nw = !cap; capOf.set(c, cap = makeCap(q.width, r));
        if (nw && !calm()) cap.el.animate([{ opacity: 0 }, { opacity: 0, offset: 0.45 }, { opacity: 1 }], 800);   // снег — после самой карточки
      }
      cap.el.style.left = q.left + "px"; cap.el.style.top = q.top + "px"; z.push(cap.el);
      land.push({ x: root.offsetLeft + q.left, y: root.offsetTop + q.top, w: q.width, cap, el: c });
    });
    if (z.length !== capL.children.length || z.some((e, i) => capL.children[i] !== e)) capL.replaceChildren(...z);
  }
  let capR = 0;
  const capSoon = () => { if (!capR) capR = requestAnimationFrame(() => { capR = 0; holiday(); }); };
  function holiday() {
    const ny = nySeason(), on = !!ny && !calm() && (ny.snow || curPath() === "/");
    if (on && !snow) snow = flurry(); else if (!on && snow) { snow.off(); snow = null; }
    if (snow) snow.heavy = ny.snow;
    caps();
    // Первый заход в новом году — салют сам, один раз
    if (on && !ny.before && curPath() === "/" && root.querySelector(".ny-card") && pref("ny-salute", "") !== String(ny.year)) { setPref("ny-salute", String(ny.year)); setTimeout(() => salute(ny.year), 700); }
  }
  new MutationObserver(capSoon).observe(root, { childList: true });
  if (window.ResizeObserver) new ResizeObserver(capSoon).observe(root);
  // Шарик качается от прокрутки и касания
  const sway = spring(0, (v) => { const b = root.querySelector(".ny-toy"); if (b) b.style.transform = `rotate(${(v * 1.3).toFixed(2)}deg)`; });
  sway.eps = 0.02;
  let swY = scrY(), swT = 0;
  window.addEventListener("scroll", () => { if (!H.classList.contains("ny-on") || calm()) return; const y = scrY(), t = now(), v = (y - swY) / Math.max(8, t - swT); swY = y; swT = t; sway.go(0, { d: 0.16, r: 1.1, vel: clamp(sway.vel + v * 26, -90, 90) }); }, { passive: true });
  document.addEventListener("pointerdown", (e) => {
    if (!H.classList.contains("ny-on") || calm() || !root.contains(e.target)) return;
    if (e.target.closest(".ny-toy")) { tick(); sway.go(0, { d: 0.13, r: 1.2, vel: e.offsetX > 39 ? -150 : 150 }); return; }
    const c = land.find((q) => q.el.contains(e.target)); if (!c) return;
    const x = e.clientX / zoomRect() - c.x, lost = c.cap.shake(x), ps = Array.from({ length: Math.min(26, Math.round(lost * 0.9)) }, () => ({ x: c.x + x + rnd(-52, 52), y: c.y - scrY() + rnd(-4, 2), vx: rnd(-24, 24), vy: rnd(-30, 20), r: rnd(0.8, 2.4), l: rnd(0.5, 1) }));
    if (ps.length > 3) film(null, (g, dt, W, Hh) => { g.clearRect(0, 0, W, Hh); g.fillStyle = H.dataset.theme === "light" ? "#b9cbe6" : "#fff"; let any = false;
      ps.forEach((p) => { p.l -= dt; if (p.l <= 0) return; any = true; p.vy += 420 * dt; p.x += p.vx * dt; p.y += p.vy * dt; g.globalAlpha = Math.min(1, p.l * 2.4); g.beginPath(); g.arc(p.x, p.y, p.r, 0, 7); g.fill(); }); return any; });
  }, { passive: true });
  const _ny = nyApply;
  window.nyApply = function () { _ny(); capSoon(); };

  // ── Старт: шапка и то, что app.js успел нарисовать ──
  const defs = svg("svg", { width: 0, height: 0, style: "position:absolute", "aria-hidden": "true" });
  defs.innerHTML = '<defs><linearGradient id="nysnow" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="-9" y2="4"><stop offset="0" stop-color="#fff"/><stop offset=".5" stop-color="#f4f8fe"/><stop offset="1" stop-color="#bfd0e8"/></linearGradient><linearGradient id="fxg" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="var(--acc)" stop-opacity=".32"/><stop offset="1" stop-color="var(--acc)" stop-opacity="0"/></linearGradient></defs>';
  document.body.append(defs);
  light(); drawTop(); scan(document.body);
})();
