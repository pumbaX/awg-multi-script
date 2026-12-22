"""panel.py — JSON API полной панели Mini App.

Все запросы — POST с JSON (архив бэкапа — телом запроса); подпись Telegram
и доступ проверяет webapp (user_of). Панель делает то же, что бот, и тем же
путём — через awg2 api; сверх него здесь то, что ведёт сам бот: заметки и
мониторинг клиентов, QR, файлы в чат, приём архива бэкапа с телефона. Права —
как в боте: владельческое (удаление всего, удаление бота, сертификат и порт
Mini App) — только владельцам.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import time
from typing import Any, Callable

from aiogram.types import BufferedInputFile
from aiohttp import web

from . import __version__, access, admins, alerts, api, config, icons, instlink, media, sentlog, share, store
from .sections import backup as bk
from .sections import botself
from .sections import clients as cls
from .sections import main as main_menu
from .sections import wgobf

# Команды awg2 api, открытые панели; первое слово — раздел
ALLOWED = {"status", "version", "server", "module", "clients", "client", "mimicry", "diag", "backup",
           "tunnels", "warp", "xray", "t2s", "exits", "cascade", "dns", "wgobf", "update", "log", "bot",
           "cert", "uninstall", "traffic", "antiscan", "vkblock", "rublock", "smtpblock",
           "amnezia", "country", "entry", "rudirect"}
# backup create auto — ротация автобэкапов: «auto 1» стёр бы все, кроме одного;
# log web — журнал входов веб-панели (адреса, введённые логины), как раздел «Веб-панель» в боте
OWNER_ONLY = (("uninstall",), ("bot", "uninstall"), ("bot", "webapp", "port"), ("cert", "issue"),
              ("cert", "use"), ("cert", "remove"), ("backup", "create", "auto"), ("log", "web"),
              # Пароль бэкапов — как и автобэкап, у владельца; выдача файла — только через /api/send и /api/download
              ("backup", "key", "set"), ("backup", "key", "clear"), ("backup", "pack"),
              # Перенос из Amnezia подменяет сервер целиком — как и удаление Тулзы, только владельцу
              ("amnezia", "migrate"), ("amnezia", "revert"), ("amnezia", "remove"))
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
MAX_ARGS, MAX_ARG = 32, 4000       # правка всех параметров 3.1 — 23 аргумента
TIMEOUT_MAX = 900
UPLOAD_MAX = 20 * 1024 * 1024       # как у файлов, присланных боту
# Тело JSON-запроса: конфиг и профиль — до 64 КБ, но кавычки, переводы строк и
# кириллица в JSON занимают больше — с запасом
BODY_MAX = 256 * 1024
UPLOAD_SWEEP = 3600                 # раз в час — чистка загруженных бэкапов старше суток

UserOf = Callable[[web.Request], dict]


def _bad(text: str) -> web.HTTPBadRequest:
    return web.HTTPBadRequest(text=json.dumps({"error": text}, ensure_ascii=False), content_type="application/json")


def _is_owner(user: dict) -> bool:
    """Владелец бота — или вошедший в веб-панель (там один пользователь, root сервера)."""
    return bool(user.get("owner")) or access.is_owner(int(user["id"]))


def _owner(user: dict) -> None:
    if not _is_owner(user):
        raise web.HTTPForbidden(text='{"error": "только владелец"}', content_type="application/json")


def _bot(request: web.Request):  # type: ignore[no-untyped-def]
    """Бот для отправки в Telegram; в веб-панели его нет — там файлы скачиваются."""
    bot = request.app.get("bot")
    if bot is None:
        raise web.HTTPConflict(text='{"error": "это делает Telegram-бот — в веб-панели недоступно"}',
                               content_type="application/json")
    return bot


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _conf_zip(data: dict, client: str) -> tuple[bytes, str]:
    """Конфиг клиента в ZIP для веб-панели: внутри «имя.conf» — так его берёт AmneziaWG на телефоне."""
    conf = os.path.basename(data.get("file") or f"{client}.conf")
    if not conf.endswith(".conf"):
        conf = f"{client}.conf"
    return media.zip_data({conf: ((data.get("text") or "") + "\n").encode()}), conf[:-5] + ".zip"


_tasks: set[asyncio.Task] = set()       # отложенный перезапуск сервера панели


def _clean(v: Any) -> bool:
    """В строках запроса нет \\0 и половин суррогатных пар: их нельзя ни передать
    awg2, ни записать в файл, а в общем пакете они сорвали бы и чужие вызовы."""
    if isinstance(v, str):
        return "\0" not in v and not any("\ud800" <= ch <= "\udfff" for ch in v)
    if isinstance(v, dict):
        return all(_clean(k) and _clean(x) for k, x in v.items())
    return all(map(_clean, v)) if isinstance(v, list) else True


async def _body(request: web.Request) -> dict:
    try:
        body = await request.json()
        ok = _clean(body)
    except (ValueError, RecursionError):
        raise _bad("нужен JSON") from None
    except web.HTTPRequestEntityTooLarge:
        raise web.HTTPRequestEntityTooLarge(
            BODY_MAX, request.content_length or 0, content_type="application/json",
            text=json.dumps({"error": f"Слишком большой запрос — не больше {BODY_MAX // 1024} КБ"},
                            ensure_ascii=False)) from None
    if not isinstance(body, dict):
        raise _bad("нужен JSON-объект")
    if not ok:
        raise _bad("В тексте недопустимые символы (файл не текстовый или повреждён)")
    return body


def _not_saved() -> web.Response:
    return web.json_response({"error": "Не записалось на диск сервера — проверь свободное место"}, status=503)


def _read_export(path: str) -> bytes:
    """Архив всех конфигов — прочитать и убрать: в нём приватные ключи, на сервере не копим."""
    try:
        with open(path, "rb") as f:
            return f.read()
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)


def _renamed(r: api.Result, saved: bool) -> web.Response:
    """Ответ на переименование; не переехала заметка — клиент всё равно уже под новым именем."""
    if not r.ok or saved:
        return _result(r)
    return web.json_response({"ok": True, "rc": r.rc, "data": r.data, "log": (r.log or "")[-8000:], "error": "",
                              "warn": "Имя сменено, но заметка и мониторинг остались под прежним: "
                                      "не записалось на диск сервера"})


async def remember_tz(request: web.Request, uid: int) -> None:
    """/api/me несёт часовой пояс браузера ({"tz": "Europe/Moscow"}) — для
    поздравления с Новым годом в 00:01 по времени человека. Тело не обязательно."""
    try:
        body = await request.json()
    except ValueError:
        return
    if isinstance(body, dict):
        alerts.remember_tz(uid, body.get("tz"))


def _name(body: dict, key: str = "name") -> str:
    name = str(body.get(key) or "")
    if not NAME_RE.fullmatch(name):
        raise _bad("имя клиента: латиница, цифры, _ и -, до 32")
    return name


def _args(body: dict) -> list[str]:
    args = body.get("args")
    if (not isinstance(args, list) or not args or len(args) > MAX_ARGS
            or not all(isinstance(a, (str, int)) and len(str(a)) <= MAX_ARG for a in args)):
        raise _bad("args — список строк")
    return [str(a) for a in args]


def _check(user: dict, args: list[str]) -> None:
    if args[0] not in ALLOWED:
        raise web.HTTPForbidden(text='{"error": "команда недоступна панели"}', content_type="application/json")
    if any(tuple(args[:len(p)]) == p for p in OWNER_ONLY) and not _is_owner(user):
        raise web.HTTPForbidden(text='{"error": "только владелец"}', content_type="application/json")


def _result(r: api.Result) -> web.Response:
    # rc — для ответов с особым смыслом (4 у бэкапа — нужен пароль)
    return web.json_response({"ok": r.ok, "rc": r.rc, "data": r.data, "log": (r.log or "")[-8000:],
                              "error": "" if r.ok else r.message})


# ── Замер скорости ────────────────────────────────────────
# Набор вызовов, как при открытии обзора: «всё вместе» — сколько ждёт человек
PERF_SET = (("status",), ("clients", "list"), ("server", "info"), ("tunnels", "status"), ("log", "expire", "80"),
            ("traffic", "daily", "all", "14"), ("wgobf", "clients"), ("traffic", "now"))
_perf_lock = asyncio.Lock()


def _sysinfo() -> dict:
    """Ядра, нагрузка и память сервера — от них зависит, как быстро awg2 отвечает."""
    try:
        load = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        load = []
    mem: dict[str, int] = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                k, _, v = line.partition(":")
                if k in ("MemTotal", "MemAvailable"):
                    mem[k] = int(v.split()[0]) // 1024
    except (OSError, ValueError):
        pass
    return {"cpus": os.cpu_count() or 0, "load": load, "mem_total": mem.get("MemTotal", 0),
            "mem_free": mem.get("MemAvailable", 0), "up": int(time.time() - api.STARTED)}


@web.middleware
async def _timing_mw(request: web.Request, handler: Any) -> web.StreamResponse:
    """Server-Timing у ответов API: сколько думал каждый вызов awg2 этого
    запроса (и был ли он из кэша) и весь ответ бота. Панель показывает это в
    «Скорости панели» — видно, где ждёт человек: в awg2, в боте или в сети."""
    if "/api/" not in request.path:
        return await handler(request)
    took: list = []
    token = api.REQ_TIMINGS.set(took)
    t0 = time.monotonic()
    try:
        resp = await handler(request)
    finally:
        api.REQ_TIMINGS.reset(token)
    if isinstance(resp, web.Response) and not resp.prepared:
        # Второе слово команды приходит от панели как есть: в заголовок — только безопасные символы
        parts = [f'a{i};dur={ms:.0f};desc="{re.sub(r"[^A-Za-z0-9 _.-]", "", key)[:40]}{" " + how if how else ""}"'
                 for i, (key, ms, how) in enumerate(took[:12])]
        parts.append(f"bot;dur={(time.monotonic() - t0) * 1000:.0f}")
        resp.headers["Server-Timing"] = ", ".join(parts)
    return resp


def setup(app: web.Application, user_of: UserOf) -> None:
    """Маршруты панели. user_of(request) — пользователь или 401/403."""
    app.middlewares.append(_timing_mw)

    async def sweeper(app_: web.Application):  # type: ignore[no-untyped-def]
        async def loop() -> None:
            while True:
                await asyncio.to_thread(bk.sweep_uploads)
                await asyncio.sleep(UPLOAD_SWEEP)
        task = asyncio.create_task(loop(), name="uploads-sweep")
        yield
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    app.cleanup_ctx.append(sweeper)

    def route(path: str):  # type: ignore[no-untyped-def]
        def deco(fn: Callable[[web.Request, dict, dict], Any]):  # type: ignore[no-untyped-def]
            async def handler(request: web.Request) -> web.StreamResponse:
                user = user_of(request)
                try:
                    return await fn(request, user, await _body(request))
                except share.PersistenceError as e:
                    return web.json_response({"error": str(e)}, status=503)
            app.router.add_post(path, handler)
            return fn
        return deco

    # ── Общий вызов awg2 api и задачи ──
    @route("/api/call")
    async def _call(request: web.Request, user: dict, body: dict) -> web.Response:
        args = _args(body)
        _check(user, args)
        try:
            timeout = float(body.get("timeout") or 120)
        except (TypeError, ValueError):
            timeout = 120.0
        # Отрицательное или NaN сработало бы сразу — и api.call убил бы awg2
        # посреди изменения конфига.
        if not timeout >= 1:
            timeout = 120.0
        timeout = min(timeout, TIMEOUT_MAX)
        stdin = body.get("stdin")
        # Адрес того, кто включает антисканер: если он внутри списков, awg2
        # сохранит его в исключения. Только адрес соединения — заголовок
        # X-Forwarded-For подделает кто угодно. Только включение и обновление
        # списков: при «allow del» свой адрес иначе тут же вернулся бы обратно.
        env = ({"AWG_CLIENT_IP": request.remote}
               if tuple(args[:2]) in (("antiscan", "on"), ("antiscan", "update"), ("antiscan", "lists")) and request.remote
               else None)
        return _result(await api.call(*args, stdin=stdin if isinstance(stdin, str) else None, timeout=timeout, env=env))

    @route("/api/perf")
    async def _perf(request: web.Request, user: dict, body: dict) -> web.Response:
        return web.json_response({"ok": True, "sys": _sysinfo(), "stats": api.perf_stats(), "recent": api.perf_recent()})

    @route("/api/perf/run")
    async def _perf_run(request: web.Request, user: dict, body: dict) -> web.Response:
        """Замер: один вызов awg2 (version) — во что обходится сам запуск, потом
        набор обзора разом и мимо кэша — сколько ждёт человек при открытии."""
        if _perf_lock.locked():
            return web.json_response({"error": "Замер уже идёт"}, status=409)
        if body.get("mode") == "each":
            # По одному: каждая команда — своим запуском, мимо пакета и кэша, —
            # сколько стоит сама; самая долгая — под трассировкой: где в ней время
            async with _perf_lock:
                rows = []
                for args in PERF_SET:
                    s = time.monotonic()
                    r = await api.direct(*args)
                    rows.append({"cmd": api.perf_key(args), "ms": round((time.monotonic() - s) * 1000), "ok": r.ok, "args": args})
                slow = max(rows, key=lambda x: x["ms"])
                p = await api.direct("profile", *slow["args"], timeout=120)
            for x in rows:
                x.pop("args")
            prof = dict(p.data, cmd=slow["cmd"]) if p.ok and isinstance(p.data, dict) else None
            return web.json_response({"ok": True, "mode": "each", "rows": sorted(rows, key=lambda x: -x["ms"]),
                                      "sum": sum(x["ms"] for x in rows), "prof": prof, "sys": _sysinfo()})
        async with _perf_lock:
            t0 = time.monotonic()
            await api.call("version", fresh=True)
            one = (time.monotonic() - t0) * 1000

            async def timed(args: tuple) -> dict:
                s = time.monotonic()
                r = await api.call(*args, fresh=True)
                return {"cmd": api.perf_key(args), "ms": round((time.monotonic() - s) * 1000), "ok": r.ok}
            t1 = time.monotonic()
            rows = await asyncio.gather(*(timed(a) for a in PERF_SET))
            wall = (time.monotonic() - t1) * 1000
        return web.json_response({"ok": True, "one": round(one), "wall": round(wall), "rows": rows, "sys": _sysinfo()})

    @route("/api/job")
    async def _job(request: web.Request, user: dict, body: dict) -> web.Response:
        args = _args(body)
        _check(user, args)
        stdin = body.get("stdin")
        return _result(await api.job_start(*args, stdin=stdin if isinstance(stdin, str) else None))

    @route("/api/job/stop")
    async def _job_stop(request: web.Request, user: dict, body: dict) -> web.Response:
        job_id = str(body.get("id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", job_id):
            raise _bad("id задачи")
        return _result(await api.job_stop(job_id))

    @route("/api/job/status")
    async def _job_status(request: web.Request, user: dict, body: dict) -> web.Response:
        job_id = str(body.get("id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", job_id):
            raise _bad("id задачи")
        offset = str(body.get("offset") or 0)
        # isdigit() пускает и «²» (int() на нём падает), а digits > 4300 int() не берёт вовсе
        return _result(await api.job_status(job_id, int(offset) if offset.isascii() and offset.isdigit()
                                            and len(offset) < 12 else 0))

    # ── Клиенты: то, что знает только бот ──
    @route("/api/clients")
    async def _clients(request: web.Request, user: dict, body: dict) -> web.Response:
        # Три вызова awg2 — одновременно, а не по очереди
        r, route_, info = await asyncio.gather(api.call("clients", "list"), cls.active_route(),
                                               api.data("server", "info", default={}))
        if not r.ok:
            return _result(r)
        rows = r.data if isinstance(r.data, list) else []
        notes = store.notes()
        for c in rows:
            raw = notes.get(c["name"], "")
            c["note"] = store.strip_tag(raw)
            c["mon"] = store.MONITOR_TAG in raw.lower()
            c["route"] = cls.route_of(c, route_)
            c["exit_choice"] = cls.exit_of(c, route_) if route_.get("kind") == "exits" else None
        info = info or {}
        return web.json_response({"ok": True, "rows": rows, "route": route_, "profile": info.get("profile") or "",
                                  "sort": store.setting("clients_sort", "activity")})

    @route("/api/client/note")
    async def _note(request: web.Request, user: dict, body: dict) -> web.Response:
        name, text = _name(body), store.strip_tag(str(body.get("text") or "").strip())[:store.NOTE_MAX]
        if store.monitored(name):
            text = f"{text[:store.NOTE_MAX - len(store.MONITOR_TAG) - 1]} {store.MONITOR_TAG}".strip()
        return web.json_response({"ok": True}) if store.set_note(name, text) else _not_saved()

    @route("/api/client/mon")
    async def _mon(request: web.Request, user: dict, body: dict) -> web.Response:
        return web.json_response({"ok": True}) if store.set_monitored(_name(body), bool(body.get("on"))) else _not_saved()

    @route("/api/client/qr")
    async def _qr(request: web.Request, user: dict, body: dict) -> web.Response:
        r = await api.call("client", "conf", _name(body))
        if not r.ok or not isinstance(r.data, dict):
            return _result(r)
        text = r.data.get("text") or ""
        png = media.qr_png(text)
        return web.json_response({"ok": True, "text": text, "file": os.path.basename(r.data.get("file") or ""),
                                  "png": base64.b64encode(png).decode() if png else None})

    # Ссылка на конфиг на 5 минут: адрес — тот, по которому админ сам открыл
    # панель (Mini App или веб-панель), без секретного пути
    @route("/api/client/share")
    async def _share(request: web.Request, user: dict, body: dict) -> web.Response:
        name = _name(body)
        r = await api.call("clients", "list")
        rows = r.data if r.ok and isinstance(r.data, list) else []
        row = next((c for c in rows if c.get("name") == name), None)
        pub = row.get("pub") if row else None
        if not pub:
            return web.json_response({"error": f"Клиента {name} нет"}, status=404)
        if row.get("amnezia"):
            return web.json_response({"error": f"Конфиг клиента {name} есть только у него самого: клиент перенесён "
                                               "из Amnezia. Нужен новый — «Перевыпустить конфиг»"}, status=400)
        if not share.host_ok(request.host):
            return web.json_response({"error": "Адрес сервера не распознан"}, status=400)
        by = f"web:{user.get('first_name', '')}" if user.get("web") else f"tg:{user.get('id')}"
        token, rid, exp = share.create(name, pub, by)
        return web.json_response({"ok": True, "url": f"https://{request.host}/s/{token}", "id": rid,
                                  "exp": exp, "ttl": share.TTL})

    @route("/api/client/share/revoke")
    async def _share_revoke(request: web.Request, user: dict, body: dict) -> web.Response:
        return web.json_response({"ok": share.revoke(str(body.get("id") or "")[:16])})

    @route("/api/client/add")
    async def _add(request: web.Request, user: dict, body: dict) -> web.Response:
        name = _name(body)
        args = ["client", "add", name, f"mimicry={body.get('mimicry') or 'server'}"]
        if body.get("expire"):
            args.append(f"expire={body['expire']}")
        r = await api.call(*args)
        if r.ok:
            store.drop_note(name)       # заметка от удалённого тёзки не наследуется
        return _result(r)

    @route("/api/client/rename")
    async def _rename(request: web.Request, user: dict, body: dict) -> web.Response:
        old, new = _name(body, "old"), _name(body, "new")
        r = await api.call("client", "rename", old, new)
        return _renamed(r, not r.ok or store.rename_note(old, new))

    @route("/api/client/del")
    async def _del(request: web.Request, user: dict, body: dict) -> web.Response:
        names = body.get("names")
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and NAME_RE.fullmatch(n) for n in names):
            raise _bad("names — список имён")
        r = await (api.call("client", "del", names[0]) if len(names) == 1
                   else api.call("clients", "del", ",".join(names), timeout=600))
        gone = names if len(names) == 1 and r.ok else (r.data if isinstance(r.data, list) else [])
        for n in gone:
            store.drop_note(n)
        return _result(r)

    @route("/api/settings")
    async def _settings(request: web.Request, user: dict, body: dict) -> web.Response:
        if isinstance(body.get("sort"), str) and body["sort"] in cls.SORTS:
            store.set_setting("clients_sort", body["sort"])
        return web.json_response({"ok": True})

    # ── Уведомления о сервере и автобэкап ──
    @route("/api/alerts")
    async def _alerts(request: web.Request, user: dict, body: dict) -> web.Response:
        """Без полей — прочитать; kind+on, clean, backup_mode, backup_keep — изменить
        (только владелец: автобэкап уходит владельцам, уведомления — всем)."""
        if any(k in body for k in ("kind", "clean", "backup_mode", "backup_keep", "backup_now")):
            _owner(user)
            if isinstance(body.get("kind"), str) and body["kind"] in alerts.KIND_IDS:
                alerts.set_enabled(body["kind"], bool(body.get("on")))
            if "clean" in body:
                sentlog.set_enabled(bool(body["clean"]))
            mode, keep = body.get("backup_mode"), body.get("backup_keep")
            if mode is not None and not (isinstance(mode, str) and mode in alerts.BACKUP_MODES):
                raise _bad("backup_mode: off | day | week")
            if keep is not None and keep not in alerts.BACKUP_KEEP:
                raise _bad("backup_keep: 3 | 7 | 14 | 30")
            alerts.set_backup(mode=mode, keep=keep)
            now = await alerts.backup_due(_bot(request), force=True) if body.get("backup_now") else ""
            return web.json_response({"ok": True, "owner": True, "backup_now": now, **alerts.overview()})
        return web.json_response({"ok": True, "owner": _is_owner(user), **alerts.overview()})

    # ── Файлы — в чат с ботом ──
    @route("/api/send")
    async def _send(request: web.Request, user: dict, body: dict) -> web.Response:
        bot, uid, what = _bot(request), int(user["id"]), body.get("what")
        if what == "conf":
            ok = await cls.send_config(bot, uid, _name(body))
            return web.json_response({"ok": ok, "error": "" if ok else "Конфига нет — подробности в чате с ботом"})
        if what == "export":
            r = await api.call("clients", "export")
            if not r.ok or not isinstance(r.data, dict):
                return _result(r)
            path = str(r.data["file"])
            data = await asyncio.to_thread(_read_export, path)
            await bot.send_document(uid, BufferedInputFile(data, filename=os.path.basename(path)),
                                    caption="📦 Все конфиги клиентов")
            return web.json_response({"ok": True})
        if what == "zip":
            names = body.get("names")
            if not isinstance(names, list) or not all(isinstance(n, str) and NAME_RE.fullmatch(n) for n in names):
                raise _bad("names — список имён")
            rows = await cls.clients() or []
            files = [c["file"] for c in rows if c["name"] in set(names) and c.get("file")]
            await bot.send_document(uid, BufferedInputFile(media.zip_files(files), filename="awg_clients.zip"),
                                    caption=f"📦 Конфиги: {len(files)}")
            return web.json_response({"ok": True})
        if what == "backup":
            # Только бэкап из списка на сервере: иначе это чтение любого файла
            path = str(body.get("path") or "")
            rows = await api.data("backup", "list", default=[]) or []
            if not path or path not in {b.get("path") for b in rows}:
                raise _bad("такого бэкапа на сервере нет")
            p = await api.pack_backup(path)
            if not isinstance(p, api.Packed):
                return _result(p)
            await bot.send_document(uid, BufferedInputFile(p.data, filename=p.name), caption=bk.caption(p))
            return web.json_response({"ok": True, "encrypted": p.encrypted})
        if what in ("wgobf", "wgobf_zip"):
            send = wgobf.send_bundle if what == "wgobf" else wgobf.send_archive
            await send(bot, uid, _name(body))
            return web.json_response({"ok": True})
        raise _bad("what: conf | export | zip | backup | wgobf | wgobf_zip")

    # ── Файлы — скачиванием (веб-панель) ──
    def _file(data: bytes, name: str, ctype: str = "application/octet-stream") -> web.Response:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:120] or "file"
        return web.Response(body=data, content_type=ctype,
                            headers={"Content-Disposition": f'attachment; filename="{safe}"'})

    @route("/api/download")
    async def _download(request: web.Request, user: dict, body: dict) -> web.Response:
        what = body.get("what")
        if what == "conf":
            r = await api.call("client", "conf", _name(body))
            if not r.ok or not isinstance(r.data, dict):
                return _result(r)
            name = os.path.basename(r.data.get("file") or f"{body['name']}.conf")
            # Не text/plain: браузер телефона сохранил бы «имя.conf.txt», а AmneziaWG такой не берёт
            return _file(((r.data.get("text") or "") + "\n").encode(), name)
        if what == "conf_zip":
            r = await api.call("client", "conf", _name(body))
            if not r.ok or not isinstance(r.data, dict):
                return _result(r)
            return _file(*_conf_zip(r.data, body["name"]), "application/zip")
        if what == "export":
            r = await api.call("clients", "export")
            if not r.ok or not isinstance(r.data, dict):
                return _result(r)
            path = str(r.data["file"])
            return _file(await asyncio.to_thread(_read_export, path), os.path.basename(path),
                         "application/zip" if path.endswith(".zip") else "application/gzip")
        if what == "zip":
            names = body.get("names")
            if not isinstance(names, list) or not all(isinstance(n, str) and NAME_RE.fullmatch(n) for n in names):
                raise _bad("names — список имён")
            rows = await cls.clients() or []
            files = [c["file"] for c in rows if c["name"] in set(names) and c.get("file")]
            return _file(media.zip_files(files), "awg_clients.zip", "application/zip")
        if what == "backup":
            path = str(body.get("path") or "")
            rows = await api.data("backup", "list", default=[]) or []
            if not path or path not in {b.get("path") for b in rows}:
                raise _bad("такого бэкапа на сервере нет")
            p = await api.pack_backup(path)
            if not isinstance(p, api.Packed):
                return _result(p)
            return _file(p.data, p.name, "application/octet-stream" if p.encrypted else "application/gzip")
        if what in ("wgobf", "wgobf_zip"):
            r = await api.call("wgobf", "bundle", _name(body))
            if not r.ok or not isinstance(r.data, dict):
                return _result(r)
            files = {f["name"]: f["path"] for f in r.data.get("files") or []}
            if what == "wgobf":
                conf = _read(files.get("phobos.conf", ""))
                if not conf:
                    raise _bad("у клиента нет phobos.conf")
                return _file((conf + "\n").encode(), f"{body['name']}.conf")
            return _file(media.zip_files(list(files.values())), f"wgobf-{body['name']}.zip", "application/zip")
        raise _bad("what: conf | conf_zip | export | zip | backup | wgobf | wgobf_zip")

    # ── WG + обфускатор: комплект клиента на экран ──
    @route("/api/wgobf/bundle")
    async def _wgobf_bundle(request: web.Request, user: dict, body: dict) -> web.Response:
        r = await api.call("wgobf", "bundle", _name(body))
        if not r.ok or not isinstance(r.data, dict):
            return _result(r)
        files = {f["name"]: f["path"] for f in r.data.get("files") or []}
        direct = _read(files.get("wg-direct.conf", ""))
        png = media.qr_png(direct) if direct else None
        return web.json_response({"ok": True, "link": (r.data.get("phobos") or "").strip(),
                                  "conf": _read(files.get("phobos.conf", "")), "direct": direct,
                                  "png": base64.b64encode(png).decode() if png else None,
                                  "mon": store.monitored(store.WGOBF + body["name"])})

    @route("/api/wgobf/rename")
    async def _wgobf_rename(request: web.Request, user: dict, body: dict) -> web.Response:
        old, new = _name(body, "old"), _name(body, "new")
        r = await api.call("wgobf", "rename", old, new)
        return _renamed(r, not r.ok or store.rename_note(store.WGOBF + old, store.WGOBF + new))

    @route("/api/wgobf/mon")
    async def _wgobf_mon(request: web.Request, user: dict, body: dict) -> web.Response:
        ok = store.set_monitored(store.WGOBF + _name(body), bool(body.get("on")))
        return web.json_response({"ok": True}) if ok else _not_saved()

    # Одноразовая ссылка установки для AWG Manager (Keenetic): адрес — тот, по
    # которому открыта панель
    @route("/api/wgobf/install-link")
    async def _wgobf_install_link(request: web.Request, user: dict, body: dict) -> web.Response:
        name = _name(body)
        rows = await api.data("wgobf", "clients", default=[]) or []
        row = next((c for c in rows if isinstance(c, dict) and c.get("name") == name), None)
        if not row or not row.get("pub"):
            return web.json_response({"error": f"Клиента {name} нет"}, status=404)
        if not share.host_ok(request.host):
            return web.json_response({"error": "Адрес сервера не распознан"}, status=400)
        by = f"web:{user.get('first_name', '')}" if user.get("web") else f"tg:{user.get('id')}"
        token, rid, exp = instlink.create(name, row["pub"], by)
        return web.json_response({"ok": True, "url": f"https://{request.host}{instlink.PATH}{token}", "id": rid,
                                  "exp": exp, "ttl": instlink.TTL})

    @route("/api/wgobf/install-link/revoke")
    async def _wgobf_install_revoke(request: web.Request, user: dict, body: dict) -> web.Response:
        # Уже сработала или истекла — не ошибка: отзывать нечего
        return web.json_response({"ok": True, "revoked": instlink.revoke(str(body.get("id") or "")[:16])})

    # ── Бот: админы, оформление, сервер панели ──
    @route("/api/bot/info")
    async def _bot_info(request: web.Request, user: dict, body: dict) -> web.Response:
        from . import webapp                                # webapp сам подключает панель
        owner = _is_owner(user)
        st = await api.data("bot", "status", default={}) or {}
        srv = webapp.SERVER
        # Веб-панель — отдельный процесс: владельцев бота она знает только из его конфига
        owners = access.owners() if request.app.get("bot") is not None else config.admin_ids()
        port = webapp.configured_port()
        if request.app.get("bot") is None:
            # Веб-панель: Mini App живёт в процессе бота — состояние по сертификату и службе
            cert = await api.data("cert", "status", default={}) or {}
            host = cert.get("name") or ""
            run = bool(st.get("active")) and bool(host) and port is not None
            wa = {"running": run, "url": (f"https://{host}" + ("" if port == 443 else f":{port}") + "/") if run else "",
                  "error": "" if run else ("выключена" if port is None else "нет сертификата" if not host
                                           else "бот не запущен"), "port": port}
        else:
            wa = {"running": srv.running, "url": srv.url, "error": srv.error, "port": port}
        d: dict[str, Any] = {
            "ok": True, "version": __version__, "owner": owner, "proxy": st.get("proxy") or "",
            "active": st.get("active", True), "owners": len(owners), "invited": len(admins.invited_ids()),
            "icons": {"active": icons.active(), "pack": icons.pack(), "count": len(icons.mapping()),
                      "total": len(icons.TEMPLATE), "default": icons.DEFAULT_PACK},
            "webapp": wa,
        }
        if owner:
            d["admins"] = {"owners": sorted(owners), "pending": admins.pending_invites(),
                           "invited": [{"uid": a.uid, "username": a.username, "added_at": a.added_at}
                                       for a in admins.list_invited()]}
        return web.json_response(d)

    @route("/api/bot/invite")
    async def _invite(request: web.Request, user: dict, body: dict) -> web.Response:
        _owner(user)
        # Сначала бот и его имя: в веб-панели бота нет (409), а Telegram может не
        # ответить — приглашение, созданное до этого, осталось бы невидимым
        me = await _bot(request).me()
        token, exp = admins.create_invite(int(user["id"]))
        if token is None:
            raise _bad(str(exp))
        return web.json_response({"ok": True, "expires": exp,
                                  "link": f"https://t.me/{me.username}?start={admins.INVITE_PREFIX}{token}"})

    @route("/api/bot/admin/del")
    async def _admin_del(request: web.Request, user: dict, body: dict) -> web.Response:
        _owner(user)
        uid = str(body.get("uid") or "")
        if not uid.isascii() or not uid.isdigit():
            raise _bad("uid — число")
        ok, msg = admins.remove(int(uid), removed_by=int(user["id"]))
        return web.json_response({"ok": ok, "message": msg, "error": "" if ok else msg})

    @route("/api/bot/invites/revoke")
    async def _revoke(request: web.Request, user: dict, body: dict) -> web.Response:
        _owner(user)
        return web.json_response({"ok": True, "revoked": admins.revoke_invites()})

    @route("/api/bot/icons")
    async def _icons(request: web.Request, user: dict, body: dict) -> web.Response:
        """Иконки custom emoji в боте: включить набор и проверить на деле —
        пробным сообщением в чат (не показал Telegram — middleware выключит)."""
        _owner(user)
        bot, uid, action = _bot(request), int(user["id"]), body.get("action")
        if action == "off":
            icons.disable("выключены владельцем")
            return web.json_response({"ok": True, "active": False})
        if action == "pack":
            m = botself.PACK_RE.search(str(body.get("name") or icons.DEFAULT_PACK).strip())
            if not m:
                raise _bad("нужна ссылка вида t.me/addemoji/ИМЯ")
            name, mapping = await botself.pack_icons(bot, m.group(1))
            if not mapping:
                raise _bad(name)
        elif action == "on":
            name, mapping = icons.pack(), icons.mapping()
            if not mapping:
                raise _bad("набор иконок ещё не выбран")
        else:
            raise _bad("action: pack | on | off")
        icons.save(name, mapping, True)
        sample = [e for e in icons.TEMPLATE if e in mapping][:8]
        await bot.send_message(uid, "🎨 Проверка иконок из панели: " + " ".join(sample))
        have, miss = icons.coverage(mapping)
        return web.json_response({"ok": True, "active": icons.active(), "pack": name, "have": have, "miss": miss})

    @route("/api/bot/menu")
    async def _menu(request: web.Request, user: dict, body: dict) -> web.Response:
        """Главное меню бота новым сообщением в самый низ чата."""
        await main_menu.send_menu(_bot(request), int(user["id"]))
        return web.json_response({"ok": True})

    @route("/api/bot/webapp/restart")
    async def _webapp_restart(request: web.Request, user: dict, body: dict) -> web.Response:
        """Сервер панели — заново (новый сертификат, порт, удаление): ответ
        уходит сейчас, перезапуск — через секунду."""
        _owner(user)
        from . import webapp
        bot = _bot(request)

        async def later() -> None:
            await asyncio.sleep(1)
            await webapp.SERVER.start(bot)
        task = asyncio.get_running_loop().create_task(later())
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return web.json_response({"ok": True})

    # ── Архив бэкапа с телефона: тело запроса — сам файл ──
    async def _upload(request: web.Request) -> web.Response:
        user_of(request)
        if (request.content_length or 0) > UPLOAD_MAX:
            raise _bad("файл больше 20 МБ")
        data = bytearray()
        async for chunk in request.content.iter_chunked(1 << 16):
            data += chunk
            if len(data) > UPLOAD_MAX:
                raise _bad("файл больше 20 МБ")
        if not data:
            raise _bad("пустой файл")
        path = await asyncio.to_thread(bk.save_upload, bytes(data))
        return web.json_response({"ok": True, "path": str(path)})

    app.router.add_post("/api/backup/upload", _upload)
