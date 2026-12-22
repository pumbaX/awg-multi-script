"""Подписка Xray: адрес подписки провайдера (3x-ui, Marzban, Remnawave…) —
её серверы становятся выходами Xray и обновляются сами. Пункт «Туннели →
Xray → Подписка» awg2.

Адрес — секрет (в нём ключ доступа): сообщение с ним бот сразу удаляет, в
awg2 он уходит через stdin, на экранах — только сайт. Скачивает, проверяет и
применяет awg2; здесь — экран.

Приложение: провайдер отдаёт серверы только «своим» приложениям (смотрит на
User-Agent, X-HWID…). Тулза представляется v2rayN, Happ, INCY или своими
заголовками; «Авто» подбирает. Свои заголовки — тоже через stdin, сообщение
с ними бот удаляет.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import time
from typing import Awaitable, Callable

from aiogram import Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from .. import api, ask, jobs, ui
from ..ui import esc

router = Router()
act = ui.Actions(router, "xs")
TITLE = "Подписка Xray"
SubHandler = Callable[[CallbackQuery, FSMContext, str, str], Awaitable[None]]
PROMPT = ("Пришли адрес подписки: <code>https://…</code> — ссылку «для приложения» из панели провайдера "
          "(3x-ui, Marzban, Remnawave…). Подойдёт и ссылка приложения вида <code>happ://add/https://…</code>. "
          "Сообщение с адресом я сразу удалю: в нём ключ доступа.")
APP_TITLE = "Подписка: приложение"
APPS = (("🤖 Авто", "auto"), ("v2rayN", "v2rayn"), ("Happ", "happ"), ("INCY", "incy"), ("v2RayTun", "v2raytun"))
HDR_PROMPT = ("Пришли заголовки запроса — по строке <code>Имя: значение</code>, например:\n"
              "<code>User-Agent: Happ/5.5.0/ios/1797000000\nX-HWID: 0123456789abcdef</code>\n"
              "Строки на <code>#</code> и без значения пропускаются. Сообщение я сразу удалю.")


def _gb(n: int) -> str:
    return ui.fmt_bytes(int(n or 0))


def lines_of(d: dict) -> list[str]:
    """Состояние подписки строками: сайт, серверы, обновление, трафик и срок, ошибка."""
    if not d.get("set"):
        app = d.get("app") or "auto"
        return ["⚪️ Подписка не задана"] + ([f"📱 Приложение: {esc(d.get('app_label') or app)}"] if app != "auto" else [])
    name, site = d.get("name") or d.get("site") or "", d.get("site") or ""
    out = [f"🟢 <b>{esc(name)}</b>" + (f" · {esc(site)}" if site and site != name else "")
           + f" · серверов {int(d.get('count') or 0)}"
           + (f" (пропущено {int(d['skipped'])})" if d.get("skipped") else "")]
    if d.get("app_label"):
        out.append(f"📱 Приложение: {esc(d['app_label'])}")
    if d.get("insecure"):
        out.append("⚠️ По http — подписку могут подменить по дороге")
    if d.get("updated"):
        ev = int(d.get("every") if d.get("every") is not None else 6)
        out.append(f"🕒 Обновлена {ui.fmt_time(d['updated'])} · " + (f"сама — раз в {ev} ч" if ev else "только вручную"))
    now = time.time()
    if d.get("total"):
        used = int(d.get("up") or 0) + int(d.get("down") or 0)
        warn = " ⚠️" if used >= 0.9 * int(d["total"]) else ""
        out.append(f"📊 Трафик: {_gb(used)} из {_gb(d['total'])}{warn}")
    if d.get("expire"):
        left = int(d["expire"]) - now
        mark = " — истекла" if left <= 0 else " ⚠️" if left < 3 * 86400 else ""
        out.append(f"📅 Действует до {time.strftime('%d.%m.%Y', time.localtime(int(d['expire'])))}{mark}")
    if d.get("error"):
        out.append(f"▲ {esc(d['error'])}")
    return out


# Номер подписки (1…9) — в каждой кнопке: «s2» или «s2|аргумент». В памяти бота его
# сменила бы другая открытая подписка или стёр перезапуск, и «Убрать» убрала бы не ту.
def _d(what: str, sid: str, arg: str = "") -> str:
    return act.data(what, f"s{sid}" + (f"|{arg}" if arg else ""))


def on(what: str) -> Callable[[SubHandler], SubHandler]:
    """Кнопка подписки: обработчик получает её номер и аргумент. Без номера
    (кнопка прежней версии бота) — отказ, а не подписка №1."""
    def deco(fn: SubHandler) -> SubHandler:
        async def run(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
            m = re.fullmatch(r"s([1-9])(?:\|(.*))?", arg)
            if not m:
                await cb.answer(ui.STALE, show_alert=True)
                await show(cb, state)
                return
            await fn(cb, state, m[1], m[2] or "")
        act(what)(run)
        return fn
    return deco


@act()
async def show(cb: CallbackQuery, state: FSMContext, arg: str = "") -> None:
    """Подписки списком; ни одной — сразу экран новой."""
    await ui.drop_stash(state, "xshttp")            # http-адрес, не подтверждённый, — забыть
    r = await api.call("xray", "sub", "list")
    d = r.data if r.ok and isinstance(r.data, dict) else {}
    subs = [x for x in d.get("subs") or [] if isinstance(x, dict) and x.get("id")]
    nxt = str(d.get("next") or "")
    if not subs:
        await screen(cb, sid=nxt if re.fullmatch(r"[1-9]", nxt) else "1", back="xr")
        return
    text = ["<b>📡 Подписки Xray</b>",
            "Серверы подписок провайдеров становятся выходами Xray и обновляются сами. У каждой подписки — свой "
            "адрес, приложение, название и серверы.", ""]
    for x in subs:
        text.append(f"🟢 <b>{esc(x.get('name') or x.get('site') or '')}</b> · серверов {int(x.get('count') or 0)}"
                    + (f" (исключено {int(x['excluded'])})" if x.get("excluded") else "")
                    + (f"\n   ▲ {esc(x['error'])}" if x.get("error") else ""))
    await ui.render(cb, "\n".join(text), ui.kb(
        [("📡 " + (x.get("name") or x.get("site") or str(x["id"])), act.data("o", str(x["id"]))) for x in subs],
        ("➕ Добавить", act.data("o", nxt)) if re.fullmatch(r"[1-9]", nxt) else None,
        ui.back("xr")))


@act("o")
async def _open(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    if not re.fullmatch(r"[1-9]", arg):
        await show(cb, state)
        return
    await ui.drop_stash(state, "xshttp")
    await screen(cb, sid=arg)


async def screen(target: ui.Target, note: str = "", sid: str = "1", back: str = "") -> None:
    """Экран подписки №sid; back — куда «Назад» (по умолчанию — к списку подписок)."""
    back = back or act.data()
    r = await api.call("xray", "sub", sid, "status")
    if not r.ok or not isinstance(r.data, dict):
        await ui.render(target, ui.fail(r, TITLE), ui.kb(ui.back(act.data())))
        return
    d = r.data
    on = bool(d.get("set"))
    text = [f"<b>📡 {TITLE}{'' if sid == '1' else ' №' + sid}</b>",
            "Серверы из подписки провайдера становятся выходами Xray и обновляются сами. Свои выходы "
            "(ссылкой) не трогаются; клиенту можно закрепить сервер подписки, как обычный выход.", ""]
    if note:
        text += [note, ""]
    text += lines_of(d)
    if on and int(d.get("count") or 0) > 1:
        text.append("\n<i>Серверов несколько — ⚖️ Балансировщик (leastPing) выберет самый быстрый.</i>")
    addr = ("✏️ Сменить адрес" if on else "➕ Задать адрес", _d("set", sid))
    app = ("📱 Приложение", _d("app", sid))
    await ui.render(target, "\n".join(text), ui.kb(
        ("🔄 Обновить сейчас", _d("upd", sid)) if on else None,
        # Новая подписка: сначала приложение (им и скачается), потом адрес
        *((addr, app) if on else (app, addr)),
        ("✏️ Название", _d("nm", sid)) if on else None,
        ("🧹 Серверы", _d("srv", sid)) if on and d.get("servers") else None,
        ("🕒 Обновление", _d("ev", sid)) if on else None,
        ("⚖️ Балансировщик", "xr:bal") if on and int(d.get("count") or 0) > 1 else None,
        ("🗑 Убрать", _d("off", sid)) if on else None,
        ui.back(back)))


@on("set")
async def _set(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    await ask.ask(cb, state, "xs_url", PROMPT, act.data("o", sid), sid=sid)


@ask.on("xs_url", secret=True)
async def _url(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    sid = ctx["sid"]
    url = "".join((msg.text or "").split())
    with contextlib.suppress(TelegramAPIError):
        await msg.delete()
    low = url.lower()
    # Ссылки приложений (happ://add/https://…) awg2 разбирает сам
    if not re.match(r"[a-z][a-z0-9+.-]*://.", low) or len(url) > 2048 or any(c in url for c in "\"\\"):
        await ask.retry(msg, state, ctx, "Нужен адрес подписки: https://…")
        return
    if low.startswith("http://"):
        # Адрес — только в памяти бота до ответа
        n = await ui.stash(state, "xshttp", [sid, url])
        await ui.confirm(msg, "⚠️ Адрес по <b>http</b>: подписку могут подменить по дороге и подсунуть свои "
                              "серверы. Лучше адрес https. Всё равно использовать?",
                         ("⚠️ Использовать http", act.data("http", n)), act.data("o", sid))
        return
    await jobs.start(msg, TITLE, "xray", "sub", sid, "set", stdin=url + "\n", back_to=act.data("o", sid))


@act("http")
async def _http(cb: CallbackQuery, state: FSMContext, n: str) -> None:
    snap = await ui.unstash(cb, state, "xshttp", n)
    if snap is None:
        await show(cb, state)
        return
    sid, url = snap
    await jobs.start(cb, TITLE, "xray", "sub", sid, "set", "insecure", stdin=url + "\n", back_to=act.data("o", sid))


@on("app")
async def _app(cb: ui.Target, state: FSMContext, sid: str, arg: str = "") -> None:
    r = await api.call("xray", "sub", sid, "status")
    if not r.ok or not isinstance(r.data, dict):
        await ui.render(cb, ui.fail(r, APP_TITLE), ui.kb(ui.back(act.data("o", sid))))
        return
    d = r.data
    text = [f"<b>📱 {APP_TITLE}</b>",
            "Провайдер отдаёт серверы только «своим» приложениям, остальным — заглушки или ошибку. "
            "Тулза представится выбранным приложением; «Авто» перебирает v2rayN, Happ (iOS), INCY и v2RayTun "
            "(Android), пока не придут серверы.",
            "",
            f"Сейчас: <b>{esc(d.get('app_label') or 'Авто')}</b>"]
    hdrs = [h for h in d.get("headers") or [] if h]
    if hdrs:
        text.append("<code>" + esc("\n".join(hdrs)) + "</code>")
    if d.get("hwid_id"):
        text.append(f"HWID: <code>{esc(d['hwid_id'])}</code>")
    text += ["", "<i>Happ, INCY и v2RayTun — с HWID, как настоящие: у каждого свой и постоянный, удаление "
                 "подписки его не сбрасывает — провайдер видит одно устройство.</i>"]
    cur = d.get("app") or "auto"
    await ui.render(cb, "\n".join(text), ui.kb(
        [(("✅ " if cur == k else "") + label, _d("ap", sid, k)) for label, k in APPS],
        (("✅ " if cur == "custom" else "") + "✍️ Свои заголовки", _d("hdr", sid)),
        ui.back(act.data("o", sid))))


# ── Серверы подписки: снять галочку — не выход; фильтр по имени ──
# Выбор копится в памяти бота (xs_pick: подписка, снятые теги, фильтр) и применяется
# одной задачей. «Применить» несёт отпечаток показанного выбора: бот перезапустился
# или выбор сменился на другом экране — не применяем, а показываем заново.
SRV_PAGE = 10


def _pick_id(pick: dict) -> str:
    return hashlib.sha1("\n".join([pick["flt"], *sorted(pick["skip"])]).encode()).hexdigest()[:8]


async def _pick(state: FSMContext, sid: str, d: dict, fresh: bool = False) -> dict:
    """Выбор для подписки sid; его нет (или fresh) — с текущего состояния d."""
    pick = (await state.get_data()).get("xs_pick") or {}
    if fresh or pick.get("sid") != sid:
        pick = {"sid": sid, "flt": d.get("filter") or "",
                "skip": [x["tag"] for x in d.get("servers") or []
                         if isinstance(x, dict) and x.get("tag") and x.get("skip")]}
        await state.update_data(xs_pick=pick)
    return pick


def _words(text: str) -> list[str]:
    return [w.strip().lower() for w in re.split(r"[,|]", text or "") if w.strip()]


async def _srv_screen(target: ui.Target, state: FSMContext, sid: str, page: int, fresh: bool = False) -> None:
    r = await api.call("xray", "sub", sid, "status")
    if not r.ok or not isinstance(r.data, dict):
        await ui.render(target, ui.fail(r, "Серверы подписки"), ui.kb(ui.back(act.data("o", sid))))
        return
    srvs = [x for x in r.data.get("servers") or [] if isinstance(x, dict) and x.get("tag")]
    pick = await _pick(state, sid, r.data, fresh)
    skip, flt = set(pick["skip"]), pick["flt"]
    words = _words(flt)
    hidden = [any(w in (x.get("name") or "").lower() for w in words) for x in srvs]
    kept = sum(1 for x, hid in zip(srvs, hidden) if x["tag"] not in skip and not hid)
    pages = max(1, -(-len(srvs) // SRV_PAGE))
    page = min(max(page, 0), pages - 1)
    text = [f"<b>🧹 Серверы подписки</b> · оставлено {kept} из {len(srvs)}",
            "Нажми на сервер — снять или вернуть. 🔍 — скрыт фильтром по имени.",
            f"Фильтр: <code>{esc(flt)}</code>" if flt else "Фильтр не задан",
            "", "<i>Снятые и скрытые не становятся выходами и не возвращаются при обновлении; клиенты на них — "
                "на выход по умолчанию. Изменения — по «💾 Применить».</i>"]
    if pages > 1:
        text.append(f"Страница {page + 1} из {pages}")
    rows = [(f"{'🔍' if hidden[i] else '⬜️' if srvs[i]['tag'] in skip else '✅'} {srvs[i].get('name') or srvs[i]['tag']}",
             _d("sk", sid, f"{i}.{page}")) for i in range(page * SRV_PAGE, min(len(srvs), (page + 1) * SRV_PAGE))]
    await ui.render(target, "\n".join(text), ui.kb(
        rows,
        ("◀️ Пред.", _d("srv", sid, str(page - 1))) if page > 0 else None,
        ("След. ▶️", _d("srv", sid, str(page + 1))) if page < pages - 1 else None,
        ("🔤 Фильтр", _d("skf", sid)), ("💾 Применить", _d("ska", sid, _pick_id(pick))),
        ui.back(act.data("o", sid))))


@on("srv")
async def _srv(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    # Без страницы — вход с экрана подписки: выбор с текущего состояния
    await _srv_screen(cb, state, sid, int(arg) if arg.isdigit() else 0, fresh=not arg)


@on("sk")
async def _sk(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    i, _, page = arg.partition(".")
    r = await api.call("xray", "sub", sid, "status")
    srvs = r.data.get("servers") or [] if r.ok and isinstance(r.data, dict) else []
    if i.isdigit() and int(i) < len(srvs):
        tag = srvs[int(i)].get("tag")
        pick = await _pick(state, sid, r.data)
        await state.update_data(xs_pick={**pick, "skip": sorted(set(pick["skip"]) ^ {tag})})
    await _srv_screen(cb, state, sid, int(page) if page.isdigit() else 0)


@on("skf")
async def _skf(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    await ask.ask(cb, state, "xs_flt", "Пришли части имени через запятую — такие серверы скрыть, например: "
                                       "<code>Белые списки, торрент</code>. Без регистра.", _d("srv", sid, "0"),
                  buttons=[("↩️ Без фильтра", _d("skr", sid))], sid=sid)


async def _set_filter(target: ui.Target, state: FSMContext, sid: str, flt: str) -> None:
    r = await api.call("xray", "sub", sid, "status")
    if r.ok and isinstance(r.data, dict):       # нет — ошибку покажет экран
        await state.update_data(xs_pick={**await _pick(state, sid, r.data), "flt": flt})
    await _srv_screen(target, state, sid, 0)


@ask.on("xs_flt")
async def _skf_text(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    sid = ctx["sid"]
    v = " ".join((msg.text or "").split())
    if len(v) > 200:
        await ask.retry(msg, state, ctx, "Фильтр — не длиннее 200 знаков")
        return
    await _set_filter(msg, state, sid, v)


@on("skr")
async def _skr(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    await _set_filter(cb, state, sid, "")


@on("ska")
async def _ska(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    pick = (await state.get_data()).get("xs_pick") or {}
    if pick.get("sid") != sid or _pick_id(pick) != arg:
        await cb.answer("Выбор на этом экране устарел — проверь и примени ещё раз", show_alert=True)
        await _srv_screen(cb, state, sid, 0)
        return
    stdin = pick["flt"] + "\n" + "".join(t + "\n" for t in pick["skip"])
    await state.update_data(xs_pick={})
    await jobs.start(cb, "Подписка: серверы", "xray", "sub", sid, "skip", stdin=stdin, back_to=act.data("o", sid))


# Как часто обновлять: как велит подписка, 1…24 ч или только вручную
EVERY = (("🤖 Авто", "auto"), ("1 ч", "1"), ("3 ч", "3"), ("6 ч", "6"), ("12 ч", "12"), ("24 ч", "24"),
         ("✋ Вручную", "0"))


@on("ev")
async def _ev(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    if arg:
        if arg not in {v for _, v in EVERY}:
            await screen(cb, sid=sid)
            return
        r = await api.call("xray", "sub", sid, "every", arg)
        await screen(cb, "" if r.ok else ui.fail(r, "Обновление"), sid=sid)
        return
    r = await api.call("xray", "sub", sid, "status")
    d = r.data if r.ok and isinstance(r.data, dict) else {}
    cur = str(d.get("every_set") or "auto")
    ev = int(d.get("every") or 0)
    await ui.render(cb, "<b>🕒 Как часто обновлять подписку</b>\n"
                        f"Сейчас: <b>{'раз в %d ч' % ev if ev else 'только вручную'}</b>"
                        + (" — как велит подписка" if cur == "auto" else "") + "\n\n"
                        "<i>«Авто» — как велит сама подписка (заголовок profile-update-interval), без него — раз в 6 ч. "
                        "«Вручную» — только кнопкой «🔄 Обновить сейчас».</i>",
                    ui.kb([(("✅ " if cur == v else "") + label, _d("ev", sid, v)) for label, v in EVERY],
                          ui.back(act.data("o", sid))))


@on("nm")
async def _nm(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    await ask.ask(cb, state, "xs_name", "Пришли название подписки — до 32 знаков. Его видно в Обзоре и в "
                                        "выборе выхода клиенту.", act.data("o", sid), sid=sid,
                  buttons=[("↩️ Как в подписке", _d("nmr", sid))])


@ask.on("xs_name")
async def _nm_text(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    sid = ctx["sid"]
    v = " ".join((msg.text or "").split())
    if not v or len(v) > 32:
        await ask.retry(msg, state, ctx, "Название — от 1 до 32 знаков")
        return
    r = await api.call("xray", "sub", sid, "name", v)
    await screen(msg, "" if r.ok else ui.fail(r, "Название"), sid=sid)


@on("nmr")
async def _nm_reset(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    r = await api.call("xray", "sub", sid, "name", "")
    await screen(cb, "" if r.ok else ui.fail(r, "Название"), sid=sid)


async def _is_set(sid: str) -> bool:
    r = await api.call("xray", "sub", sid, "status")
    return bool(r.ok and isinstance(r.data, dict) and r.data.get("set"))


@on("ap")
async def _ap(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    if arg not in {k for _, k in APPS}:
        await screen(cb, sid=sid)
        return
    if not await _is_set(sid):
        # Подписки ещё нет — приложение только запоминается, сразу
        r = await api.call("xray", "sub", sid, "app", arg)
        if not r.ok:
            await ui.render(cb, ui.fail(r, APP_TITLE), ui.kb(ui.back(_d("app", sid))))
            return
        await _app(cb, state, sid)
        return
    await jobs.start(cb, APP_TITLE, "xray", "sub", sid, "app", arg, back_to=act.data("o", sid))


@on("hdr")
async def _hdr(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    await ask.ask(cb, state, "xs_hdr", HDR_PROMPT, _d("app", sid), sid=sid)


@ask.on("xs_hdr", secret=True)
async def _hdr_text(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    sid = ctx["sid"]
    text = (msg.text or "").strip()
    with contextlib.suppress(TelegramAPIError):
        await msg.delete()
    if ":" not in text or len(text) > 8000:
        await ask.retry(msg, state, ctx, "Нужны строки «Имя: значение», например <code>User-Agent: Happ/5.5.0</code>")
        return
    if not await _is_set(sid):
        r = await api.call("xray", "sub", sid, "app", "custom", stdin=text + "\n")
        if not r.ok:
            await ask.retry(msg, state, ctx, r.message or "Заголовки не приняты")
            return
        await _app(msg, state, sid)
        return
    await jobs.start(msg, APP_TITLE, "xray", "sub", sid, "app", "custom", stdin=text + "\n", back_to=act.data("o", sid))


@on("upd")
async def _upd(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    await jobs.start(cb, "Обновление подписки", "xray", "sub", sid, "update", back_to=act.data("o", sid))


@on("off")
async def _off(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    r = await api.call("xray", "sub", sid, "status")
    if r.ok and isinstance(r.data, dict) and r.data.get("only"):
        # Туннель держится только на подписке — убрать её можно только вместе с ним
        await ui.confirm(cb, "Убрать подписку? Туннель Xray держится только на её серверах — он выключится, "
                             "клиенты пойдут напрямую. Включить снова — со своим выходом (ссылкой) или новой подпиской.",
                         ("🗑 Убрать и выключить", _d("offok", sid, "down")), act.data("o", sid))
        return
    await ui.confirm(cb, "Убрать подписку? Её серверы уйдут из выходов Xray, клиенты, закреплённые за ними, — на "
                         "выход по умолчанию. Свои выходы останутся.",
                     ("🗑 Убрать", _d("offok", sid)), act.data("o", sid))


@on("offok")
async def _off_ok(cb: CallbackQuery, state: FSMContext, sid: str, arg: str) -> None:
    await jobs.start(cb, "Подписка убирается", "xray", "sub", sid, "off", *(["down"] if arg == "down" else []),
                     back_to=act.data())
