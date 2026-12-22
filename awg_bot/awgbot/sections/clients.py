"""Клиенты AWG: список, карточка, конфиг и QR, срок, мимикрия, туннели,
заметки и мониторинг, массовое создание, экспорт."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
import string
import time

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, FSInputFile, Message

from .. import api, ask, media, share, store, ui, webapp
from . import entries
from ..ui import esc

router = Router()
act = ui.Actions(router, "cl")

PAGE = 20
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
EXPIRES = [("1 час", "+1h"), ("1 день", "+1d"), ("7 дней", "+7d"), ("30 дней", "+30d")]
LEVELS = [("Цепочка I1-I5", "3"), ("Только I1", "2")]


# ── Данные ────────────────────────────────────────────────
async def clients() -> list[dict] | None:
    r = await api.call("clients", "list")
    return r.data if r.ok and isinstance(r.data, list) else None


async def client(name: str) -> dict | None:
    return next((c for c in await clients() or [] if c["name"] == name), None)


def icon(c: dict) -> str:
    if c.get("blocked"):
        return "🚫"
    return "🟢" if c.get("online") else "⚪️"


# Сортировка списка: по активности — сначала онлайн, затем кто был недавно,
# неподключавшиеся и заблокированные в конце; по имени — без учёта регистра.
SORTS = {"activity": "по активности", "name": "по имени"}


def usable(rows: list[dict]) -> tuple[list[dict], int]:
    """Клиенты, чьё имя влезает в callback_data и не ломает его разбор, и
    сколько отсеяно. awg2 даёт только [A-Za-z0-9_-]{1,32}, но конфиг старого
    бота или правленный руками может нести любое имя: одно такое имя иначе
    валило весь список ошибкой «callback_data длиннее 64 байт»."""
    good = [c for c in rows if not c.get("name") or NAME_RE.fullmatch(c["name"])]
    return good, len(rows) - len(good)


def odd_note(n: int) -> str:
    return f"\n\n⚠️ Ещё {n} с нестандартным именем — только через меню awg2" if n else ""


def sort_rows(rows: list[dict], mode: str) -> list[dict]:
    if mode == "name":
        return sorted(rows, key=lambda c: c["name"].lower())
    return sorted(rows, key=lambda c: (bool(c.get("blocked")), not c.get("online"),
                                       -(c.get("handshake") or 0), c["name"].lower()))


BLOCKED_WORD = {"traffic": "заблокирован: исчерпан лимит трафика",
                "meta": "заблокирован: повреждена метка срока или лимита"}


def seen(c: dict) -> str:
    if c.get("blocked"):
        return BLOCKED_WORD.get(c.get("blocked_by"), "заблокирован: срок истёк")
    if c.get("online"):
        return f"онлайн ({ui.fmt_dur(c.get('ago'))} назад)"
    if c.get("handshake"):
        return f"был {ui.fmt_dur(c.get('ago'))} назад"
    return "не подключался"


# ── Отправка конфига ──────────────────────────────────────
async def send_config(bot: Bot, chat_id: int, name: str) -> bool:
    """Файл конфига и QR — для импорта в AmneziaVPN / AmneziaWG. Ошибка
    становится экраном; False — файлов нет."""
    r = await api.call("client", "conf", name)
    if not r.ok or not isinstance(r.data, dict):
        await ui.show_new(bot, chat_id, ui.fail(r, f"Конфиг {name}"), ui.kb(ui.back("cl")))
        return False
    text, path = r.data.get("text") or "", r.data.get("file") or f"{name}.conf"
    png = media.qr_png(text)
    caption = f"📄 <b>{esc(name)}</b> — импорт в AmneziaVPN / AmneziaWG"
    if not png:
        caption += f"\nℹ️ {len(text.encode())} байт — в читаемый QR не влезает, импортируй файлом"
    await bot.send_document(chat_id, BufferedInputFile(text.encode(), filename=os.path.basename(path)),
                            caption=caption)
    if png:
        await bot.send_photo(chat_id, BufferedInputFile(png, filename=f"{name}.png"),
                             caption=f"🔳 {esc(name)} — сканируй в AmneziaVPN")
    return True


# ── Список ────────────────────────────────────────────────
@act()
async def show_list(cb: CallbackQuery, state: FSMContext, arg: str = "0") -> None:
    await list_screen(cb, int(arg) if arg.isdigit() else 0)


@act("p")
async def _page(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await list_screen(cb, int(arg) if arg.isdigit() else 0)


async def list_screen(target: ui.Target, page: int = 0) -> None:
    r = await api.call("clients", "list")
    if not r.ok or not isinstance(r.data, list):
        await ui.render(target, ui.fail(r, "Клиенты"), ui.kb(ui.back()))
        return
    mode = store.setting("clients_sort", "activity")
    good, odd = usable(r.data)
    rows: list[dict] = sort_rows(good, mode)
    online = sum(1 for c in rows if c.get("online"))
    blocked = sum(1 for c in rows if c.get("blocked"))
    expired = sum(1 for c in rows if expired_block(c))
    pages = max(1, (len(rows) + PAGE - 1) // PAGE)
    page = min(max(page, 0), pages - 1)
    text = (f"<b>👥 Клиенты: {len(rows)}</b> · 🟢 {online} онлайн"
            + (f" · 🚫 {blocked} заблок." if blocked else "")
            + ("\n\nКлиентов пока нет." if not rows else
               f"\nСортировка: {SORTS.get(mode, mode)}\n\n🟢 онлайн · ⚪️ офлайн · 🚫 заблокирован · 🔔 мониторинг")
            + odd_note(odd))
    notes = store.notes()
    buttons: list[ui.Button] = []
    for c in rows[page * PAGE:(page + 1) * PAGE]:
        bell = " 🔔" if store.MONITOR_TAG in notes.get(c["name"], "").lower() else ""
        label = f"{icon(c)} {c['name'] or '(без имени)'}{bell}"
        # По активности — и давность, если влезает в полстроки
        if mode == "activity" and c.get("handshake") and not c.get("blocked"):
            with_ago = f"{label} · {ui.fmt_dur(c.get('ago'))}"
            label = with_ago if ui.width(with_ago) <= ui.WIDE else label
        buttons.append((label, act.data("v", c["name"])))
    nav: list[ui.Button] = []
    if page > 0:
        nav.append((f"◀️ Стр. {page}", act.data("p", str(page - 1))))
    if page < pages - 1:
        nav.append((f"Стр. {page + 2} ▶️", act.data("p", str(page + 1))))
    other = "name" if mode == "activity" else "activity"
    await ui.render(target, text, ui.kb(
        buttons, nav,
        ("➕ Добавить", act.data("add")),
        ("➕ Несколько", act.data("bulk")),
        (f"🔃 {SORTS[other].capitalize()}", act.data("sort", other)) if len(rows) > 1 else None,
        ("📊 Трафик", act.data("activity")) if rows else None,
        ("📦 Экспорт zip", act.data("export")) if rows else None,
        ("🗑 Удалить…", act.data("dsel")) if rows else None,
        ("🧹 Истёкшие", act.data("purge")) if expired else None,
        ui.back()))


@act("sort")
async def _sort(cb: CallbackQuery, state: FSMContext, mode: str) -> None:
    store.set_setting("clients_sort", mode if mode in SORTS else "activity")
    await list_screen(cb)


ACTIVITY_MAX = 3600          # текст одной страницы «Трафика»: с шапкой — в лимит Telegram


@act("activity")
async def _activity(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    rows = await clients()
    if rows is None:
        await ui.render(cb, "❌ Список клиентов не получен", ui.kb(ui.back("cl")))
        return
    lines = []
    for c in sorted(rows, key=lambda x: (not x.get("online"), -(x.get("handshake") or 0))):
        lines.append(f"{icon(c)} <b>{esc(c['name'])}</b> <code>{c['ip']}</code>\n"
                     f"    {seen(c)} · ↓{ui.fmt_bytes(c.get('rx'))} ↑{ui.fmt_bytes(c.get('tx'))}"
                     + (f" · месяц {ui.fmt_bytes(c['month'])}" if c.get("month") else "")
                     + (f"\n    📶 {limit_text(c)}" if c.get("limit") else "")
                     + (f"\n    ⏳ {ui.fmt_expire(c['expires'])}" if c.get("expires") and not c.get("blocked") else ""))
    # Страницы — по объёму текста, а не по числу клиентов: у кого лимит и срок,
    # тот длиннее. Срез одним сообщением прятал всех после ~50-го
    pages: list[list[str]] = [[]]
    size = 0
    for line in lines:
        if pages[-1] and size + len(line) > ACTIVITY_MAX:
            pages.append([])
            size = 0
        pages[-1].append(line)
        size += len(line) + 1
    page = min(int(arg) if arg.isdigit() else 0, len(pages) - 1)
    text = ("<b>📊 Активность и трафик</b>"
            + (f" · стр. {page + 1} из {len(pages)}" if len(pages) > 1 else "") + "\n\n" + "\n".join(pages[page]))
    nav: list[ui.Button] = []
    if page > 0:
        nav.append((f"◀️ Стр. {page}", act.data("activity", str(page - 1))))
    if page < len(pages) - 1:
        nav.append((f"Стр. {page + 2} ▶️", act.data("activity", str(page + 1))))
    await ui.render(cb, text, ui.kb(("🔄 Обновить", act.data("activity", str(page))),
                                    ("📈 По дням", act.data("tsrv")), nav, ui.back("cl")))


@act("export")
async def _export(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await cb.answer("Собираю архив…")
    r = await api.call("clients", "export")
    if not r.ok or not isinstance(r.data, dict):
        await ui.render(cb, ui.fail(r, "Экспорт"), ui.kb(ui.back("cl")))
        return
    try:
        await ui.chat_of(cb).answer_document(FSInputFile(r.data["file"]),
                                             caption="📦 Все конфиги клиентов")
    finally:
        with contextlib.suppress(OSError):          # в архиве приватные ключи — на сервере не копим
            os.unlink(r.data["file"])


def expired_block(c: dict) -> bool:
    """Заблокирован сроком: такие и удаляет «Истёкшие». Заблокированные за
    трафик остаются — они разблокируются сами в новом месяце, за повреждённые
    метки (meta) — после исправления метки."""
    return bool(c.get("blocked")) and c.get("blocked_by") == "expire"


@act("purge")
async def _purge(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ui.confirm(cb, "Удалить всех клиентов с истёкшим сроком? Их конфиги перестанут существовать.",
                     ("🗑 Да, удалить", act.data("purgeok")), "cl")


@act("purgeok")
async def _purge_ok(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    gone = [c["name"] for c in await clients() or [] if expired_block(c)]
    r = await api.call("clients", "purge-blocked")
    if r.ok:
        for n in gone:
            store.drop_note(n)
    await ui.result(cb, r, "Удаление клиентов с истёкшим сроком", "cl")


# ── Карточка ──────────────────────────────────────────────
# ── Маршрут ───────────────────────────────────────────────
# Клиентов везёт не больше одного туннеля. Показываем только работающий:
# списки выключенных туннелей хранятся, но на маршрут сейчас не влияют.
TUNNEL_NAMES = {"warp": "WARP", "xray": "Xray", "tun2socks": "tun2socks", "exits": "exit-ноды"}


# Подробности маршрута Xray и exit-нод — отдельным статусом. Статус туннеля,
# работавшего в прошлый раз, просим сразу вместе с «tunnels status»: оба
# попадают в один пакет — один запуск awg2, а не два подряд. Подсказка в
# настройках бота переживает его перезапуск; туннель сменился — второй вызов,
# как раньше, и подсказка новая.
_ROUTE_DETAIL = {"xray": ("xray", "status"), "exits": ("exits", "status")}
SUB_RE = re.compile(r"^sub[2-9]?_")                 # теги серверов подписок Xray: sub_…, sub2_…


async def active_route() -> dict:
    """Работающий туннель: {"kind": warp|xray|tun2socks|exits|"", для exits —
    mode (all|peers) и nodes}."""
    hint = store.setting("route_hint")
    detail: dict | None = None
    if hint in _ROUTE_DETAIL:
        t, detail = await asyncio.gather(api.data("tunnels", "status", default={}),
                                         api.data(*_ROUTE_DETAIL[hint], default={}))
    else:
        t = await api.data("tunnels", "status", default={})
    t = t or {}
    kind = next((k for k in ("warp", "xray", "tun2socks", "exits") if t.get(k) == "up"), "")
    if t and kind != hint:
        store.set_setting("route_hint", kind)
    route = {"kind": kind}
    if kind in _ROUTE_DETAIL and kind != hint:
        detail = await api.data(*_ROUTE_DETAIL[kind], default={})
    d = detail or {}
    if kind == "exits":
        route.update(mode=d.get("mode") or "all", nodes=[n["name"] for n in d.get("nodes") or []])
    elif kind == "xray":
        # Имена выходов (у серверов подписки — из неё) и название подписки: её
        # серверы на экранах — одной группой
        outs = [o for o in d.get("outs") or [] if isinstance(o, dict) and o.get("tag")]
        names = {o["tag"]: o["name"] for o in outs if o.get("name")}
        # Последняя проверка выходов: мс через выход (0 — не ответил); непроверенных нет
        ms = {o["tag"]: int(o.get("ms") or 0) for o in outs if o.get("at")}
        # Подписки: номер, начало тегов, название — серверы каждой одной кнопкой
        subs = [{"id": str(x.get("id")), "pfx": str(x.get("pfx") or ""), "name": str(x.get("name") or "")}
                for x in d.get("subs") or [] if isinstance(x, dict) and x.get("pfx")]
        route.update(tags=list(d.get("tags") or []), main=d.get("main") or "", per_client=bool(d.get("per_client")),
                     names=names, sub_name=str(d.get("sub_name") or ""), ms=ms, subs=subs)
    return route


def xray_label(route: dict, tag: str) -> str:
    """Имя выхода Xray с итогом проверки: «🇩🇪 Германия · 120 мс» / «… · ✕»."""
    name = (route.get("names") or {}).get(tag) or tag
    ms = (route.get("ms") or {}).get(tag)
    return name if ms is None else f"{name} · {ms} мс" if ms > 0 else f"{name} · ✕"


def xray_main(route: dict) -> str:
    """«выход по умолчанию: nl» / «балансировщик»; у сервера подписки — его имя."""
    m = route.get("main") or ""
    return "балансировщик" if m == "balancer" else (route.get("names") or {}).get(m) or m


def exit_of(c: dict, route: dict) -> str:
    """Выход клиента через exit-ноды: off | shared | имя ноды. В режиме
    «все клиенты» все идут через общий выход, список не действует."""
    if route.get("mode") != "peers" or c.get("exit") is None:
        return "shared"
    return c["exit"]


def route_of(c: dict, route: dict) -> str:
    kind = route.get("kind")
    if not kind:
        return "напрямую"
    if kind == "xray" and c.get("xray") is not False and c.get("xray_out"):
        return f"через Xray, выход {(route.get('names') or {}).get(c['xray_out']) or c['xray_out']}"
    if kind in ("warp", "xray"):
        on = c.get(kind) is not False
        return f"через {TUNNEL_NAMES[kind]}" if on else f"напрямую ({TUNNEL_NAMES[kind]} — для других)"
    if kind == "tun2socks":
        return "через tun2socks"
    ex = exit_of(c, route)
    return {"off": "напрямую (exit-ноды — для других)", "shared": "exit-ноды, общий выход"}.get(ex, f"exit-нода {ex}")


PERIOD = {"month": "за месяц", "total": "всего"}


def limit_text(c: dict) -> str:
    """«12.3 ГБ из 50.0 ГБ за месяц (25%)» или пусто."""
    if not c.get("limit"):
        return ""
    used, lim = int(c.get("used") or 0), int(c["limit"])
    return (f"{ui.fmt_bytes(used)} из {ui.fmt_bytes(lim)} {PERIOD.get(c.get('period') or '', '')}"
            f" ({min(999, used * 100 // max(lim, 1))}%)")


def speed_text(c: dict) -> str:
    """«20 Мбит/с», «🐢 2 Мбит/с — лимит исчерпан» или пусто."""
    sp, slow = c.get("speed"), c.get("limit_slow")
    if c.get("slowed") and slow and not (sp and sp < slow):
        return f"🐢 {slow} Мбит/с — лимит трафика исчерпан"
    return f"{sp} Мбит/с" if sp else ""


def entry_text(c: dict, ents: list[dict] | None) -> str:
    """«Вход: …» — только когда точки входа есть или клиент на входе."""
    named = [e for e in ents or [] if e.get("name")]
    if not named and not c.get("entry"):
        return ""
    e = next((e for e in ents or [] if e.get("name") == (c.get("entry") or "")), None)
    addr = f" — <code>{esc(e['addr'])}</code>" if e and e.get("addr") else ""
    return f"Вход: {'«' + esc(c['entry']) + '»' if c.get('entry') else 'напрямую'}{addr}"


def card_text(c: dict, route: dict, ents: list[dict] | None = None) -> str:
    name = c["name"]
    note = store.strip_tag(store.note(name))
    month = c.get("month")
    return "\n".join(filter(None, [
        f"<b>👤 {esc(name)}</b>",
        "",
        f"IP: <code>{c['ip']}</code>",
        f"Статус: {icon(c)} {seen(c)}",
        f"Трафик: ↓{ui.fmt_bytes(c.get('rx'))} ↑{ui.fmt_bytes(c.get('tx'))}"
        + (f" · за месяц {ui.fmt_bytes(month)}, сегодня {ui.fmt_bytes(c.get('today'))}" if month is not None else ""),
        f"Лимит: {limit_text(c)}" + (f" · исчерпал — 🐢 до {c['limit_slow']} Мбит/с" if c.get("limit_slow") else "")
        if c.get("limit") else "",
        f"Скорость: {speed_text(c)}" if speed_text(c) else "",
        f"Адрес клиента: <code>{esc(c['endpoint'].rsplit(':', 1)[0])}</code>" if c.get("endpoint") else "",
        f"Срок: {ui.fmt_expire(c.get('expires'))}",
        f"Мимикрия: {esc(c['mimicry']) if c.get('mimicry') not in (None, '', 'none') else 'без I1-I5'}"
        if not c.get("amnezia") else "",
        f"Маршрут: {esc(route_of(c, route))}",
        entry_text(c, ents),
        ("🐳 Перенесён из Amnezia" + (f" («{esc(c['amnezia'])}»)" if c["amnezia"] != name else "")
         + " — конфиг есть только у самого клиента, в Тулзе его можно перевыпустить") if c.get("amnezia") else "",
        f"Заметка: {esc(note)}" if note else "",
        f"Мониторинг: {'🔔 вкл' if store.monitored(name) else '🔕 выкл'}",
    ]))


async def card(target: ui.Target, name: str) -> None:
    rows, route, ents = await asyncio.gather(clients(), active_route(), entries.entries())
    if rows is None:                                # awg2 не ответил — это не «клиента нет»
        await ui.render(target, "❌ Список клиентов не получен: awg2 не ответил. Попробуй ещё раз.",
                        ui.kb(("🔄 Повторить", act.data("v", name)), ui.back("cl")))
        return
    c = next((x for x in rows if x["name"] == name), None)
    if c is None:
        await ui.render(target, f"Клиента <b>{esc(name)}</b> нет.", ui.kb(ui.back("cl")))
        return
    mon = store.monitored(name)
    imported = bool(c.get("amnezia"))
    has_entries = any(e.get("name") for e in ents or []) or bool(c.get("entry"))
    await ui.render(target, card_text(c, route, ents), ui.kb(
        ("📄 Конфиг и QR", act.data("conf", name)) if not imported else None,
        ("🔗 Ссылка 5 мин", act.data("shr", name)) if not imported else None,
        ("🔁 Перевыпустить конфиг", act.data("rei", name)) if imported else None,
        ("✏️ Переименовать", act.data("ren", name)),
        ("⏳ Срок действия", act.data("exp", name)),
        ("📶 Лимит трафика", act.data("lim", name)),
        ("🚀 Скорость", act.data("spd", name)),
        ("📊 Трафик по дням", act.data("tday", name)),
        ("🎭 Мимикрия", act.data("mim", name)) if not imported else None,
        ("🌐 Маршрут", act.data("tun", name)) if route["kind"] in ("warp", "xray", "exits") else None,
        ("📍 Вход", act.data("ent", name)) if has_entries else None,
        ("📝 Заметка", act.data("note", name)),
        ("🔕 Мониторинг" if mon else "🔔 Мониторинг", act.data("mon", name)),
        ("🗑 Удалить", act.data("del", name)),
        ui.back("cl", "◀️ К списку")))


@act("v")
async def _view(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    await card(cb, name)


@act("conf")
async def _conf(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    await cb.answer()
    await send_config(cb.bot, ui.chat_of(cb).chat.id, name)  # type: ignore[arg-type]


@act("rei")
async def _reissue(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    await ui.confirm(cb, f"<b>🔁 Перевыпустить конфиг {esc(name)}</b>\n\nКлиенту — новый ключ и новый конфиг с QR. "
                         "Адрес, сроки, лимиты и маршрут остаются, а прежний конфиг (из Amnezia) перестанет "
                         "подключаться — отправь клиенту новый.",
                     ("🔁 Перевыпустить", act.data("reiok", name)), act.data("v", name))


@act("reiok")
async def _reissue_ok(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    r = await api.call("client", "reissue", name)
    if not r.ok:
        await ui.render(cb, ui.fail(r, "Перевыпуск конфига"), ui.kb(ui.back(act.data("v", name))))
        return
    # Прежний конфиг уже не действует — новый должен уйти, даже если ответ на нажатие не принят
    with contextlib.suppress(TelegramAPIError):
        await cb.answer(f"Новый конфиг: {name}")
    await send_config(cb.bot, ui.chat_of(cb).chat.id, name)  # type: ignore[arg-type]
    await card(cb, name)


# ── Вход клиента (точка входа, каскад) ────────────────────
@act("ent")
async def _entry(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    c, ents = await asyncio.gather(client(name), entries.entries())
    if c is None:
        await card(cb, name)
        return
    if ents is None:
        await ui.render(cb, "Точки входа не прочитаны.", ui.kb(ui.back(act.data("v", name))))
        return
    await ui.remember(state, "centry", [e["name"] for e in ents])
    cur = c.get("entry") or ""
    lines = [f"<b>📍 Вход {esc(name)}</b>", "",
             "Через какой адрес клиент подключается. После смены в его конфиге и QR новый Endpoint — "
             "старый конфиг клиенту нужно заменить.", ""]
    lines += [f"{'🔘' if e['name'] == cur else '⚪️'} {esc(entries.label(e))} — <code>{esc(e.get('addr', ''))}</code>"
              + (f"\n   {entries.status(e)}" if e.get("name") else "") for e in ents]
    if any(not entries.usable(e) for e in ents):
        lines += ["", "🔒 — вход не прошёл проверку, выдать его нельзя."]
    await ui.render(cb, "\n".join(lines), ui.kb(
        [(f"{'🔘' if e['name'] == cur else '⚪️' if entries.usable(e) else '🔒'} {entries.label(e)}",
          act.data("ents", f"{i}|{name}") if entries.usable(e) or e["name"] == cur else act.data("entl"))
         for i, e in enumerate(ents)],
        ("📍 Точки входа", "ent"),
        ui.back(act.data("v", name))))


@act("entl")
async def _entry_locked(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await cb.answer(entries.LOCKED, show_alert=True)


@act("ents")
async def _entry_set(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    idx, _, name = arg.partition("|")
    ename = await ui.recall(state, "centry", idx)
    if ename is None:
        await _entry(cb, state, name)
        return
    r = await api.call("client", "entry", name, entries.arg(ename))
    if not r.ok or not isinstance(r.data, dict):
        await ui.render(cb, ui.fail(r, f"Вход {name}"), ui.kb(ui.back(act.data("v", name))))
        return
    imported = not r.data.get("text")
    await ui.render(cb, f"✅ <b>{esc(name)}</b> → {'вход «' + esc(ename) + '»' if ename else 'напрямую'}\n"
                        f"Endpoint: <code>{esc(r.data.get('endpoint', ''))}</code>\n\n"
                        + ("Конфига в Тулзе нет (перенесён из Amnezia) — адрес войдёт в перевыпущенный."
                           if imported else "В старом конфиге клиента прежний адрес — отправь ему новый конфиг или QR."),
                    ui.kb(("📄 Конфиг и QR", act.data("conf", name)) if not imported else None,
                          ui.back(act.data("v", name), "◀️ К клиенту")))


@act("mon")
async def _mon(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    on = not store.monitored(name)
    if not store.set_monitored(name, on):
        await cb.answer("❌ Не записалось — проверь место на диске сервера", show_alert=True)
        return
    await cb.answer("🔔 Буду сообщать, когда клиент пропадёт и вернётся" if on else "🔕 Мониторинг выключен")
    await card(cb, name)


@act("del")
async def _del(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    await ui.confirm(cb, f"Удалить клиента <b>{esc(name)}</b>? Его конфиг перестанет работать.",
                     ("🗑 Да, удалить", act.data("delok", name)), act.data("v", name))


@act("delok")
async def _del_ok(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    r = await api.call("client", "del", name)
    if not r.ok:
        await ui.render(cb, ui.fail(r, "Удаление"), ui.kb(ui.back(act.data("v", name))))
        return
    store.drop_note(name)
    await cb.answer(f"Удалён: {name}")
    await list_screen(cb)


# ── Удаление нескольких ───────────────────────────────────
# Отмеченные имена — в данных FSM (del_sel): в callback_data их не уложить.
async def _pick_screen(target: ui.Target, state: FSMContext, page: int = 0) -> None:
    rows = await clients()
    if rows is None:
        await ui.render(target, "❌ Список клиентов не получен", ui.kb(ui.back("cl")))
        return
    rows, odd = usable(rows)
    rows = sort_rows(rows, store.setting("clients_sort", "activity"))
    names = {c["name"] for c in rows}
    sel = [n for n in (await state.get_data()).get("del_sel") or [] if n in names]
    await state.update_data(del_sel=sel)
    buttons = [(f"{'🗑' if c['name'] in sel else '⬜️'} {c['name']}", act.data("ds", f"{page}|{c['name']}"))
               for c in rows]
    await ui.render(target, "<b>🗑 Удалить клиентов</b>\nОтметь, кого удалить. Их конфиги перестанут работать.\n\n"
                            + (f"Отмечено: {len(sel)}" if sel else "Никто не отмечен.") + odd_note(odd),
                    ui.kb(ui.paged(buttons, page, lambda p: act.data("dsp", str(p))),
                          ("☑️ Отметить всех", act.data("dsa", f"{page}|all")) if len(sel) < len(rows) else None,
                          ("⬜️ Снять все", act.data("dsa", f"{page}|none")) if sel else None,
                          (f"🗑 Удалить: {len(sel)}", act.data("dsgo")) if sel else None,
                          ui.back("cl")))


@act("dsel")
async def _dsel(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await state.update_data(del_sel=[])
    await _pick_screen(cb, state)


@act("dsp")
async def _dsel_page(cb: CallbackQuery, state: FSMContext, page: str) -> None:
    await _pick_screen(cb, state, int(page) if page.isdigit() else 0)


@act("ds")
async def _dsel_toggle(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    page, _, name = arg.partition("|")
    sel = list((await state.get_data()).get("del_sel") or [])
    if name in sel:
        sel.remove(name)
    else:
        sel.append(name)
    await state.update_data(del_sel=sel)
    await _pick_screen(cb, state, int(page) if page.isdigit() else 0)


@act("dsa")
async def _dsel_all(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    page, _, what = arg.rpartition("|")         # страница — та же, что была открыта
    rows, _ = usable(await clients() or [])
    await state.update_data(del_sel=[c["name"] for c in rows] if what == "all" else [])
    await _pick_screen(cb, state, int(page) if page.isdigit() else 0)


@act("dsgo")
async def _dsel_go(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    sel = (await state.get_data()).get("del_sel") or []
    if not sel:
        await _pick_screen(cb, state)
        return
    shown = ", ".join(sel[:30]) + (f" и ещё {len(sel) - 30}" if len(sel) > 30 else "")
    await ui.confirm(cb, f"Удалить клиентов: <b>{len(sel)}</b>?\n{esc(shown)}\n\nИх конфиги перестанут работать. "
                         "Копия awg0.conf сохранится рядом с ним.",
                     ("🗑 Да, удалить", act.data("dsok", await ui.stash(state, "del", sel))), act.data("dsp", "0"))


@act("dsok")
async def _dsel_ok(cb: CallbackQuery, state: FSMContext, n: str) -> None:
    sel = await ui.unstash(cb, state, "del", n)
    if not sel:
        await list_screen(cb)
        return
    await ui.render(cb, f"⏳ Удаляю клиентов: {len(sel)}…")
    r = await api.call("clients", "del", ",".join(sel), timeout=600)
    gone = list(r.data or []) if isinstance(r.data, list) else []
    for n in gone:
        store.drop_note(n)
    await state.update_data(del_sel=[])
    if not r.ok:
        await ui.render(cb, ui.fail(r, "Удаление клиентов"), ui.kb(ui.back("cl")))
        return
    await ui.render(cb, f"✅ <b>Удалено клиентов: {len(gone)}</b>\n{esc(', '.join(gone))}",
                    ui.kb(ui.Row(("👥 Клиенты", "cl"), ui.HOME)))


# ── Переименование и заметка ──────────────────────────────
@act("ren")
async def _ren(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    await ask.ask(cb, state, "cl_ren", f"Новое имя для <b>{esc(name)}</b>\n<i>латиница, цифры, _ и -, до 32</i>",
                  act.data("v", name), old=name)


@ask.on("cl_ren")
async def _ren_answer(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    new = ask.text_of(msg)
    if not NAME_RE.fullmatch(new):
        await ask.retry(msg, state, ctx, "Имя: латиница, цифры, _ и -, до 32 символов")
        return
    r = await api.call("client", "rename", ctx["old"], new)
    if not r.ok:
        await ask.retry(msg, state, ctx, r.message)
        return
    store.rename_note(ctx["old"], new)
    await card(msg, new)


@act("note")
async def _note(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    cur = store.strip_tag(store.note(name))
    await ask.ask(cb, state, "cl_note",
                  f"Заметка для <b>{esc(name)}</b>" + (f"\nСейчас: {esc(cur)}" if cur else "")
                  + "\n<i>До 200 символов. «-» — очистить.</i>", act.data("v", name), name=name)


@ask.on("cl_note")
async def _note_answer(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    name, text = ctx["name"], ask.text_of(msg)
    text = "" if text == "-" else store.strip_tag(text)
    if store.monitored(name):
        text = f"{text[:store.NOTE_MAX - len(store.MONITOR_TAG) - 1]} {store.MONITOR_TAG}".strip()
    if not store.set_note(name, text):
        await ask.retry(msg, state, ctx, "Заметка не записалась — проверь место на диске сервера")
        return
    await card(msg, name)


# ── Срок действия ─────────────────────────────────────────
def expire_kb(prefix: str, arg: str, has: bool, back_to: str) -> ui.InlineKeyboardMarkup:
    """Сроки кнопками. prefix — действие, arg — имя клиента или пусто."""
    tag = f"{arg}|" if arg else ""
    return ui.kb(
        ("♾ Снять срок" if has else "♾ Бессрочно", act.data(prefix, tag + "none")),
        [(f"⏳ {label}", act.data(prefix, tag + v)) for label, v in EXPIRES],
        ("📅 До даты…", act.data(prefix, tag + "date")),
        ui.back(back_to))


@act("exp")
async def _exp(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    c = await client(name)
    if c is None:
        await card(cb, name)
        return
    await ui.render(cb, f"<b>⏳ Срок: {esc(name)}</b>\nСейчас: {ui.fmt_expire(c.get('expires'))}"
                        "\n\nИстёкший клиент не удаляется, а блокируется — срок можно снять.",
                    expire_kb("ex", name, bool(c.get("expires")), act.data("v", name)))


@act("ex")
async def _ex(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    name, _, v = arg.partition("|")
    if v == "date":
        await ask.ask(cb, state, "cl_exdate", "Дата окончания: <code>ГГГГ-ММ-ДД ЧЧ:ММ</code> (время сервера)",
                      act.data("exp", name), name=name)
        return
    r = await (api.call("client", "unexpire", name) if v == "none" else api.call("client", "expire", name, v))
    if not r.ok:
        await ui.render(cb, ui.fail(r, "Срок"), ui.kb(ui.back(act.data("v", name))))
        return
    await card(cb, name)


def parse_date(text: str) -> int | None:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%d.%m.%Y %H:%M", "%d.%m.%Y"):
        try:
            return int(time.mktime(time.strptime(text.strip(), fmt)))
        except ValueError:
            continue
    return None


def future_date(text: str) -> tuple[int, str]:
    """Дата окончания из ввода и что с ней не так (пусто — годится). Пример —
    через месяц от сегодня: зашитая дата сама когда-нибудь станет прошлым."""
    ts = parse_date(text)
    example = time.strftime("%Y-%m-%d 23:59", time.localtime(time.time() + 30 * 86400))
    if not ts:
        return 0, f"Формат даты: ГГГГ-ММ-ДД ЧЧ:ММ, например {example} (время сервера)"
    if ts <= time.time() + 60:
        return 0, f"Эта дата уже прошла: на сервере сейчас {ui.fmt_time(int(time.time()))}. Например {example}"
    return ts, ""


@ask.on("cl_exdate")
async def _exdate(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    ts, why = future_date(ask.text_of(msg))
    if why:
        await ask.retry(msg, state, ctx, why)
        return
    r = await api.call("client", "expire", ctx["name"], ts)
    if not r.ok:
        await ask.retry(msg, state, ctx, r.message)
        return
    await card(msg, ctx["name"])


# ── Ссылка на конфиг на 5 минут ───────────────────────────
async def share_base() -> str:
    """Чей адрес в ссылке: Mini App, а без неё — веб-панель, если она открыта всем
    (панель «только через VPN» человеку без VPN ссылку не отдаст)."""
    if webapp.SERVER.running and webapp.SERVER.url:
        return webapp.SERVER.url
    w = await api.data("web", "status", default={}) or {}
    if w.get("active") and w.get("access") == "all" and w.get("url"):
        return str(w["url"])
    return ""


@act("shr")
async def _share(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    c = await client(name)
    if c is None or not c.get("pub") or c.get("amnezia"):
        await card(cb, name)
        return
    base = await share_base()
    if not base:
        await ui.render(cb, "<b>🔗 Ссылка на конфиг</b>\nСсылку отдаёт Mini App или веб-панель с доступом для всех — "
                            "сейчас ни одна из них не работает. Включи Mini App: Бот → 📱 Mini App.",
                        ui.kb(ui.back(act.data("v", name))))
        return
    try:
        token, rid, exp = share.create(name, c["pub"], f"tg:{cb.from_user.id}")
    except share.PersistenceError as e:
        await cb.answer(str(e), show_alert=True)
        return
    await ui.render(cb, f"<b>🔗 Ссылка на конфиг {esc(name)}</b>\n<code>{esc(share.url_for(base, token))}</code>\n\n"
                        f"Действует 5 минут — до {time.strftime('%H:%M:%S', time.localtime(exp))}. По ней: QR, текст "
                        "и файл .conf.\nСсылка — это доступ к VPN: отправляй только тому, кому конфиг предназначен.",
                    ui.kb(("🚫 Отозвать", act.data("shx", f"{name}|{rid}")), ui.back(act.data("v", name))))


@act("shx")
async def _share_revoke(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    name, _, rid = arg.partition("|")
    try:
        revoked = share.revoke(rid)
    except share.PersistenceError as e:
        await cb.answer(str(e), show_alert=True)
        return
    await cb.answer("Ссылка отозвана" if revoked else "Ссылка уже не действует")
    await card(cb, name)


# ── Лимит трафика ─────────────────────────────────────────
LIMITS = ["10G", "50G", "100G", "300G"]


@act("lim")
async def _lim(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    c = await client(name)
    if c is None:
        await card(cb, name)
        return
    # Выбранный период помнится для этого клиента: другому он не достаётся
    chosen, _, p = ((await state.get_data()).get("lim_period") or "").rpartition("|")
    period = p if chosen == name and p in PERIOD else c.get("period") or "month"
    other = "total" if period == "month" else "month"
    slow = c.get("limit_slow")
    mode = f"замедлять до {slow} Мбит/с" if slow else "блокировать"
    await ui.render(cb, f"<b>📶 Лимит трафика: {esc(name)}</b>\n"
                        f"Сейчас: {limit_text(c) or 'без лимита'}\n"
                        f"За этот месяц: {ui.fmt_bytes(c.get('month'))}\n"
                        f"Исчерпал лимит — <b>{mode}</b>\n\n"
                        "«Блокировать» — клиент отключается, как истёкший; «замедлять» — остаётся на связи, "
                        "но на малой скорости. «В месяц» — счётчик обнуляется 1-го числа, и всё снимается "
                        "само; «всего» — считается с момента установки, без сброса.\n\n"
                        f"Период для новых значений: <b>{PERIOD[period]}</b>",
                    ui.kb([(f"📶 {v[:-1]} ГБ", act.data("ls", f"{name}|{v}|{period}")) for v in LIMITS],
                          ("✏️ Свой размер…", act.data("ls", f"{name}|ask|{period}")),
                          (f"🔁 {'Всего' if other == 'total' else 'В месяц'}", act.data("lp", f"{name}|{other}")),
                          ("🔄 Обнулить", act.data("lr", name)) if c.get("limit") else None,
                          [(("✅ " if (m == "block" and not slow) or str(slow) == m else "")
                            + ("🚫 Блокировать" if m == "block" else f"🐢 {m} Мбит/с"), act.data("lm", f"{name}|{m}"))
                           for m in SLOW_MODES],
                          ("♾ Снять лимит", act.data("ls", f"{name}|off|{period}")) if c.get("limit") else None,
                          ui.back(act.data("v", name))))


SLOW_MODES = ["block", "1", "2", "5"]


@act("lm")
async def _lim_mode(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    name, _, m = arg.partition("|")
    r = await api.call("client", "limit-mode", name, m if m in SLOW_MODES else "block")
    if not r.ok:
        await ui.render(cb, ui.fail(r, "Лимит трафика"), ui.kb(ui.back(act.data("lim", name))))
        return
    await _lim(cb, state, name)


@act("lp")
async def _lim_period(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    name, _, period = arg.partition("|")
    await state.update_data(lim_period=f"{name}|{period if period in PERIOD else 'month'}")
    await _lim(cb, state, name)


@act("ls")
async def _lim_set(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    name, v, period = (arg.split("|") + ["", ""])[:3]
    if v == "ask":
        await ask.ask(cb, state, "cl_limit", "Лимит: <code>50G</code>, <code>500M</code>, <code>1.5T</code> "
                                             "(число без буквы — гигабайты)",
                      act.data("lim", name), name=name, period=period)
        return
    r = await api.call("client", "limit", name, v, period if period in PERIOD else "month")
    await state.update_data(lim_period="")
    if not r.ok:
        await ui.render(cb, ui.fail(r, "Лимит трафика"), ui.kb(ui.back(act.data("lim", name))))
        return
    await card(cb, name)


@ask.on("cl_limit")
async def _lim_answer(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    v = ask.text_of(msg).replace(" ", "").upper().replace("ГБ", "G").replace("МБ", "M").replace("ТБ", "T")
    r = await api.call("client", "limit", ctx["name"], v, ctx.get("period") or "month")
    if not r.ok:
        await ask.retry(msg, state, ctx, r.message)
        return
    await state.update_data(lim_period="")
    await card(msg, ctx["name"])


@act("lr")
async def _lim_reset(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    r = await api.call("client", "limit-reset", name)
    if not r.ok:
        await ui.render(cb, ui.fail(r, "Счётчик лимита"), ui.kb(ui.back(act.data("lim", name))))
        return
    await cb.answer("Счётчик обнулён")
    await card(cb, name)


# ── Скорость ──────────────────────────────────────────────
SPEEDS = ["5", "10", "20", "50", "100"]


@act("spd")
async def _spd(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    c = await client(name)
    if c is None:
        await card(cb, name)
        return
    sp = c.get("speed")
    await ui.render(cb, f"<b>🚀 Скорость: {esc(name)}</b>\n"
                        f"Сейчас: {speed_text(c) or 'без ограничения'}\n\n"
                        "Одна цифра на скачивание и отдачу, Мбит/с. Действует при любом маршруте — "
                        "напрямую, WARP, Xray, exit-ноды. Если один конфиг стоит на нескольких "
                        "устройствах, они делят скорость.",
                    ui.kb([(("✅ " if str(sp) == v else "") + f"🚀 {v} Мбит/с", act.data("ss", f"{name}|{v}"))
                           for v in SPEEDS],
                          ("✏️ Своя…", act.data("ss", f"{name}|ask")),
                          ("♾ Без лимита", act.data("ss", f"{name}|off")) if sp else None,
                          ui.back(act.data("v", name))))


@act("ss")
async def _spd_set(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    name, _, v = arg.partition("|")
    if v == "ask":
        await ask.ask(cb, state, "cl_speed", "Скорость в Мбит/с: целое число от 1 до 10000, "
                                             "<code>0</code> — без ограничения",
                      act.data("spd", name), name=name)
        return
    r = await api.call("client", "speed", name, v)
    if not r.ok:
        await ui.render(cb, ui.fail(r, "Скорость"), ui.kb(ui.back(act.data("spd", name))))
        return
    await card(cb, name)


@ask.on("cl_speed")
async def _spd_answer(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    r = await api.call("client", "speed", ctx["name"], ask.text_of(msg).strip() or "0")
    if not r.ok:
        await ask.retry(msg, state, ctx, r.message)
        return
    await card(msg, ctx["name"])


# ── Трафик по дням ────────────────────────────────────────
# Периоды — как в Mini App: 3 и 6 месяцев — ровно 13 и 26 недель, по неделям
TRAF_PERIODS = {14: "14 дней", 30: "30 дней", 91: "3 месяца", 182: "6 месяцев"}


def traf_period(arg: str) -> int:
    return int(arg) if arg.isascii() and arg.isdigit() and int(arg) in TRAF_PERIODS else 14


def bars(d: dict, days: int = 14) -> str:
    """Столбики моноширинным блоком: «02.10 ▇▇▇▇▇▇ 1.2 ГБ» — по дням, а
    дольше месяца — по неделям (дата — начало недели, последняя кончается сегодня)."""
    rows = [(day, a + b) for day, a, b in zip(d.get("days") or [], d.get("rx") or [], d.get("tx") or [])][-days:]
    if days > 31:
        first = len(rows) % 7
        rows = ([(rows[0][0], sum(v for _, v in rows[:first]))] if first else []) + \
               [(rows[i][0], sum(v for _, v in rows[i:i + 7])) for i in range(first, len(rows), 7)]
    # Пустое начало (учёт моложе периода) — не двадцать строк прочерков
    since = d.get("since") or ""
    if days > 31 and since:
        while len(rows) > 1 and rows[1][0] <= since:
            rows.pop(0)
    top = max([v for _, v in rows] + [1])
    out = []
    for day, v in rows:
        n = round(14 * v / top)
        out.append(f"{day[8:]}.{day[5:7]} {'▇' * n or '·':<14} {ui.fmt_bytes(v) if v else '—'}")
    return "<pre>" + esc("\n".join(out)) + "</pre>"


def traf_note(d: dict, days: int) -> str:
    since, first = d.get("since") or "", (d.get("days") or [""])[0]
    return ("По неделям: дата — начало недели. " if days > 31 else "") + "Приём и отдача вместе." \
        + (f" Данные с {since[8:]}.{since[5:7]}." if first and since > first else "")


def traf_kb(verb: str, days: int, back: str, prefix: str = "") -> ui.InlineKeyboardMarkup:
    return ui.kb([(("✅ " if n == days else "") + label, act.data(verb, prefix + str(n)))
                  for n, label in TRAF_PERIODS.items()], ui.back(back))


@act("tday")
async def _tday(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    name, _, n = arg.partition("|")
    days = traf_period(n)
    r = await api.call("traffic", "daily", name, max(days, 30))
    if not r.ok or not isinstance(r.data, dict):
        await ui.render(cb, ui.fail(r, "Трафик по дням"), ui.kb(ui.back(act.data("v", name))))
        return
    d = r.data

    def last(k: int) -> str:
        return ui.fmt_bytes(sum(d["rx"][-k:]) + sum(d["tx"][-k:]))

    await ui.render(cb, f"<b>📊 {esc(name)}: трафик по дням</b>\n"
                        f"За 7 дней: {last(7)} · за 30 дней: {last(30)}"
                        + (f"\nЗа {TRAF_PERIODS[days]}: {last(days)}" if days > 30 else "")
                        + f"\n{bars(d, days)}\n<i>{traf_note(d, days)}</i>",
                    traf_kb("tday", days, act.data("v", name), name + "|"))


@act("tsrv")
async def _tsrv(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    days = traf_period(arg)
    r = await api.call("traffic", "daily", "all", days)
    if not r.ok or not isinstance(r.data, dict):
        await ui.render(cb, ui.fail(r, "Трафик по дням"), ui.kb(ui.back("cl")))
        return
    d, word = r.data, TRAF_PERIODS[days]
    top = "\n".join(f"{i}. {esc(c['name'])} — {ui.fmt_bytes(c['rx'] + c['tx'])}"
                    for i, c in enumerate((d.get("clients") or [])[:10], 1))
    await ui.render(cb, "<b>📊 Трафик сервера по дням</b>\n"
                        f"За {word}: {ui.fmt_bytes(d.get('total'))}\n{bars(d, days)}\n"
                        + (f"<b>Больше всех за {word}</b>\n{top}\n" if top else "Трафика пока нет.\n")
                        + f"<i>{traf_note(d, days)}</i>",
                    traf_kb("tsrv", days, "cl"))


# ── Мимикрия ──────────────────────────────────────────────
def server_mimicry(srv: dict, profiles: list[dict]) -> str:
    """Что выдаёт «Как у сервера»: профиль и уровень по меткам сервера."""
    mim = srv.get("mimicry") or "none"
    if mim == "none" or str(srv.get("obf_level") or "1") == "1":
        return "без I1-I5"
    label = next((p.get("label") for p in profiles if p.get("id") == mim), mim)
    return f"{label}, " + ("только I1" if str(srv.get("obf_level")) == "2" else "цепочка I1-I5")


async def mimicry_screen(target: ui.Target, title: str, pick: str, back_to: str, arg: str = "") -> None:
    """Выбор мимикрии. pick — действие, которому уходит строка мимикрии;
    arg — имя клиента (пусто для нового)."""
    tag = f"{arg}|" if arg else ""
    profiles = await api.data("mimicry", default=[])
    srv = await api.data("server", "info", default={}) or {}
    await ui.render(target, f"<b>🎭 {esc(title)}</b>\n\nПакеты I1-I5 перед рукопожатием — под какой протокол "
                            "маскироваться. Меняются только у клиента: сервер их не проверяет.\n"
                            f"Как у сервера — {esc(server_mimicry(srv, profiles))}.\n\n"
                            + ui.profile_hints(profiles),
                    ui.kb(("Как у сервера", act.data(pick, tag + "server")),
                          ("Без I1-I5", act.data(pick, tag + "none")),
                          [(p["label"], act.data("lvl", f"{pick}|{tag}{p['id']}")) for p in profiles],
                          ui.back(back_to)))


@act("lvl")
async def _lvl(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    pick, _, rest = arg.partition("|")
    # «Назад» — к выбору профиля: у клиента (ms) — его мимикрия, у нового (nm) — шаг мастера
    back_to = act.data("mim", rest.partition("|")[0]) if pick == "ms" else act.data("nmb")
    await ui.render(cb, "<b>Уровень мимикрии</b>\n• Цепочка I1-I5 — полная\n"
                        "• Только I1 — один пакет: Keenetic читает только его\nWireSock не читает I1-I5 вовсе.",
                    ui.kb([(label, act.data(pick, f"{rest}:{lvl}")) for label, lvl in LEVELS],
                          ui.back(back_to)))


@act("mim")
async def _mim(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    await mimicry_screen(cb, f"Мимикрия: {name}", "ms", act.data("v", name), name)


@act("ms")
async def _mim_set(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    name, _, spec = arg.partition("|")
    await ui.render(cb, f"⏳ Генерирую мимикрию для <b>{esc(name)}</b>…")
    r = await api.call("client", "mimicry", name, spec)
    if not r.ok:
        await ui.render(cb, ui.fail(r, "Мимикрия"), ui.kb(ui.back(act.data("v", name))))
        return
    n = r.data.get("packets") if isinstance(r.data, dict) else None
    got = "" if not isinstance(n, int) or not n else " (только I1)" if n == 1 else f" (I1-I{n})"
    await ui.render(cb, f"✅ Мимикрия <b>{esc(name)}</b> обновлена{got} — новый конфиг ниже, "
                        "старый больше не подключится.",
                    ui.kb(ui.back(act.data("v", name), "◀️ К клиенту")))
    await send_config(cb.bot, ui.chat_of(cb).chat.id, name)  # type: ignore[arg-type]


# ── Маршрут клиента ───────────────────────────────────────
@act("tun")
async def _tun(cb: CallbackQuery, state: FSMContext, name: str) -> None:
    c = await client(name)
    if c is None:
        await card(cb, name)
        return
    route = await active_route()
    kind = route["kind"]
    back_to = act.data("v", name)
    if kind not in ("warp", "xray", "exits"):
        await ui.render(cb, f"<b>🌐 Маршрут: {esc(name)}</b>\n\n"
                            + ("Все клиенты идут через tun2socks — выбора по клиентам у него нет."
                               if kind == "tun2socks" else "Туннели выключены — все клиенты идут напрямую."),
                        ui.kb(("🌐 Туннели и DNS", "tun"), ("🧭 Куда идёт", f"diag:rtc:{name}|t"), ui.back(back_to)))
        return

    def opt(label: str, value: str, cur: bool) -> ui.Button:
        return (f"{'🔘' if cur else '⚪️'} {label}", act.data("rt", f"{kind}|{name}|{value}"))

    if kind == "exits":
        cur = exit_of(c, route)
        buttons = [opt("Напрямую", "off", cur == "off"), opt("Общий выход", "shared", cur == "shared")]
        buttons += [opt(f"Нода {n}", n, cur == n) for n in route.get("nodes") or []]
        note = ("\nВыбор для одного клиента переводит маршруты в режим «выбранные клиенты»: "
                "остальные остаются на общем выходе." if route.get("mode") != "peers" else "")
    elif kind == "xray" and len(route.get("tags") or []) >= 2:
        # Свой выход клиенту: в кнопке — ui.tag_id(тег).
        # Серверы подписки — одной кнопкой «📡 название», выбор — на своём экране
        on, out = c.get("xray") is not False, c.get("xray_out") or ""
        names = route.get("names") or {}
        tags = route["tags"]
        buttons = [opt("По умолчанию", "on", on and not out)]
        buttons += [opt(xray_label(route, t), ui.tag_id(t), on and out == t) for t in tags if not SUB_RE.match(t)]
        for s in _route_subs(route):
            cur = on and out.startswith(s["pfx"])
            buttons.append((("🔘 " if cur else "⚪️ ") + "📡 " + (s["name"] or "Подписка")
                            + (f": {names.get(out) or out}" if cur else "") + " ›", act.data("rts", f"{s['id']}|{name}")))
        buttons.append(opt("Напрямую", "off", not on))
        note = (f"\nВыход Xray по умолчанию — {esc(xray_main(route))}; клиенту можно закрепить свой."
                if route.get("per_client") else
                "\n⚠️ Свой выход клиенту — только с inbound tun в самом Xray: обнови Xray "
                "(Туннели → Xray → Установить / обновить).")
    else:
        on = c.get(kind) is not False
        buttons = [opt(f"Через {TUNNEL_NAMES[kind]}", "on", on), opt("Напрямую", "off", not on)]
        note = ""
    await ui.render(cb, f"<b>🌐 Маршрут: {esc(name)}</b>\nРаботает туннель: {TUNNEL_NAMES[kind]}.{note}",
                    ui.kb(buttons, ("🧭 Куда идёт", f"diag:rtc:{name}|t"), ui.back(back_to)))


def _route_subs(route: dict) -> list[dict]:
    """Подписки, у которых есть серверы среди выходов (старый ответ без subs — одна, №1)."""
    tags = route.get("tags") or []
    subs = route.get("subs") or ([{"id": "1", "pfx": "sub_", "name": route.get("sub_name") or ""}]
                                 if any(t.startswith("sub_") for t in tags) else [])
    return [s for s in subs if any(t.startswith(s["pfx"]) for t in tags)]


@act("rts")
async def _route_sub(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    """Сервер подписки клиенту: список серверов по именам."""
    sid, _, name = arg.partition("|") if "|" in arg else ("1", "", arg)
    c = await client(name)
    if c is None:
        await card(cb, name)
        return
    route = await active_route()
    tags = route.get("tags") or []
    if route.get("kind") != "xray" or len(tags) < 2:
        await _tun(cb, state, name)
        return
    on, out = c.get("xray") is not False, c.get("xray_out") or ""
    sub = next((s for s in _route_subs(route) if s["id"] == sid), None)
    if sub is None:
        await _tun(cb, state, name)
        return
    buttons = [(f"{'🔘' if on and out == t else '⚪️'} {xray_label(route, t)}",
                act.data("rt", f"xray|{name}|{ui.tag_id(t)}"))
               for t in tags if t.startswith(sub["pfx"])]
    await ui.render(cb, f"<b>📡 {esc(sub['name'] or 'Подписка')}: сервер для {esc(name)}</b>\n"
                        "Клиент пойдёт через выбранный сервер подписки. «По умолчанию» и свои выходы — "
                        "на экране маршрута.",
                    ui.kb(buttons, ui.back(act.data("tun", name))))


@act("rt")
async def _route_set(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    kind, name, value = (arg.split("|") + ["", "", ""])[:3]
    if kind == "exits":
        r = await api.call("exits", "client", name, value)
    elif kind == "xray" and value != "off":
        tags = (await active_route()).get("tags") or []
        tag = "default" if value == "on" else next((t for t in tags if ui.tag_id(t) == value), "")
        if not tag or (value != "on" and len(tags) < 2):
            # Выхода уже нет — или кнопка прежней версии бота, с номером в списке
            await cb.answer("Список выходов изменился — выбери заново", show_alert=True)
            await _tun(cb, state, name)
            return
        await cb.answer("Перенастраиваю Xray…")
        r = await (api.call("xray", "client", name, tag) if len(tags) >= 2
                   else api.call("tunnels", "client", kind, name, value))
    else:
        r = await api.call("tunnels", "client", kind, name, value)
    if not r.ok:
        await ui.render(cb, ui.fail(r, "Маршрут"), ui.kb(ui.back(act.data("tun", name))))
        return
    await _tun(cb, state, name)


# ── Новый клиент ──────────────────────────────────────────
@act("add")
async def _add(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await state.update_data(newcl={})
    await ask.ask(cb, state, "cl_add", "<b>➕ Новый клиент</b>\nИмя: латиница, цифры, _ и -, до 32 символов.",
                  "cl", [("🎲 Случайное имя", act.data("addrnd"))])


async def _add_expire(target: ui.Target, state: FSMContext, name: str) -> None:
    await state.update_data(newcl={"name": name})
    await ui.render(target, f"<b>➕ {esc(name)}</b>\nСрок действия:", expire_kb("ne", "", False, "cl"))


def rand_name(taken: set[str]) -> str:
    """Случайное имя — 6 букв и цифра (qtrbka7), криптостойко, не из занятых."""
    while True:
        n = "".join(secrets.choice(string.ascii_lowercase) for _ in range(6)) + secrets.choice(string.digits)
        if n not in taken:
            return n


@act("addrnd")
async def _add_rnd(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await _add_expire(cb, state, rand_name({c["name"] for c in await clients() or []}))


@ask.on("cl_add")
async def _add_name(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    name = ask.text_of(msg)
    if not NAME_RE.fullmatch(name):
        await ask.retry(msg, state, ctx, "Имя: латиница, цифры, _ и -, до 32 символов")
        return
    if any(c["name"] == name for c in await clients() or []):
        await ask.retry(msg, state, ctx, f"Имя {name} уже занято")
        return
    await _add_expire(msg, state, name)


@act("ne")
async def _new_expire(cb: CallbackQuery, state: FSMContext, v: str) -> None:
    new = (await state.get_data()).get("newcl") or {}
    if not new.get("name"):
        await list_screen(cb)
        return
    if v == "date":
        await ask.ask(cb, state, "cl_nedate", "Дата окончания: <code>ГГГГ-ММ-ДД ЧЧ:ММ</code> (время сервера)", "cl")
        return
    await _new_mimicry(cb, state, "" if v == "none" else v)


@ask.on("cl_nedate")
async def _new_date(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    ts, why = future_date(ask.text_of(msg))
    if why:
        await ask.retry(msg, state, ctx, why)
        return
    await _new_mimicry(msg, state, str(ts))


async def _new_mimicry(target: ui.Target, state: FSMContext, expire: str) -> None:
    data = await state.get_data()
    new = dict(data.get("newcl") or {}, expire=expire)
    await state.update_data(newcl=new)
    server = await api.data("server", "info", default={}) or {}
    if server.get("profile") == "pro":
        await mimicry_screen(target, f"Мимикрия: {new['name']}", "nm", "cl")
    else:
        await _create(target, state, "server")


@act("nmb")
async def _new_mim_back(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    """Возврат с «Уровня мимикрии» к выбору профиля нового клиента."""
    name = ((await state.get_data()).get("newcl") or {}).get("name")
    if not name:
        await list_screen(cb)
        return
    await mimicry_screen(cb, f"Мимикрия: {name}", "nm", "cl")


@act("nm")
async def _new_mim(cb: CallbackQuery, state: FSMContext, spec: str) -> None:
    await _create(cb, state, spec)


async def _create(target: ui.Target, state: FSMContext, spec: str) -> None:
    new = (await state.get_data()).get("newcl") or {}
    name = new.get("name")
    if not name:
        await list_screen(target)
        return
    await state.update_data(newcl={})
    await ui.render(target, f"⏳ Создаю <b>{esc(name)}</b>…")
    args = ["client", "add", name, f"mimicry={spec}"] + ([f"expire={new['expire']}"] if new.get("expire") else [])
    r = await api.call(*args)
    if not r.ok:
        await ui.render(target, ui.fail(r, f"Клиент {name}"), ui.kb(ui.back("cl")))
        return
    store.drop_note(name)           # заметка от удалённого тёзки не наследуется
    await card(target, name)        # «⏳» становится карточкой, файлы — под ней
    msg = ui.chat_of(target)
    await send_config(msg.bot, msg.chat.id, name)  # type: ignore[arg-type]


# ── Несколько клиентов ────────────────────────────────────
# Как в меню awg2: префикс и количество (user-001…) или имена списком.
COUNTS = (2, 3, 5, 10, 20, 50)


@act("bulk")
async def _bulk(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ui.render(cb, "<b>➕ Несколько клиентов</b>\nКак назвать?\n"
                        "• Префикс+номер — user-001, user-002…\n• Имена списком — через запятую",
                    ui.kb(("🔢 Префикс+номер", act.data("bpre")),
                          ("✍️ Имена списком", act.data("bnames")),
                          ui.back("cl")))


@act("bpre")
async def _bulk_prefix(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ask.ask(cb, state, "cl_bprefix", "<b>➕ Несколько клиентов</b>\nПрефикс имён: латиница, цифры, _ и -, "
                                           "до 27 символов. Получатся <code>префикс-001</code>, <code>-002</code>…",
                  act.data("bulk"), [("user", act.data("bp", "user")), ("client", act.data("bp", "client"))])


@ask.on("cl_bprefix")
async def _bulk_prefix_answer(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    prefix = ask.text_of(msg)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,27}", prefix):
        await ask.retry(msg, state, ctx, "Префикс: латиница, цифры, _ и -, до 27 символов")
        return
    await _bulk_count(msg, state, prefix)


@act("bp")
async def _bulk_prefix_btn(cb: CallbackQuery, state: FSMContext, prefix: str) -> None:
    await _bulk_count(cb, state, prefix)


async def _bulk_count(target: ui.Target, state: FSMContext, prefix: str) -> None:
    await state.update_data(bulk_prefix=prefix)
    await ui.render(target, f"<b>➕ Несколько клиентов</b>\nСколько создать? Имена: <code>{esc(prefix)}-001</code>…",
                    ui.kb([(str(n), act.data("bn", str(n))) for n in COUNTS],
                          ("✏️ Другое…", act.data("bn", "ask")), ui.back(act.data("bulk"))))


@act("bn")
async def _bulk_n(cb: CallbackQuery, state: FSMContext, n: str) -> None:
    prefix = (await state.get_data()).get("bulk_prefix")
    if not prefix:
        await _bulk(cb, state, "")
        return
    if n == "ask":
        await ask.ask(cb, state, "cl_bcount", "Сколько клиентов создать (1-200)?", act.data("bulk"))
        return
    await _bulk_expire_screen(cb, state, f"{prefix}:{n}")


@ask.on("cl_bcount")
async def _bulk_count_answer(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    v = ask.text_of(msg)
    prefix = (await state.get_data()).get("bulk_prefix")
    if not v.isascii() or not v.isdigit() or not 1 <= int(v) <= 200:
        await ask.retry(msg, state, ctx, "Нужно число от 1 до 200")
        return
    await _bulk_expire_screen(msg, state, f"{prefix}:{int(v)}")


@act("bnames")
async def _bulk_names(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ask.ask(cb, state, "cl_bnames", "<b>➕ Несколько клиентов</b>\nИмена через запятую или пробел, например "
                                          "<code>anna, boris, vera</code>", act.data("bulk"))


@ask.on("cl_bnames")
async def _bulk_names_answer(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    # Разделитель — запятая, пробел или перевод строки: «anna boris» — два имени, а не «annaboris»
    names = [n for n in re.split(r"[\s,]+", ask.text_of(msg)) if n]
    if not names or not all(NAME_RE.fullmatch(n) for n in names):
        await ask.retry(msg, state, ctx, "Имена: латиница, цифры, _ и -, до 32 символов, через запятую или пробел")
        return
    await _bulk_expire_screen(msg, state, ",".join(names))


async def _bulk_expire_screen(target: ui.Target, state: FSMContext, spec: str) -> None:
    await state.update_data(bulk=spec)
    what = (f"{spec.split(':')[1]} шт. с префиксом {spec.split(':')[0]}" if ":" in spec
            else ", ".join(spec.split(",")))
    await ui.render(target, f"<b>➕ Несколько клиентов</b>\n{esc(what)}\n\nСрок действия для всех:",
                    expire_kb("be", "", False, "cl"))


@act("be")
async def _bulk_expire(cb: CallbackQuery, state: FSMContext, v: str) -> None:
    spec = (await state.get_data()).get("bulk")
    if not spec:
        await list_screen(cb)
        return
    if v == "date":
        await ask.ask(cb, state, "cl_bedate", "Дата окончания: <code>ГГГГ-ММ-ДД ЧЧ:ММ</code> (время сервера)", "cl")
        return
    await _bulk_create(cb, state, "" if v == "none" else v)


@ask.on("cl_bedate")
async def _bulk_date(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    ts, why = future_date(ask.text_of(msg))
    if why:
        await ask.retry(msg, state, ctx, why)
        return
    await _bulk_create(msg, state, str(ts))


async def _bulk_create(target: ui.Target, state: FSMContext, expire: str) -> None:
    spec = (await state.get_data()).get("bulk") or ""
    await state.update_data(bulk="")
    await ui.render(target, "⏳ Создаю клиентов…")
    r = await api.call("clients", "bulk", spec, *([f"expire={expire}"] if expire else []), timeout=900)
    if not r.ok:
        await ui.render(target, ui.fail(r, "Создание клиентов"), ui.kb(ui.back("cl")))
        return
    created = list(r.data or [])
    for n in created:               # заметка от удалённого тёзки не наследуется
        store.drop_note(n)
    # Как в awg2: «N из M» и его предупреждения (подсеть заполнена — стоп, клиент
    # не создан). Не созданные из списка имён — поимённо: занятые awg2 пропускает
    def few(names: list[str]) -> str:
        return ", ".join(names[:30]) + (f" и ещё {len(names) - 30}" if len(names) > 30 else "")

    warns = [ln.strip()[1:].strip() for ln in r.log.splitlines() if ln.strip().startswith("▲")]
    skipped = [w.split()[1] for w in warns if w.startswith("Пропущено:") and len(w.split()) > 1]
    skipped = [n for n in dict.fromkeys(skipped) if n not in created]       # повтор в списке — не пропуск
    warns = [w for w in warns if not w.startswith("Пропущено:")][-10:]
    if ":" in spec:
        asked, missed = int(spec.split(":")[1]), []
    else:
        want = list(dict.fromkeys(spec.split(",")))
        asked, missed = len(want), [n for n in want if n not in created and n not in skipped]
    notes = ([f"▲ Имя уже занято: {esc(few(skipped))}"] if skipped else []) \
        + ([f"▲ Не созданы: {esc(few(missed))}"] if missed else []) + [f"▲ {esc(w)}" for w in warns]
    await ui.render(target, f"✅ <b>Создано клиентов: {len(created)} из {asked}</b>\n{esc(few(created))}"
                            + ("\n\n" + "\n".join(notes) if notes else "")
                            + "\n\nКонфиги — архивом ниже.",
                    ui.kb(ui.Row(("👥 Клиенты", "cl"), ui.HOME)))
    files = [c["file"] for c in await clients() or [] if c["name"] in set(created)]
    await ui.chat_of(target).answer_document(
        BufferedInputFile(media.zip_files(files), filename="awg_clients.zip"),
        caption=f"📦 Конфиги: {len(files)}")
