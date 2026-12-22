"""monitor.py — уведомления о клиентах с #ping в заметке: AWG и WG +
обфускатора (у них заметка под ключом «wgobf:имя»).

Один раз — когда клиент пропал (🔴), один раз — когда вернулся (🟢, со
временем отсутствия). Пока состояние не меняется, бот молчит. 🟢 уходит
только в пару к отправленному 🔴 (в том числе до перезапуска бота). После
перезапуска офлайн-клиенты просто запоминаются, без уведомлений. Не дошло
никому (Telegram недоступен) — повтор на следующем проходе.

Состояние переживает перезапуск (формат прежних версий):
    {имя: {"since": <последняя активность>, "notified": <отправлено ли 🔴>,
           "pub": <ключ клиента: по нему запись переезжает при переименовании>}}
Перезапуск awg0 обнуляет рукопожатия, поэтому последнее известное бот помнит
сам — monitor_seen.json: {имя: {"hs": …, "pub": …, "zero": <с какого времени
awg0 работает, а рукопожатия нет>}}. Клиенту даётся OFFLINE_AFTER вернуться.
Сроки клиентов здесь не проверяются: блокирует их таймер awg2, он же и
сообщает об этом владельцам и админам. Клиент, который ни разу не
подключался, не считается пропавшим.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

from aiogram import Bot
from aiogram.exceptions import (TelegramAPIError, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter,
                                TelegramServerError)

from . import access, api, sentlog, store, ui
from .ui import esc

log = logging.getLogger("awgbot.monitor")

# 5 минут, а не 3: с PersistentKeepalive = 25 рукопожатие обновляется
# примерно раз в 2 минуты, и три минуты давали ложные 🔴 от одной потери.
OFFLINE_AFTER = int(os.environ.get("AWG_MON_OFFLINE_AFTER", 5 * 60))
CHECK_INTERVAL = 60
SEEN = store.STATE_DIR / "monitor_seen.json"

# Чьих клиентов не было на прошлом проходе: awg → {имена}, wgobf → {…}
_missing: dict[str, set[str]] = {}


def _load() -> dict[str, dict[str, Any]]:
    state: dict[str, dict[str, Any]] = {}
    for name, val in store.load(store.MONITOR).items():
        if isinstance(val, dict):
            since = val.get("since")
            state[name] = {"since": int(since) if isinstance(since, (int, float)) else 0,
                           "notified": bool(val.get("notified", True)),
                           **({"pub": val["pub"]} if isinstance(val.get("pub"), str) else {})}
        elif val == "offline":                      # самый старый формат
            state[name] = {"since": 0, "notified": True}
    return state


async def _send(bot: Bot, text: str) -> bool:
    """False — не дошло никому, а позже может дойти."""
    ok = retry = False
    for uid in access.all_ids():
        for attempt in (1, 2):
            try:
                msg = await bot.send_message(uid, text)
                sentlog.note(uid, msg, "ping", bot)
                ok = True
                break
            except TelegramRetryAfter as e:
                if attempt == 2:
                    retry = True
                    break
                await asyncio.sleep(min(int(e.retry_after) + 1, 60))
            except TelegramForbiddenError:
                log.warning("Админ %s заблокировал бота — уведомления ему не доходят", uid)
                break
            except TelegramAPIError as e:
                log.warning("Уведомление %s не ушло: %s", uid, e)
                retry = retry or isinstance(e, (TelegramNetworkError, TelegramServerError))
                break
            except Exception as e:                          # noqa: BLE001
                # Ошибки SOCKS-прокси aiogram не оборачивает в свои
                log.warning("Уведомление %s не ушло: %s: %s", uid, type(e).__name__, e)
                retry = True
                break
    return ok or not retry


def _forget_notes(kind: str, gone: set[str]) -> None:
    """Заметки удалённых клиентов — прочь, но только если клиента нет второй
    проход подряд: при переименовании список клиентов уже новый, а заметка ещё
    под старым именем — сразу удалённая, она пропала бы вместе с #ping."""
    for name in gone & _missing.get(kind, set()):
        store.drop_note(name)
    _missing[kind] = gone


