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
import re
import time

from aiogram import Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from .. import api, ask, jobs, ui
from ..ui import esc

router = Router()
act = ui.Actions(router, "xs")
TITLE = "Подписка Xray"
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


async def _sid(state: FSMContext) -> str:
    """Номер подписки, которая открыта (1…9)."""
    v = str((await state.get_data()).get("xs_id") or "1")
    return v if re.fullmatch(r"[1-9]", v) else "1"


@act()
async def show(cb: CallbackQuery, state: FSMContext, arg: str = "") -> None:
    """Подписки списком; ни одной — сразу экран новой."""
    await state.update_data(xs_pending="")          # http-адрес, не подтверждённый, — забыть
    r = await api.call("xray", "sub", "list")
    d = r.data if r.ok and isinstance(r.data, dict) else {}
    subs = [x for x in d.get("subs") or [] if isinstance(x, dict) and x.get("id")]
    nxt = str(d.get("next") or "")
    if not subs:
        await state.update_data(xs_id=nxt if re.fullmatch(r"[1-9]", nxt) else "1")
        await screen(cb, sid=await _sid(state), back="xr")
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
    await state.update_data(xs_id=arg if re.fullmatch(r"[1-9]", arg) else "1", xs_pending="")
    await screen(cb, sid=await _sid(state))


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
    addr = ("✏️ Сменить адрес" if on else "➕ Задать адрес", act.data("set"))
    app = ("📱 Приложение", act.data("app"))
    await ui.render(target, "\n".join(text), ui.kb(
        ("🔄 Обновить сейчас", act.data("upd")) if on else None,
        # Новая подписка: сначала приложение (им и скачается), потом адрес
        *((addr, app) if on else (app, addr)),
        ("✏️ Название", act.data("nm")) if on else None,
        ("🧹 Серверы", act.data("srv")) if on and d.get("servers") else None,
        ("🕒 Обновление", act.data("ev")) if on else None,
        ("⚖️ Балансировщик", "xr:bal") if on and int(d.get("count") or 0) > 1 else None,
        ("🗑 Убрать", act.data("off")) if on else None,
        ui.back(back)))


@act("set")
async def _set(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ask.ask(cb, state, "xs_url", PROMPT, act.data("o", await _sid(state)))


@ask.on("xs_url")
async def _url(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    sid = await _sid(state)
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
        await state.update_data(xs_pending=url)
        await ui.confirm(msg, "⚠️ Адрес по <b>http</b>: подписку могут подменить по дороге и подсунуть свои "
                              "серверы. Лучше адрес https. Всё равно использовать?",
                         ("⚠️ Использовать http", act.data("http")), act.data("o", await _sid(state)))
        return
    await jobs.start(msg, TITLE, "xray", "sub", sid, "set", stdin=url + "\n", back_to=act.data("o", sid))


@act("http")
async def _http(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    sid = await _sid(state)
    url = str((await state.get_data()).get("xs_pending") or "")
    await state.update_data(xs_pending="")
    if not url:
        await screen(cb, sid=sid)
        return
    await jobs.start(cb, TITLE, "xray", "sub", sid, "set", "insecure", stdin=url + "\n", back_to=act.data("o", sid))


@act("app")
async def _app(cb: ui.Target, state: FSMContext, arg: str) -> None:
    sid = await _sid(state)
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
        [(("✅ " if cur == k else "") + label, act.data("ap", k)) for label, k in APPS],
        (("✅ " if cur == "custom" else "") + "✍️ Свои заголовки", act.data("hdr")),
        ui.back(act.data("o", sid))))


# ── Серверы подписки: снять галочку — не выход; фильтр по имени ──
# Выбор копится в памяти бота (xs_skip, xs_flt) и применяется одной задачей.
SRV_PAGE = 10


def _words(text: str) -> list[str]:
    return [w.strip().lower() for w in re.split(r"[,|]", text or "") if w.strip()]


async def _srv_screen(target: ui.Target, state: FSMContext, page: int) -> None:
    sid = await _sid(state)
    r = await api.call("xray", "sub", sid, "status")
    if not r.ok or not isinstance(r.data, dict):
        await ui.render(target, ui.fail(r, "Серверы подписки"), ui.kb(ui.back(act.data("o", sid))))
        return
    srvs = [x for x in r.data.get("servers") or [] if isinstance(x, dict) and x.get("tag")]
    data = await state.get_data()
    skip, flt = set(data.get("xs_skip") or []), data.get("xs_flt")
    flt = (r.data.get("filter") or "") if flt is None else flt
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
             act.data("sk", f"{i}.{page}")) for i in range(page * SRV_PAGE, min(len(srvs), (page + 1) * SRV_PAGE))]
    await ui.render(target, "\n".join(text), ui.kb(
        rows,
        ("◀️ Пред.", act.data("srv", str(page - 1))) if page > 0 else None,
        ("След. ▶️", act.data("srv", str(page + 1))) if page < pages - 1 else None,
        ("🔤 Фильтр", act.data("skf")), ("💾 Применить", act.data("ska")),
        ui.back(act.data("o", sid))))


