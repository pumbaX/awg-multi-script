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
        out.append(f"🕒 Обновлена {ui.fmt_time(d['updated'])} · сама — раз в {int(d.get('every') or 6)} ч")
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


@act()
async def show(cb: CallbackQuery, state: FSMContext, arg: str = "") -> None:
    await state.update_data(xs_pending="")          # http-адрес, не подтверждённый, — забыть
    await screen(cb)


async def screen(target: ui.Target, note: str = "") -> None:
    r = await api.call("xray", "sub", "status")
    if not r.ok or not isinstance(r.data, dict):
        await ui.render(target, ui.fail(r, TITLE), ui.kb(ui.back("xr")))
        return
    d = r.data
    on = bool(d.get("set"))
    text = [f"<b>📡 {TITLE}</b>",
            "Серверы из подписки провайдера становятся выходами Xray и обновляются сами. Свои выходы "
            "(ссылкой) не трогаются; клиенту можно закрепить сервер подписки, как обычный выход.", ""]
    if note:
        text += [note, ""]
    text += lines_of(d)
    if on and int(d.get("count") or 0) > 1:
        text.append("\n<i>Серверов несколько — ⚖️ Балансировщик (leastPing) выберет самый быстрый.</i>")
    await ui.render(target, "\n".join(text), ui.kb(
        ("🔄 Обновить сейчас", act.data("upd")) if on else None,
        ("✏️ Сменить адрес" if on else "➕ Задать адрес", act.data("set")),
        ("📱 Приложение", act.data("app")),
        ("✏️ Название", act.data("nm")) if on else None,
        ("⚖️ Балансировщик", "xr:bal") if on and int(d.get("count") or 0) > 1 else None,
        ("🗑 Убрать", act.data("off")) if on else None,
        ui.back("xr")))


@act("set")
async def _set(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ask.ask(cb, state, "xs_url", PROMPT, act.data())


@ask.on("xs_url")
async def _url(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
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
                         ("⚠️ Использовать http", act.data("http")), act.data())
        return
    await jobs.start(msg, TITLE, "xray", "sub", "set", stdin=url + "\n", back_to="xs")


@act("http")
async def _http(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    url = str((await state.get_data()).get("xs_pending") or "")
    await state.update_data(xs_pending="")
    if not url:
        await screen(cb)
        return
    await jobs.start(cb, TITLE, "xray", "sub", "set", "insecure", stdin=url + "\n", back_to="xs")


@act("app")
async def _app(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    r = await api.call("xray", "sub", "status")
    if not r.ok or not isinstance(r.data, dict):
        await ui.render(cb, ui.fail(r, APP_TITLE), ui.kb(ui.back(act.data())))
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
    own = bool(d.get("hwid_own"))
    if d.get("hwid_id"):
        text.append(f"HWID: <code>{esc(d['hwid_id'])}</code> · {'свой' if own else 'случайный'}")
    text += ["", "<i>Happ и INCY — сперва без HWID; если провайдер без него серверов не даёт — с постоянным "
                 "HWID: он займёт одно устройство в подписке. Свой HWID — того телефона, где стоит приложение "
                 "провайдера: провайдер засчитает тот же телефон.</i>"]
    cur = d.get("app") or "auto"
    await ui.render(cb, "\n".join(text), ui.kb(
        [(("✅ " if cur == k else "") + label, act.data("ap", k)) for label, k in APPS],
        (("✅ " if cur == "custom" else "") + "✍️ Свои заголовки", act.data("hdr")),
        ("🆔 Свой HWID", act.data("hw")),
        ("🎲 Случайный HWID", act.data("hwa")) if own else None,
        ui.back(act.data())))


@act("hw")
async def _hw(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ask.ask(cb, state, "xs_hwid", "Пришли HWID — например, из приложения провайдера на телефоне "
                                        "(латиница, цифры, - и _). Сообщение я сразу удалю.", act.data("app"))


@ask.on("xs_hwid")
async def _hw_text(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    v = "".join((msg.text or "").split())
    with contextlib.suppress(TelegramAPIError):
        await msg.delete()
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", v):
        await ask.retry(msg, state, ctx, "HWID — латиница, цифры, - и _, от 4 до 64 знаков")
        return
    await jobs.start(msg, APP_TITLE, "xray", "sub", "hwid", "set", stdin=v + "\n", back_to="xs")


@act("hwa")
async def _hw_auto(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await jobs.start(cb, APP_TITLE, "xray", "sub", "hwid", "auto", back_to="xs")


@act("nm")
async def _nm(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ask.ask(cb, state, "xs_name", "Пришли название подписки — до 32 знаков. Его видно в Обзоре и в "
                                        "выборе выхода клиенту.", act.data(),
                  buttons=[("↩️ Как в подписке", act.data("nmr"))])


@ask.on("xs_name")
async def _nm_text(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    v = " ".join((msg.text or "").split())
    if not v or len(v) > 32:
        await ask.retry(msg, state, ctx, "Название — от 1 до 32 знаков")
        return
    r = await api.call("xray", "sub", "name", v)
    await screen(msg, "" if r.ok else ui.fail(r, "Название"))


@act("nmr")
async def _nm_reset(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    r = await api.call("xray", "sub", "name", "")
    await screen(cb, "" if r.ok else ui.fail(r, "Название"))


@act("ap")
async def _ap(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    if arg not in {k for _, k in APPS}:
        await screen(cb)
        return
    await jobs.start(cb, APP_TITLE, "xray", "sub", "app", arg, back_to="xs")


@act("hdr")
async def _hdr(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await ask.ask(cb, state, "xs_hdr", HDR_PROMPT, act.data("app"))


@ask.on("xs_hdr")
async def _hdr_text(msg: Message, state: FSMContext, ctx: ask.Ctx) -> None:
    text = (msg.text or "").strip()
    with contextlib.suppress(TelegramAPIError):
        await msg.delete()
    if ":" not in text or len(text) > 8000:
        await ask.retry(msg, state, ctx, "Нужны строки «Имя: значение», например <code>User-Agent: Happ/5.5.0</code>")
        return
    await jobs.start(msg, APP_TITLE, "xray", "sub", "app", "custom", stdin=text + "\n", back_to="xs")


@act("upd")
async def _upd(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await jobs.start(cb, "Обновление подписки", "xray", "sub", "update", back_to="xs")


@act("off")
async def _off(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    r = await api.call("xray", "sub", "status")
    if r.ok and isinstance(r.data, dict) and r.data.get("only"):
        # Туннель держится только на подписке — убрать её можно только вместе с ним
        await ui.confirm(cb, "Убрать подписку? Туннель Xray держится только на её серверах — он выключится, "
                             "клиенты пойдут напрямую. Включить снова — со своим выходом (ссылкой) или новой подпиской.",
                         ("🗑 Убрать и выключить", act.data("offok", "down")), act.data())
        return
    await ui.confirm(cb, "Убрать подписку? Её серверы уйдут из выходов Xray, клиенты, закреплённые за ними, — на "
                         "выход по умолчанию. Свои выходы останутся.", ("🗑 Убрать", act.data("offok")), act.data())


@act("offok")
async def _off_ok(cb: CallbackQuery, state: FSMContext, arg: str) -> None:
    await jobs.start(cb, "Подписка убирается", "xray", "sub", "off", *(["down"] if arg == "down" else []), back_to="xs")