def _move_renamed(table: dict[str, dict[str, Any]], pubs: dict[str, str]) -> None:
    """Клиента переименовали (ключ тот же, имя новое) — его запись переезжает.
    pubs: {имя: ключ} нынешних клиентов; записям прежних версий ключ дописываем."""
    names = {pub: name for name, pub in pubs.items() if pub}
    for old in list(table):
        entry = table[old]
        if old in pubs:
            if pubs[old]:
                entry["pub"] = pubs[old]
            continue
        new = names.get(entry.get("pub") or "")
        if new and new not in table:
            table[new] = table.pop(old)


def _card(c: dict) -> str:
    note = store.strip_tag(store.note(c.get("_key") or c["name"]))
    kind = " · WG + обфускатор" if c.get("_key") else ""
    return (f"👤 {esc(c['name'])}{kind}\nIP: <code>{esc(c['ip'])}</code>"
            + (f"\nЗаметка: {esc(note)}" if note else ""))


async def _wgobf_watched(notes: dict[str, str], now: int) -> list[dict] | None:
    """Клиенты обфускатора с #ping. Заметки удалённых — прочь; обфускатор
    удалён (список пуст) — все его заметки тоже. Нет ответа awg2 — None:
    ни заметки, ни состояние этих клиентов не трогаем."""
    rows = await api.data("wgobf", "clients")
    if not isinstance(rows, list):
        return None
    alive = {store.WGOBF + c["name"] for c in rows if isinstance(c, dict) and c.get("name")}
    _forget_notes("wgobf", {n for n in notes if n.startswith(store.WGOBF) and n not in alive})
    out = []
    for c in rows:
        key = store.WGOBF + str(c.get("name") or "")
        if key in alive and store.MONITOR_TAG in notes.get(key, "").lower() and isinstance(c.get("ago"), int):
            out.append({"name": c["name"], "ip": c.get("ip") or "", "handshake": now - c["ago"], "_key": key,
                        "pub": c.get("pub") or ""})
    return out


async def _server_exists() -> bool:
    """Есть ли awg0.conf; при недоступном API — считаем, что нет (не чистим)."""
    info = await api.data("server", "info")
    return isinstance(info, dict) and bool(info.get("exists"))


async def _awg_watched(ping: list[dict], now: int) -> tuple[list[dict], set[str]]:
    """Клиенты AWG с #ping, о ком есть что сказать, и те, о ком пока неизвестно.
    Рукопожатия нет (awg0 перезапускали) — берём последнее запомненное; ни разу
    не подключавшийся клиент не «пропадал» — о нём молчим."""
    seen = {k: v for k, v in store.load(SEEN).items() if isinstance(v, dict) and isinstance(v.get("hs"), int)}
    before = {k: dict(v) for k, v in seen.items()}
    _move_renamed(seen, {c["name"]: c.get("pub") or "" for c in ping
                         # Имя то же, а ключ новый — другой клиент: чужое рукопожатие ему не достаётся
                         if not (seen.get(c["name"], {}).get("pub") and seen[c["name"]]["pub"] != c.get("pub"))})
    watched, lost = [], []
    for c in ping:
        if c.get("handshake"):
            seen[c["name"]] = {"hs": int(c["handshake"]), "pub": c.get("pub") or ""}
            watched.append(c)
        elif c["name"] in seen and seen[c["name"]].get("pub") == (c.get("pub") or ""):
            lost.append(c)
        else:
            seen.pop(c["name"], None)
    for name in set(seen) - {c["name"] for c in ping}:
        del seen[name]
    unknown: set[str] = set()
    if lost:
        info = await api.data("server", "info")
        up = isinstance(info, dict) and bool(info.get("up"))
        for c in lost:
            entry = seen[c["name"]]
            if not up:                      # awg0 лежит — об этом своё уведомление, а не 🔴 на каждого
                entry.pop("zero", None)
                unknown.add(c["name"])
                continue
            if not isinstance(entry.get("zero"), int) or entry["zero"] > now:
                entry["zero"] = now
            if now - entry["zero"] < OFFLINE_AFTER:
                unknown.add(c["name"])      # ещё может вернуться
            else:
                watched.append({**c, "handshake": min(entry["hs"], entry["zero"])})
    if seen != before:
        store.save(SEEN, seen)
    return watched, unknown