@act("srv")
async def _srv(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    sid = await _sid(state)
    if not arg:            # вход с экрана подписки — выбор с текущего состояния
        r = await api.call("xray", "sub", sid, "status")
        srvs = r.data.get("servers") or [] if r.ok and isinstance(r.data, dict) else []
        await state.update_data(xs_skip=[x["tag"] for x in srvs if isinstance(x, dict) and x.get("skip")], xs_flt=None)
    await _srv_screen(cb, state, int(arg) if arg.isdigit() else 0)


@act("sk")
async def _sk(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    sid = await _sid(state)
    i, _, page = arg.partition(".")
    r = await api.call("xray", "sub", sid, "status")
    srvs = r.data.get("servers") or [] if r.ok and isinstance(r.data, dict) else []
    if i.isdigit() and int(i) < len(srvs):
        tag = srvs[int(i)].get("tag")
        skip = set((await state.get_data()).get("xs_skip") or [])
        skip.symmetric_difference_update({tag})
        await state.update_data(xs_skip=sorted(skip))
    await _srv_screen(cb, state, int(page) if page.isdigit() else 0)


@act("skf")
async def _skf(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ask.ask(cb, state, "xs_flt", "Пришли части имени через запятую — такие серверы скрыть, например: "
                                       "<code>Белые списки, торрент</code>. Без регистра.", act.data("srv", "0"),
                  buttons=[("↩️ Без фильтра", act.data("skr"))])


@ask.on("xs_flt")
async def _skf_text(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    v = " ".join((msg.text or "").split())
    if len(v) > 200:
        await ask.retry(msg, state, ctx, "Фильтр — не длиннее 200 знаков")
        return
    await state.update_data(xs_flt=v)
    await _srv_screen(msg, state, 0)


@act("skr")
async def _skr(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await state.update_data(xs_flt="")
    await _srv_screen(cb, state, 0)


@act("ska")
async def _ska(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    sid = await _sid(state)
    data = await state.get_data()
    flt = data.get("xs_flt")
    if flt is None:
        r = await api.call("xray", "sub", sid, "status")
        flt = (r.data.get("filter") or "") if r.ok and isinstance(r.data, dict) else ""
    stdin = flt + "\n" + "".join(t + "\n" for t in data.get("xs_skip") or [])
    await state.update_data(xs_skip=None, xs_flt=None)
    await jobs.start(cb, "Подписка: серверы", "xray", "sub", sid, "skip", stdin=stdin, back_to=act.data("o", sid))


# Как часто обновлять: как велит подписка, 1…24 ч или только вручную
EVERY = (("🤖 Авто", "auto"), ("1 ч", "1"), ("3 ч", "3"), ("6 ч", "6"), ("12 ч", "12"), ("24 ч", "24"),
         ("✋ Вручную", "0"))


@act("ev")
async def _ev(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    sid = await _sid(state)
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
                    ui.kb([(("✅ " if cur == v else "") + label, act.data("ev", v)) for label, v in EVERY],
                          ui.back(act.data("o", sid))))


@act("nm")
async def _nm(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ask.ask(cb, state, "xs_name", "Пришли название подписки — до 32 знаков. Его видно в Обзоре и в "
                                        "выборе выхода клиенту.", act.data("o", await _sid(state)),
                  buttons=[("↩️ Как в подписке", act.data("nmr"))])


@ask.on("xs_name")
async def _nm_text(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    sid = await _sid(state)
    v = " ".join((msg.text or "").split())
    if not v or len(v) > 32:
        await ask.retry(msg, state, ctx, "Название — от 1 до 32 знаков")
        return
    r = await api.call("xray", "sub", sid, "name", v)
    await screen(msg, "" if r.ok else ui.fail(r, "Название"), sid=sid)


@act("nmr")
async def _nm_reset(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    sid = await _sid(state)
    r = await api.call("xray", "sub", sid, "name", "")
    await screen(cb, "" if r.ok else ui.fail(r, "Название"), sid=sid)


async def _is_set(sid: str) -> bool:
    r = await api.call("xray", "sub", sid, "status")
    return bool(r.ok and isinstance(r.data, dict) and r.data.get("set"))


@act("ap")
async def _ap(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    sid = await _sid(state)
    if arg not in {k for _, k in APPS}:
        await screen(cb, sid=sid)
        return
    if not await _is_set(sid):
        # Подписки ещё нет — приложение только запоминается, сразу
        r = await api.call("xray", "sub", sid, "app", arg)
        if not r.ok:
            await ui.render(cb, ui.fail(r, APP_TITLE), ui.kb(ui.back(act.data("app"))))
            return
        await _app(cb, state, "")
        return
    await jobs.start(cb, APP_TITLE, "xray", "sub", sid, "app", arg, back_to=act.data("o", sid))


@act("hdr")
async def _hdr(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ask.ask(cb, state, "xs_hdr", HDR_PROMPT, act.data("app"))


@ask.on("xs_hdr")
async def _hdr_text(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    sid = await _sid(state)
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
        await _app(msg, state, "")
        return
    await jobs.start(msg, APP_TITLE, "xray", "sub", sid, "app", "custom", stdin=text + "\n", back_to=act.data("o", sid))


@act("upd")
async def _upd(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    sid = await _sid(state)
    await jobs.start(cb, "Обновление подписки", "xray", "sub", sid, "update", back_to=act.data("o", sid))


@act("off")
async def _off(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    sid = await _sid(state)
    r = await api.call("xray", "sub", sid, "status")
    if r.ok and isinstance(r.data, dict) and r.data.get("only"):
        # Туннель держится только на подписке — убрать её можно только вместе с ним
        await ui.confirm(cb, "Убрать подписку? Туннель Xray держится только на её серверах — он выключится, "
                             "клиенты пойдут напрямую. Включить снова — со своим выходом (ссылкой) или новой подпиской.",
                         ("🗑 Убрать и выключить", act.data("offok", "down")), act.data("o", sid))
        return
    await ui.confirm(cb, "Убрать подписку? Её серверы уйдут из выходов Xray, клиенты, закреплённые за ними, — на "
                         "выход по умолчанию. Свои выходы останутся.", ("🗑 Убрать", act.data("offok")), act.data("o", sid))


@act("offok")
async def _off_ok(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    sid = await _sid(state)
    await jobs.start(cb, "Подписка убирается", "xray", "sub", sid, "off", *(["down"] if arg == "down" else []), back_to=act.data())
