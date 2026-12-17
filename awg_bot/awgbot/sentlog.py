"""sentlog.py — чистка чата от старых уведомлений.

Уведомления бота (клиент онлайн/офлайн, вход в веб-панель, события сервера,
сроки клиентов от таймера awg2) записываются в журнал строкой
«время<TAB>чат<TAB>сообщение<TAB>вид<TAB>бот». Раз в CLEAN_INTERVAL бот удаляет из
каждого чата уведомления старше KEEP_AFTER, кроме KEEP_LAST самых свежих из
них. Экраны бота, файлы автобэкапа и поздравления сюда не попадают.

Telegram даёт боту удалить своё сообщение в первые 48 часов: то, что не
удалилось (бот стоял дольше), остаётся в чате и уходит из журнала.
Журнал пишут три процесса (бот, веб-панель и таймер awg2) — под flock на
самом файле; чистка переписывает его на месте под тем же замком.
Бот — его id (начало токена): номера сообщений у каждого бота свои, и после
смены токена записи прежнего бота просто забываются — новый бот по ним
удалил бы свои сообщения.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import time
from collections import defaultdict
from contextlib import contextmanager
from typing import Iterator

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter, TelegramServerError

from . import store

log = logging.getLogger("awgbot.sentlog")

PATH = store.STATE_DIR / "notify_sent.tsv"
KEEP_AFTER = 25 * 3600
KEEP_LAST = 3
CLEAN_INTERVAL = int(os.environ.get("AWG_CLEAN_INTERVAL", 1800))
SETTING = "notify_clean"                        # "0" — выключено, иначе включено
BATCH = 100                                     # deleteMessages: до 100 за раз

Entry = tuple[int, int, int, str, int]          # время, чат, сообщение, вид, бот
Key = tuple[int, int, int]                      # бот, чат, сообщение


def enabled() -> bool:
    return store.setting(SETTING, "1") != "0"


def set_enabled(on: bool) -> None:
    store.set_setting(SETTING, "1" if on else "0")


@contextmanager
def _locked() -> Iterator:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(PATH, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "r+", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield f


def _line(e: Entry) -> str:
    return "%d\t%d\t%d\t%s\t%d\n" % e


def record(bot_id: int, chat: int, msg: int, kind: str, now: float | None = None) -> None:
    """Уведомление ушло — запомнить. Ошибка записи не мешает отправке."""
    line = _line((int(now if now is not None else time.time()), int(chat), int(msg), kind, int(bot_id)))
    try:
        with _locked() as f:
            f.write(line)
    except (OSError, ValueError) as e:
        log.warning("Журнал уведомлений не пишется: %s", e)


def note(chat: int, msg: object, kind: str, bot: object = None) -> None:
    """record по ответу send_message (Message, бот — его же): без номера или
    бота — ничего."""
    mid = getattr(msg, "message_id", None)
    bid = getattr(bot if bot is not None else getattr(msg, "bot", None), "id", None)
    if isinstance(mid, int) and isinstance(bid, int):
        record(bid, chat, mid, kind)


def _parse(text: str) -> list[Entry]:
    out: list[Entry] = []
    for line in text.splitlines():
        p = line.split("\t")
        if len(p) != 5:
            continue
        try:
            out.append((int(p[0]), int(p[1]), int(p[2]), p[3], int(p[4])))
        except ValueError:
            continue
    return out


def read() -> list[Entry]:
    try:
        return _parse(PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        log.warning("Журнал уведомлений не читается: %s", e)
        return []


def due(entries: list[Entry], now: float) -> list[Entry]:
    """Что удалить: в каждом чате — старше KEEP_AFTER, кроме KEEP_LAST
    самых свежих из них."""
    old: dict[int, list[Entry]] = defaultdict(list)
    for e in entries:
        if now - e[0] > KEEP_AFTER:
            old[e[1]].append(e)
    out: list[Entry] = []
    for chat in sorted(old):
        rows = sorted(old[chat], key=lambda e: (e[0], e[2]), reverse=True)
        out += rows[KEEP_LAST:]
    return out


def forget(done: set[Key], bot_id: int | None = None) -> None:
    """Убрать из журнала обработанные (удалённые или безнадёжные) записи;
    bot_id — и все записи других ботов, а также строки не того вида."""
    if not done and bot_id is None:
        return
    try:
        with _locked() as f:
            f.seek(0)
            text = f.read()
            rows = _parse(text)
            keep = [e for e in rows if (e[4], e[1], e[2]) not in done and (bot_id is None or e[4] == bot_id)]
            if len(keep) == len(rows) and len(rows) == len(text.splitlines()):
                return
            f.seek(0)
            f.truncate()
            f.write("".join(_line(e) for e in keep))
    except (OSError, ValueError) as e:
        log.warning("Журнал уведомлений не переписан: %s", e)


async def _delete(bot: Bot, chat: int, ids: list[int]) -> bool:
    """False — Telegram просит подождать или недоступен: на следующем проходе."""
    try:
        await bot.delete_messages(chat, ids)
    except (TelegramRetryAfter, TelegramNetworkError, TelegramServerError) as e:
        log.info("Чистка чата %s отложена: %s", chat, e)
        return False
    except TelegramAPIError as e:
        # Чат закрыт или сообщения уже не удалить — запись больше не нужна
        log.info("Чистка чата %s: %s", chat, e)
    return True


async def clean(bot: Bot, now: float | None = None) -> int:
    """Один проход. Итог — сколько сообщений отправлено на удаление."""
    if not enabled():
        return 0
    rows = [e for e in read() if e[4] == bot.id]
    by_chat: dict[int, list[int]] = defaultdict(list)
    for _, chat, msg, _, _ in due(rows, time.time() if now is None else now):
        by_chat[chat].append(msg)
    done: set[Key] = set()
    for chat, ids in by_chat.items():
        for i in range(0, len(ids), BATCH):
            part = sorted(ids[i:i + BATCH])
            if not await _delete(bot, chat, part):
                break
            done |= {(bot.id, chat, m) for m in part}
    forget(done, bot.id)
    if done:
        log.info("Чистка уведомлений: удалено %d", len(done))
    return len(done)


async def loop(bot: Bot) -> None:
    await asyncio.sleep(60)
    while True:
        try:
            await clean(bot)
        except asyncio.CancelledError:
            raise
        except Exception:                                   # noqa: BLE001
            log.exception("Ошибка в чистке уведомлений")
        await asyncio.sleep(CLEAN_INTERVAL)
