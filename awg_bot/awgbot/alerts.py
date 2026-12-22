"""alerts.py — уведомления о сервере и автобэкапы в Telegram.

Раз в CHECK_INTERVAL бот смотрит сводку awg2 и сам сервер и пишет
владельцам и админам, когда что-то случилось:

  iface   awg0 упал (две проверки подряд) и снова поднялся — с временем простоя;
  warp    WARP упал (health-check увёл клиентов напрямую — сразу; туннель не
          поднялся после перезагрузки — две проверки подряд) или не отвечает
          (поднят, а Cloudflare молчит: без health-check это проверяет бот сам,
          две проверки подряд) и снова работает;
  reboot  сервер перезагрузился (сменился boot_id);
  cert    сертификат Mini App скоро истечёт — значит, продление не сработало;
  disk    диск заполнен на DISK_WARN% (повтор — только после спада ниже DISK_OK%);
  update  вышла новая версия AWG Toolza — одной строкой, «Обновить» и «Что нового»;
  kernel  новое ядро: модуль AWG к нему собран — пора перезагрузиться; ядро без
          модуля — после перезагрузки VPN не поднимется. Модуль под новые ядра
          awg2 собирает сам (таймер): о ядре без модуля — только если автосборка
          не справилась (с её причиной) или молчит KERNEL_FIX_WAIT;
  support по пятницам — напоминание поддержать проект, только владельцам;
  newyear 1 января в 00:01 по времени получателя — поздравление с Новым годом,
          владельцам и админам (часовой пояс — из браузера, когда человек
          открывает Mini App или веб-панель; не открывал — Москва).

Каждое событие — один раз, пока не сменится (новая версия, другое ядро).
«Сообщено» — только когда дошло хотя бы одному: Telegram недоступен — повтор на
следующей проверке.
Сроки и лимиты трафика клиентов сообщает таймер awg2: он работает и без бота.

Автобэкап: полный бэкап раз в день или неделю — файлом в чат, только
владельцам (в нём приватные ключи). На сервере остаются последние keep. Не
дошёл — через час уходит тот же файл, а не новый: иначе ротация вытеснила бы
прежние копии.

  alerts.json        настройки: выключенные уведомления, режим автобэкапа;
  alerts_state.json  что уже сообщено (ведёт только цикл);
  autobackup.json    последний автобэкап и его ошибка;
  user_tz.json       часовые пояса из Mini App и веб-панели (0 — веб-панель);
  newyear.json       кого и с каким годом уже поздравили.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import shutil
import ssl
import time
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import (TelegramAPIError, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter,
                                TelegramServerError)
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup

from . import access, api, sentlog, store, ui
from .ui import esc

log = logging.getLogger("awgbot.alerts")

CONFIG = store.STATE_DIR / "alerts.json"
STATE = store.STATE_DIR / "alerts_state.json"
BACKUP_STATE = store.STATE_DIR / "autobackup.json"

CHECK_INTERVAL = int(os.environ.get("AWG_ALERTS_INTERVAL", 120))
IFACE_STRIKES = 2
# Проба через выход Xray — запрос по чужой сети: одна-две неудачи подряд обычны и при
# рабочем выходе. Тревога — после трёх, «снова работает» — после двух удачных; сразу
# после восстановления новая тревога — только о долгом сбое (выход то есть, то нет)
XRAY_STRIKES = 3
XRAY_OK = 2
XRAY_CALM = 3600
XRAY_AGAIN = 8
DISK_WARN, DISK_OK = 90, 85
BOOT_ID = Path(os.environ.get("AWG_BOOT_ID", "/proc/sys/kernel/random/boot_id"))
CERT_FULL = Path(os.environ.get("AWG_CERT_FULL", "/etc/awg2/cert/fullchain.pem"))
DISK_PATH = os.environ.get("AWG_DISK_PATH", "/")
SEND_MAX = 49 * 1024 * 1024                     # документ бота — до 50 МБ
KERNEL_FIX_WAIT = 3 * 3600                      # автосборка модуля молчит — сообщить о ядре без модуля

# id, подпись кнопки (полстроки в боте), полное название
KINDS = [("iface", "awg0 упал", "awg0 упал и поднялся"), ("warp", "WARP упал", "WARP упал или не отвечает и снова работает"),
         ("xray", "Xray не идёт", "Xray: через выход трафик не идёт и снова работает"),
         ("exits", "Exit-ноды", "Exit-нода не отвечает и снова работает: общий выход переключается сам"),
         ("reboot", "Перезагрузка", "Сервер перезагрузился"),
         ("update", "Новая версия", "Новая версия Тулзы"), ("kernel", "Новое ядро", "Новое ядро: модуль AWG и перезагрузка"),
         ("cert", "Сертификат", "Сертификат Mini App истекает"), ("disk", f"Диск {DISK_WARN}%", f"Диск заполнен на {DISK_WARN}%"),
         ("support", "Поддержка", "Пятница: поддержать проект"),
         ("newyear", "Новый год", "1 января в 00:01: поздравление с Новым годом")]
KIND_IDS = {k for k, _, _ in KINDS}
BACKUP_MODES = {"off": "выключен", "day": "ежедневно", "week": "еженедельно"}
BACKUP_PERIOD = {"day": 86400, "week": 7 * 86400}
BACKUP_KEEP = (3, 7, 14, 30)
# Напоминание о поддержке: пятница, с полудня по времени сервера, раз в неделю;
# первое — не раньше чем через SUPPORT_GRACE после установки или обновления бота
SUPPORT_WDAY, SUPPORT_HOUR = 4, 12
SUPPORT_GRACE = 3 * 86400
SUPPORT_TEXT = ("☕️ <b>С пятницей!</b>\n"
                "AWG Toolza бесплатна и растёт благодаря тем, кому она помогает. "
                "Если Тулза тебя выручает — поддержи проект: так выходят новые версии 💚")
SUPPORT_BUTTON = ("☕️ Поддержать", ui.SUPPORT_URL, "success")

# Поздравление с Новым годом: 1 января в 00:01 по времени получателя
NEWYEAR_STATE = store.STATE_DIR / "newyear.json"
USER_TZ = store.STATE_DIR / "user_tz.json"
NEWYEAR_TZ = "Europe/Moscow"                    # пояс тех, кто панель не открывал
NEWYEAR_MINUTE = 1                              # 00:01
NEWYEAR_WAKE = 3600                             # не дольше: новые админы и пояса
NEWYEAR_RETRY = 300.0                           # Telegram недоступен — повтор


EXIT_WHY = {"silent": "не отвечает", "nonet": "без выхода в интернет", "link": "лежит: интерфейс не поднят"}


def exits_dead(raw: object) -> dict[str, str]:
    """«nl1:silent,de1:nonet» из сводки awg2 → {нода: причина}."""
    out: dict[str, str] = {}
    for part in str(raw or "").split(","):
        n, _, why = part.strip().partition(":")
        if n:
            out[n] = why or "silent"
    return out


def _as_int(value: object, default: int = 0) -> int:
    try:
        return int(value or default)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default


# ── Настройки ─────────────────────────────────────────────
def config() -> dict[str, Any]:
    data = store.load(CONFIG)
    off = data.get("off") if isinstance(data.get("off"), list) else []
    bk = data.get("backup") if isinstance(data.get("backup"), dict) else {}
    mode = bk.get("mode") if bk.get("mode") in BACKUP_MODES else "off"
    keep = bk.get("keep") if bk.get("keep") in BACKUP_KEEP else 7
    return {"off": [k for k in off if isinstance(k, str)], "backup": {"mode": mode, "keep": keep}}


def enabled(kind: str) -> bool:
    return kind not in config()["off"]


def set_enabled(kind: str, on: bool) -> None:
    cfg = config()
    off = [k for k in cfg["off"] if k != kind] + ([] if on else [kind])
    store.save(CONFIG, {"off": off, "backup": cfg["backup"]})


def set_backup(mode: str | None = None, keep: int | None = None) -> None:
    """Включение автобэкапа (или смена режима) — первый бэкап на ближайшей
    проверке: сразу видно, что файлы до чата доходят."""
    cfg = config()
    bk = dict(cfg["backup"])
    if mode in BACKUP_MODES:
        if mode != bk["mode"] and mode != "off":
            store.save(BACKUP_STATE, {})
        bk["mode"] = mode
    if keep in BACKUP_KEEP:
        bk["keep"] = keep
    store.save(CONFIG, {"off": cfg["off"], "backup": bk})


def backup_info() -> dict[str, Any]:
    """last — когда бэкап последний раз удался; next — следующая попытка
    (после неудачи — повтор через час)."""
    st = store.load(BACKUP_STATE)
    bk = config()["backup"]
    last = _as_int(st.get("last"))
    slot = _as_int(st.get("slot"), last)
    nxt = None
    if bk["mode"] in BACKUP_PERIOD:
        nxt = _as_int(st.get("retry_at")) or (slot + BACKUP_PERIOD[bk["mode"]] if slot else None)
    return {**bk, "last": last or None, "ok": bool(st.get("ok")), "error": str(st.get("error") or ""),
            "next": nxt}


def overview() -> dict[str, Any]:
    """Для экранов бота и панели."""
    off = config()["off"]
    return {"kinds": [{"id": k, "short": short, "label": label, "on": k not in off} for k, short, label in KINDS],
            "backup": backup_info(), "interval": CHECK_INTERVAL, "clean": sentlog.enabled()}


# ── Отправка ──────────────────────────────────────────────
async def _try(fn, uid: int, kind: str = "") -> str:    # type: ignore[no-untyped-def]
    """"ok" — дошло; "retry" — Telegram недоступен, позже может дойти; "no" —
    повторять незачем (бота заблокировали, чата нет)."""
    for attempt in (1, 2):
        try:
            msg = await fn(uid)
            if kind:
                sentlog.note(uid, msg, kind)
            return "ok"
        except TelegramRetryAfter as e:
            if attempt == 2:
                return "retry"
            await asyncio.sleep(min(int(e.retry_after) + 1, 60))
        except TelegramForbiddenError:
            log.warning("%s заблокировал бота — уведомления ему не доходят", uid)
            return "no"
        except TelegramAPIError as e:
            log.warning("Уведомление %s не ушло: %s", uid, e)
            return "retry" if isinstance(e, (TelegramNetworkError, TelegramServerError)) else "no"
        except Exception as e:                              # noqa: BLE001
            # Ошибки SOCKS-прокси aiogram не оборачивает в свои
            log.warning("Уведомление %s не ушло: %s: %s", uid, type(e).__name__, e)
            return "retry"
    return "retry"


async def _deliver(fn, uid: int, kind: str = "") -> bool:    # type: ignore[no-untyped-def]
    """kind — уведомление: оно попадёт в журнал, и старое бот уберёт из чата."""
    return await _try(fn, uid, kind) == "ok"


def _settled(results: list[str]) -> bool:
    """Сообщено: дошло хотя бы одному — или повтор никому не поможет."""
    return "ok" in results or "retry" not in results


async def notify(bot: Bot, text: str, markup: InlineKeyboardMarkup | None = None,
                 owner_markup: bool = False) -> bool:
    """Владельцам и приглашённым админам. owner_markup — кнопка ведёт в раздел
    владельца: админу она ответила бы только «настраивает владелец».
    False — не дошло никому, повторить позже."""
    owners = access.owners()
    res = []
    for uid in sorted(access.all_ids()):
        kb = markup if not owner_markup or uid in owners else None
        res.append(await _try(lambda u, kb=kb: bot.send_message(u, text, reply_markup=kb), uid, "alert"))
    return _settled(res)


# Сбой awg0, WARP и Xray в alerts_state.json: «p» — сколько проверок подряд, «p_since» —
# с какого времени, «p_sent» — сообщено, «p_lost» — сообщить не вышло, «p_back» —
# когда снова заработало (сообщение об этом ещё не дошло)
def _open(st: dict[str, Any], p: str) -> bool:
    return bool(st.get(f"{p}_sent") or st.get(f"{p}_lost"))


def _forget(st: dict[str, Any], p: str) -> None:
    for k in (f"{p}_down", f"{p}_since", f"{p}_sent", f"{p}_lost", f"{p}_back"):
        st.pop(k, None)


def _reported(st: dict[str, Any], p: str, ok: bool) -> None:
    if ok:
        st[f"{p}_sent"] = True
        st.pop(f"{p}_lost", None)
    else:
        st[f"{p}_lost"] = True


async def _recovered(bot: Bot, st: dict[str, Any], p: str, what: str, now: int) -> None:
    """Сбой кончился — «снова работает» с простоем. Не дошло — повтор на следующей проверке."""
    back = _as_int(st.setdefault(f"{p}_back", now), now)
    gone = ui.fmt_dur(back - _as_int(st.get(f"{p}_since"), now))
    lost = "" if st.get(f"{p}_sent") else "\nСообщение о сбое не дошло: Telegram был недоступен."
    if await notify(bot, f"🟢 <b>{what} снова работает</b>\nПростой: около {gone}{lost}"):
        _forget(st, p)


# ── Проверки ──────────────────────────────────────────────
def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _uptime() -> int:
    try:
        return int(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        return 0


def disk_pct() -> int:
    try:
        u = shutil.disk_usage(DISK_PATH)
    except OSError:
        return 0
    return int(u.used * 100 / u.total) if u.total else 0


def cert_dates() -> tuple[int, int] | None:
    """(выдан, истекает) сертификата Mini App; None — его нет."""
    if not CERT_FULL.is_file():
        return None
    try:
        info = ssl._ssl._test_decode_cert(str(CERT_FULL))      # type: ignore[attr-defined]
        return int(ssl.cert_time_to_seconds(info["notBefore"])), int(ssl.cert_time_to_seconds(info["notAfter"]))
    except (OSError, ValueError, KeyError, ssl.SSLError):
        return None


def update_text(d: dict[str, Any], upd: str) -> str:
    """Уведомление о новой версии — одна строка: в шторке телефона виден весь
    текст сообщения. Что вошло в релиз — за кнопкой «Что нового»."""
    beta = " бета" if d.get("channel") == "beta" else ""
    return f"🚀 AWG Toolza{beta}: есть обновление <b>{esc(upd)}</b>"


def _zone(name: object) -> tzinfo | None:
    if not isinstance(name, str) or not name or len(name) > 64:
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):           # нет такого пояса или базы tzdata
        return None


def remember_tz(uid: int, name: object) -> None:
    """Часовой пояс из браузера — Mini App (uid пользователя Telegram) или
    веб-панели (0: в ней один пользователь — владелец сервера). Пишем только
    при смене: /api/me зовётся на каждом открытии."""
    if _zone(name) is None:
        return
    data = store.load(USER_TZ)
    if data.get(str(uid)) != name:
        data[str(uid)] = name
        store.save(USER_TZ, data)


def user_zone(uid: int) -> tzinfo:
    """Свой пояс из Mini App; у владельца — ещё и из веб-панели; иначе Москва."""
    data = store.load(USER_TZ)
    keys = [str(uid)] + (["0"] if uid in access.owners() else [])
    for key in keys:
        z = _zone(data.get(key))
        if z:
            return z
    return _zone(NEWYEAR_TZ) or timezone(timedelta(hours=3))


def newyear_text(year: int) -> str:
    return (f"🎄 <b>С Новым {year} годом!</b>\n"
            "Спасибо, что пользуешься AWG Toolza, и спасибо за поддержку — с ней Тулза растёт и становится лучше.\n"
            "Пусть в новом году всё подключается с первого раза, блокировки обходятся сами, "
            "а сервер не просит перезагрузки 🎆\n"
            "Хороших праздников! 🥂")


async def newyear_tick(bot: Bot, now: float) -> float:
    """Поздравить тех, у кого уже 1 января 00:01 (и позже в тот же день — бот
    мог быть выключен в полночь), раз в год. Итог — секунды до ближайших 00:01."""
    st = store.load(NEWYEAR_STATE)
    sent = st.get("sent") if isinstance(st.get("sent"), dict) else {}
    wait, changed = float(NEWYEAR_WAKE), False
    for uid in sorted(access.all_ids()):
        z = user_zone(uid)
        local = datetime.fromtimestamp(now, z)
        start = datetime(local.year, 1, 1, 0, NEWYEAR_MINUTE, tzinfo=z)
        if local.month == 1 and local.day == 1 and local >= start:
            if sent.get(str(uid)) != local.year and enabled("newyear"):
                text = newyear_text(local.year)
                if await _try(lambda u, t=text: bot.send_message(u, t), uid) == "retry":
                    wait = min(wait, NEWYEAR_RETRY)
                else:
                    sent[str(uid)] = local.year
                    changed = True
            start = datetime(local.year + 1, 1, 1, 0, NEWYEAR_MINUTE, tzinfo=z)
        elif local >= start:
            start = datetime(local.year + 1, 1, 1, 0, NEWYEAR_MINUTE, tzinfo=z)
        wait = min(wait, start.timestamp() - now)
    if changed:
        store.save(NEWYEAR_STATE, {"sent": sent})
    return max(wait, 1.0)


async def newyear_loop(bot: Bot) -> None:
    """Отдельно от цикла проверок (раз в 2 минуты): поздравление — ровно в 00:01."""
    while True:
        try:
            wait = await newyear_tick(bot, time.time())
        except asyncio.CancelledError:
            raise
        except Exception:                                   # noqa: BLE001
            log.exception("Ошибка в поздравлении с Новым годом")
            wait = 600.0
        await asyncio.sleep(min(wait, NEWYEAR_WAKE))


async def support_tick(bot: Bot, st: dict[str, Any], now: int) -> None:
    """Пятничное напоминание — владельцам: админы сервер не оплачивают."""
    since = _as_int(st.setdefault("support_since", now), now)
    st["support_since"] = since
    if since > now:                                 # часы уходили вперёд — отсчёт заново
        since = st["support_since"] = now
    lt = time.localtime(now)
    week = time.strftime("%G-W%V", lt)
    if (lt.tm_wday != SUPPORT_WDAY or lt.tm_hour < SUPPORT_HOUR or st.get("support") == week
            or now - since < SUPPORT_GRACE or not enabled("support")):
        return
    markup = ui.kb(ui.Row(SUPPORT_BUTTON))
    if _settled([await _try(lambda u: bot.send_message(u, SUPPORT_TEXT, reply_markup=markup), uid, "support")
                 for uid in sorted(access.owners())]):
        st["support"] = week


async def tick(bot: Bot, st: dict[str, Any]) -> bool:
    """Один проход. False — сводка awg2 не получена."""
    d = await api.data("status")
    if not isinstance(d, dict):
        return False
    now = int(time.time())
    host = esc(d.get("host") or "сервер")

    # Перезагрузка: boot_id меняется при каждой загрузке ядра
    boot = _read(BOOT_ID)
    if boot:
        told = True
        if st.get("boot") and st["boot"] != boot and enabled("reboot"):
            s = d.get("server") or {}
            awg = ("🟢 awg0 работает" if s.get("up") else "🔴 awg0 не поднялся") if s.get("exists") else ""
            told = await notify(bot, f"🔄 <b>{host}</b> перезагрузился — работает {ui.fmt_dur(_uptime())}"
                                + (f"\n{awg}" if awg else ""),
                         None if not s.get("exists") or s.get("up") else ui.kb(("🛠 Починить", "srv:repair")))
        if told:
            st["boot"] = boot

    # awg0: две проверки подряд — перезапуск из меню или бота не тревога
    s = d.get("server") or {}
    if s.get("exists") and not s.get("up"):
        st["down"] = _as_int(st.get("down")) + 1
        if st["down"] == 1:
            st["down_since"] = now
        st.pop("down_back", None)
        if st["down"] >= IFACE_STRIKES and not st.get("down_sent") and enabled("iface"):
            _reported(st, "down", await notify(bot, f"🔴 <b>{host}: awg0 не работает</b> — клиенты без связи.\n"
                                                    "Сервер → 🛠 Починить.", ui.kb(("🛠 Починить", "srv:repair"))))
    else:
        st.pop("down", None)
        # «Снова работает» — только если awg0 и правда поднят: сервер могли
        # удалить (сброс) — это не восстановление
        if _open(st, "down") and s.get("exists") and s.get("up"):
            await _recovered(bot, st, "down", f"{host}: awg0", now)
        else:
            _forget(st, "down")

    # WARP упал: включён, а туннеля нет — клиенты WARP идут напрямую, с IP
    # сервера (или ждут его без интернета — режим «блокировать»). Увёл их health-check (метка failover) — сразу: он уже проверил
    # трижды; иначе две проверки подряд — перезапуск из меню или бота не тревога.
    # WARP не отвечает: warp0 поднят, а Cloudflare молчит — клиенты WARP без
    # интернета. Без health-check это проверяет бот сам (с ним — health-check)
    t = d.get("tunnels") or {}
    failed, dead, health, failover, unsure = bool(t.get("warp_failed")), False, False, False, False
    if (failed or t.get("warp") == "up") and enabled("warp"):
        # Пока сбой не закрыт — пинг и с health-check: «снова работает» только по ответу Cloudflare
        p = await api.data("warp", "probe", *(("ping",) if _open(st, "warp") else ()), timeout=30)
        if isinstance(p, dict):
            health, failover = bool(p.get("health")), bool(p.get("failover"))
            dead = not failed and p.get("up") is True and p.get("ok") is False
        # Проба не ответила или туннель не поднят — неизвестно: это и не сбой, и не
        # «снова работает». С health-check поднятый WARP без сбоя не пингуют — ответа нет
        works = isinstance(p, dict) and p.get("up") is True and (p.get("ok") is True or not _open(st, "warp"))
        unsure = not failed and not dead and not works
    if unsure:
        pass                                        # состояние прежнее — до следующей проверки
    elif failed or dead:
        st.pop("warp_back", None)
        st["warp_down"] = _as_int(st.get("warp_down")) + 1
        if st["warp_down"] == 1:
            st["warp_since"] = now
        need = 1 if failed and failover else IFACE_STRIKES
        if st["warp_down"] >= need and not st.get("warp_sent") and enabled("warp"):
            if failed and t.get("warp_block"):
                # «Если туннель упал → блокировать»: клиенты ждут WARP, а не уходят напрямую
                ok = await notify(bot, f"🟠 <b>{host}: WARP упал</b> — клиенты WARP ждут его без интернета "
                                       "(режим «блокировать»), IP сервера не светится.\n"
                                       + ("Health-check вернёт его сам, когда Cloudflare снова ответит." if health
                                          else "Туннели → WARP → ▶️ Включить."),
                                  ui.kb(("▶️ Включить WARP", "warp:up"), ("🪂 Если упал", "tf")))
            elif failed:
                ok = await notify(bot, f"🟠 <b>{host}: WARP упал</b> — клиенты WARP идут напрямую, с IP сервера.\n"
                                       + ("Health-check вернёт его сам, когда Cloudflare снова ответит." if health
                                          else "Туннели → WARP → ▶️ Включить."), ui.kb(("▶️ Включить WARP", "warp:up")))
            else:
                ok = await notify(bot, f"🟠 <b>{host}: WARP не отвечает</b> — клиенты WARP без интернета.\n"
                                       "Перезапусти WARP или включи health-check: он уведёт клиентов напрямую "
                                       "и сам вернёт WARP, когда Cloudflare ответит.",
                                  ui.kb(("🔄 Перезапустить", "warp:restart"),
                                        ("🩺 Health-check", "warp:health:on")))
            _reported(st, "warp", ok)
    elif _open(st, "warp") and t.get("warp") == "up" and enabled("warp"):
        st.pop("warp_down", None)
        await _recovered(bot, st, "warp", f"{host}: WARP", now)
    else:                                           # сбоя не было, WARP выключили руками или выключено уведомление
        _forget(st, "warp")

    # Xray: включён, а не работает — выход (ссылка) больше не пускает или Xray не запущен.
    # notraffic — служба маршрутов не дождалась трафика через выход: клиенты Xray не в
    # туннеле (напрямую или ждут — «блокировать»); down — Xray не запущен. Работает, но
    # выход отвалился на ходу — проверяет бот сам (через SOCKS Xray): клиенты Xray без
    # интернета. Несколько проверок подряд — перезапуск из меню или бота не тревога.
    xfail, xdead, xunsure = str(t.get("xray_fail") or ""), False, False
    if not xfail and t.get("xray") == "up" and enabled("xray"):
        p = await api.data("xray", "probe", timeout=40)
        xdead = isinstance(p, dict) and p.get("up") is True and p.get("ok") is False
        # Проба не ответила или маршруты ещё не готовы (up=false) — неизвестно
        xunsure = not xdead and not (isinstance(p, dict) and p.get("ok") is True)
    if xunsure:
        pass                                        # состояние прежнее — до следующей проверки
    elif xfail or xdead:
        st.pop("xray_back", None)
        st.pop("xray_ok", None)
        st["xray_down"] = _as_int(st.get("xray_down")) + 1
        if st["xray_down"] == 1:
            st["xray_since"] = now
        need = IFACE_STRIKES             # служба сама сказала: не запущен или трафик не пошёл
        if not xfail:
            need = XRAY_AGAIN if now - _as_int(st.get("xray_last")) < XRAY_CALM else XRAY_STRIKES
        if st["xray_down"] >= need and not st.get("xray_sent") and enabled("xray"):
            who = ("клиенты Xray ждут его без интернета (режим «блокировать»)" if t.get("xray_block")
                   else "клиенты Xray идут напрямую, с IP сервера")
            check = ("Проверь ссылку выхода: она могла устареть или сервер выхода недоступен — "
                     "«Диагностика» покажет, какой выход не отвечает. Новая ссылка — Туннели → Xray → ➕ Добавить выход.")
            if xfail == "down":
                text = f"🟠 <b>{host}: Xray не запущен</b> — {who}.\nПерезапусти Xray; не поднимется — «Диагностика»."
            elif xfail:
                text = f"🟠 <b>{host}: Xray — через выход трафик не идёт</b>, {who}.\n{check}"
            else:
                text = f"🟠 <b>{host}: Xray не отвечает</b> — через выход трафик не идёт, клиенты Xray без интернета.\n{check}"
            why = str(t.get("xray_why") or "")     # новый awg2: причина, и он сам пробует вернуть
            if why:
                text += f"\nПричина: {ui.esc(why)}.\nТулза сама пробует вернуть его раз в 5 минут."
                if t.get("xray_block"):
                    text += " Не нужен — Туннели → Xray → ⏹ Выключить."
            _reported(st, "xray", await notify(bot, text, ui.kb(("🩺 Диагностика", "xr:diag"),
                                                                ("🔄 Перезапустить", "xr:restart"))))
    elif _open(st, "xray") and t.get("xray") == "up" and enabled("xray"):
        # «Снова работает» — только если Xray и правда работает: выключили руками — молча
        st.pop("xray_down", None)
        st["xray_ok"] = _as_int(st.get("xray_ok")) + 1
        if st["xray_ok"] >= XRAY_OK:
            await _recovered(bot, st, "xray", f"{host}: Xray", now)
            if not _open(st, "xray"):
                st.pop("xray_ok", None)
                st["xray_last"] = now
    else:
        st.pop("xray_ok", None)
        _forget(st, "xray")

    # Новая версия: один раз на версию
    upd = d.get("update") or ""
    if upd and upd != st.get("update"):
        if not enabled("update") or await notify(
                bot, update_text(d, upd), ui.kb(ui.Row(("⬆️ Обновить", "upd:go"), ("📋 Что нового", "upd:notes")))):
            st["update"] = upd

    # Exit-ноды: сторож awg2 признал ноду упавшей или вернувшейся — общий выход
    # он уже переключил, здесь только сообщаем. Строка «нода:причина,…»
    if t.get("exits") == "up":
        dead = exits_dead(t.get("exits_dead"))
        prev = st.get("exits_dead") if isinstance(st.get("exits_dead"), dict) else {}
        known = dict(dead)                          # что сообщено: не дошедшее повторится
        active = str(t.get("exits_active") or "").replace("+", " + ")
        if enabled("exits"):
            for n, why in dead.items():
                if n in prev:
                    continue
                tail = (f"Общий выход теперь: <b>{esc(active)}</b>." if active else
                        "Живых нод не осталось — клиенты exit-нод " + ("ждут их без интернета (режим «блокировать»)."
                                                                       if t.get("exits_block")
                                                                       else "идут напрямую, с адреса сервера."))
                if not await notify(bot, f"🔴 <b>{host}: exit-нода {esc(n)} "
                                         f"{EXIT_WHY.get(why, EXIT_WHY['silent'])}</b>\n{tail}",
                                    ui.kb(("🚪 Exit-ноды", "ex"))):
                    known.pop(n)
            for n in prev:
                if n not in dead and not await notify(
                        bot, f"🟢 <b>{host}: exit-нода {esc(n)} снова работает</b>"
                             + (f"\nОбщий выход: <b>{esc(active)}</b>." if active else "")):
                    known[n] = prev[n]
        st["exits_dead"] = known
    else:
        st.pop("exits_dead", None)

    # Ядро без модуля: один раз на набор ядер. С автосборкой awg2 (таймер
    # собирает модуль под новые ядра сам) — только если она не справилась или
    # молчит дольше KERNEL_FIX_WAIT; без неё (старый awg2) — сразу, как раньше
    comp = d.get("components") or {}
    gap = comp.get("kernel_gap") or ""
    if gap:
        seen = st.get("kernel_seen") if isinstance(st.get("kernel_seen"), dict) else {}
        if seen.get("gap") != gap:
            seen = {"gap": gap, "at": now}
        st["kernel_seen"] = seen
        due = (not comp.get("kernel_auto") or comp.get("kernel_fix") == "fail"
               or now - _as_int(seen.get("at")) >= KERNEL_FIX_WAIT)
        if due and gap != st.get("kernel"):
            why = str(comp.get("kernel_fix_why") or "")
            if not enabled("kernel") or await notify(
                    bot, f"⚠️ <b>{host}: ядро {esc(gap)} без модуля AWG</b>\n"
                         + (f"Автосборка не справилась: {esc(why)}\n" if why else "")
                         + "Сервер загрузится в него после перезагрузки — и VPN не поднимется. "
                         + ("Пересобери модуль или обнови его." if why else "Пересобери модуль заранее."),
                    ui.kb(("🧱 Пересобрать", "mod:rebuild"), ("🧩 Модуль ядра", "mod"))):
                st["kernel"] = gap
    else:
        st["kernel"] = ""
        st.pop("kernel_seen", None)
    # Модуль под новое ядро готов — одно напоминание перезагрузиться, на каждое ядро
    new = str(comp.get("kernel_new") or "")
    if not new or new == st.get("kernel_new") or not enabled("kernel") or await notify(
            bot, f"🔄 <b>{host}: новое ядро {esc(new)} — модуль AWG к нему готов</b>\n"
                 "Перезагрузи сервер, когда удобно: VPN поднимется уже на новом ядре.",
            ui.kb(("♻️ Перезагрузить", "srv:reboot"))):
        st["kernel_new"] = new

    # Диск
    pct = disk_pct()
    if pct >= DISK_WARN and not st.get("disk"):
        if not enabled("disk") or await notify(
                bot, f"💽 <b>{host}: диск заполнен на {pct}%</b>\n"
                     "Когда место кончится, перестанут писаться конфиги, журналы и бэкапы."):
            st["disk"] = True
    elif pct and pct < DISK_OK:
        st.pop("disk", None)

    # Сертификат Mini App: на IP живёт ~6 дней (тревога за 2 дня), на домен — 90 (за 10)
    dates = cert_dates()
    if dates:
        issued, expires = dates
        threshold = 2 * 86400 if expires - issued < 10 * 86400 else 10 * 86400
        if expires - now < threshold and st.get("cert") != expires:
            told = True
            if enabled("cert"):
                left = "истёк" if expires <= now else f"истекает через {ui.fmt_dur(expires - now)}"
                told = await notify(bot, f"🔐 <b>Сертификат Mini App {left}</b>\n"
                                         "Автопродление не сработало: Telegram-бот → 📱 Mini App → "
                                         "🔐 На IP или 🌍 На домен…",
                                    ui.kb(("📱 Mini App", "app")), owner_markup=True)
            if told:
                st["cert"] = expires

    await support_tick(bot, st, now)
    return True


# ── Автобэкап ─────────────────────────────────────────────
BACKUP_RETRY = 3600
BACKUP_UPLOAD_TIMEOUT = 300         # файл до 50 МБ: стандартных 60 с на медленном канале мало


async def _backup_failed(bot: Bot, st: dict[str, Any], now: int, error: str,
                         made: dict[str, Any] | None = None) -> str:
    """Неудача: время последнего удачного бэкапа остаётся, повтор — через час.
    made — архив уже на сервере, не дошла отправка: повторим с ним же."""
    st = {k: v for k, v in st.items() if k != "made"}
    store.save(BACKUP_STATE, {**st, "ok": False, "error": error, "retry_at": now + BACKUP_RETRY,
                              **({"made": made} if made else {})})
    log.warning("Автобэкап не удался: %s", error)
    await notify(bot, f"⚠️ <b>Автобэкап не удался</b>\n{esc(error)}\nПовторю через час.")
    return "fail"


def _backup_lock():
    """Неблокирующий общий замок бота и веб-панели на весь бэкап и отправку."""
    path = Path(str(BACKUP_STATE) + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise
    return f


async def backup_due(bot: Bot, force: bool = False) -> str:
    """Не даёт ручному и фоновому запуску создать и отправить дубли."""
    try:
        lock = _backup_lock()
    except BlockingIOError:
        return "busy"
    except OSError as e:
        log.warning("Автобэкап не запущен: блокировка %s: %s", BACKUP_STATE, e)
        return "busy"
    try:
        return await _backup_due_locked(bot, force)
    finally:
        lock.close()


async def _backup_due_locked(bot: Bot, force: bool = False) -> str:
    """Бэкап, если подошёл срок. "done" — сделан и дошёл до владельцев,
    "busy" — идёт другая операция (попробую на следующей проверке),
    "fail" — не удался (повтор через час), "" — срок не подошёл."""
    bk = config()["backup"]
    if bk["mode"] not in BACKUP_PERIOD and not force:
        return ""
    period = BACKUP_PERIOD.get(bk["mode"], 86400)
    st = store.load(BACKUP_STATE)
    now = int(time.time())
    slot = _as_int(st.get("slot") or st.get("last"))
    # Часы уходили вперёд: «будущий» слот не ждём. До 300 с вперёд — законно:
    # бэкап делается на 300 с раньше слота, и следующий слот ложится чуть впереди
    if slot > now + 300:
        slot = 0
    if not force:
        retry = _as_int(st.get("retry_at"))
        if retry > now + BACKUP_RETRY:      # то же для повтора
            retry = 0
        if (retry and now < retry) or (not retry and now - slot < period - 300):
            return ""
    # Архив прошлой попытки не дошёл — отправить его же (новый вытеснил бы ротацией
    # прежние копии). Старше срока — уже не свежий: делаем новый
    old = st.get("made") if isinstance(st.get("made"), dict) else {}
    path, at = str(old.get("path") or ""), _as_int(old.get("at"))
    if force or not path or not os.path.isfile(path) or not 0 <= now - at < period:
        r = await api.call("backup", "create", "auto", bk["keep"], timeout=900)
        if not r.ok and r.rc == 75:
            return "busy"
        path, at = (r.data or {}).get("path") if r.ok and isinstance(r.data, dict) else None, now
        if not path or not os.path.isfile(path):
            return await _backup_failed(bot, st, now, r.message if not r.ok else "нет файла")
    made = {"path": path, "at": at}
    size = os.path.getsize(path)
    when = time.strftime("%d.%m.%Y %H:%M", time.localtime(at))
    packed: api.Packed | None = None
    if size <= SEND_MAX:
        # В чат — файл на выдачу: с паролем бэкапов awg2 его шифрует
        p = await api.pack_backup(path)
        if not isinstance(p, api.Packed):
            return await _backup_failed(bot, st, now, p.message, made)
        packed, size = p, len(p.data)
    caption = (f"💾 <b>Автобэкап</b> · {when} · {ui.fmt_bytes(size)}\n"
               + ("🔐 Зашифрован паролем бэкапов. " if packed and packed.encrypted
                  else "В нём приватные ключи — храни как пароль. ")
               + "Восстановление: Бэкапы → Из файла.")
    sent = 0
    for uid in sorted(access.owners()):
        if packed is not None and size <= SEND_MAX:
            body, name = packed.data, packed.name
            sent += await _deliver(lambda u: bot.send_document(u, BufferedInputFile(body, filename=name),
                                                               caption=caption,
                                                               request_timeout=BACKUP_UPLOAD_TIMEOUT), uid)
        else:
            sent += await _deliver(lambda u: bot.send_message(
                u, f"💾 Автобэкап {when}: {ui.fmt_bytes(size)} — больше 50 МБ, в чат не влезает.\n"
                   f"На сервере: <code>{esc(path)}</code>"), uid)
    if not sent:
        return await _backup_failed(bot, st, now, "файл не дошёл ни до одного владельца", made)
    # Расписание держится за слот, а не за момент проверки: иначе бэкап
    # каждый раз сдвигался на время до ближайшей проверки
    slot = slot + period if slot and not force and -300 <= now - slot - period < period else now
    store.save(BACKUP_STATE, {"last": now, "slot": slot, "ok": True, "error": "", "path": path})
    log.info("Автобэкап: %s (%s)", path, ui.fmt_bytes(size))
    return "done"


async def loop(bot: Bot) -> None:
    log.info("Уведомления о сервере: проверка раз в %d с", CHECK_INTERVAL)
    st = store.load(STATE)
    await asyncio.sleep(min(30, CHECK_INTERVAL))
    while True:
        try:
            if await tick(bot, st):
                store.save(STATE, st)
            await backup_due(bot)
        except asyncio.CancelledError:
            raise
        except Exception:                                   # noqa: BLE001
            log.exception("Ошибка в цикле уведомлений")
        await asyncio.sleep(CHECK_INTERVAL)