async def tick(bot: Bot, state: dict[str, dict[str, Any]], primed: bool) -> bool:
    """Один проход: уведомления и состояние. False — список клиентов не получен."""
    rows = await api.data("clients", "list")
    if not isinstance(rows, list):
        return False
    notes = store.notes()
    # Заметки удалённых клиентов (в том числе из меню awg2) — прочь: иначе
    # новый клиент с тем же именем унаследует чужой #ping
    alive = {c["name"] for c in rows}
    # Пустой список отдаётся и когда сервера нет (сброс, восстановление из
    # бэкапа): тогда заметки и #ping не трогаем, они вернутся вместе с
    # клиентами. Сервер есть, а клиентов ноль (последнего удалили из меню
    # awg2) — чистим, иначе новый клиент с тем же именем унаследует чужое.
    if alive or await _server_exists():
        _forget_notes("awg", {n for n in notes if n not in alive and not n.startswith(store.WGOBF)})
    now = int(time.time())
    watched, unknown = await _awg_watched([c for c in rows if store.MONITOR_TAG in notes.get(c["name"], "").lower()
                                           and not c.get("blocked")], now)
    wg = await _wgobf_watched(notes, now)
    watched += wg or []
    _move_renamed(state, {**{c["name"]: c.get("pub") or "" for c in rows if c["name"] in unknown},
                          **{c.get("_key") or c["name"]: c.get("pub") or "" for c in watched}})
    for c in watched:
        key = c.get("_key") or c["name"]
        hs = int(c["handshake"])
        off = now - hs >= OFFLINE_AFTER
        entry = state.get(key)
        if off and entry is None:
            if primed and not await _send(bot, f"🔴 <b>Клиент офлайн</b>\n\n{_card(c)}\n"
                                               f"Последняя активность: {ui.fmt_dur(now - hs)} назад"):
                continue
            state[key] = {"since": hs, "notified": primed, "pub": c.get("pub") or ""}
        elif not off and entry is not None:
            if entry.get("notified"):
                gone = f"\nОтсутствовал: {ui.fmt_dur(now - int(entry['since']))}" if entry.get("since") else ""
                if not await _send(bot, f"🟢 <b>Клиент снова онлайн</b>\n\n{_card(c)}{gone}"):
                    continue
            state.pop(key, None)
    names = {c.get("_key") or c["name"] for c in watched} | unknown
    # Нет ответа по обфускатору — их состояние остаётся: иначе тот же офлайн-клиент
    # при следующем ответе дал бы второе 🔴
    for stale in [k for k in state if k not in names and not (wg is None and k.startswith(store.WGOBF))]:
        state.pop(stale)
    store.save(store.MONITOR, state)
    return True


async def loop(bot: Bot) -> None:
    log.info("Мониторинг активности: маркер %s, порог %d мин", store.MONITOR_TAG, OFFLINE_AFTER // 60)
    state = _load()
    primed = False                  # первый проход только запоминает картину
    while True:
        try:
            if await tick(bot, state, primed):
                primed = True
        except asyncio.CancelledError:
            raise
        except Exception:                                   # noqa: BLE001
            log.exception("Ошибка в цикле мониторинга")
        await asyncio.sleep(CHECK_INTERVAL)
