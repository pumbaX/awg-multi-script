"""api.py — вызовы awg2 api.

Бот ничего не знает о конфигах AWG, туннелях и systemd: всё делает awg2,
а бот зовёт его машинный интерфейс и показывает ответ. Ответ awg2 — одна
строка JSON {"ok", "rc", "data", "log", "error"}; log — тот же текст, что
видит пользователь меню awg2.

Долгие операции (сборка модуля, установка, обновления) идут задачами:
job_start возвращает id, job_status — состояние и новый кусок журнала.
"""

from __future__ import annotations

import asyncio
import collections
import contextvars
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("awgbot.api")

AWG2 = os.environ.get("AWG2_BIN", "/usr/local/bin/awg2")

# Быстрые команды отвечают за секунды; запас — на медленный диск и apt,
# который awg2 может позвать за недостающей утилитой.
DEFAULT_TIMEOUT = 180


@dataclass
class Result:
    ok: bool
    rc: int = 0
    data: Any = None
    log: str = ""
    error: str = ""

    @property
    def message(self) -> str:
        """Причина неудачи для пользователя."""
        return self.error or (self.log.strip().splitlines() or ["без подробностей"])[-1]


# Короткий кэш чтений: экраны бота и панели раз за разом просят одну и ту
# же сводку, а каждый вызов awg2 — это запуск bash и Python. Одинаковые
# одновременные запросы ждут один вызов; любая не-читающая команда (или
# задача) сбрасывает кэш, так что после изменений данные свежие.
CACHE_TTL = float(os.environ.get("AWG_API_CACHE_TTL", 5))
CACHED = {("status",), ("version",), ("server", "info"), ("tunnels", "status"), ("xray", "status"),
          ("exits", "status"), ("warp", "status"), ("warp", "countries"), ("dns", "status"), ("t2s", "status"), ("wgobf", "status"),
          ("clients", "list"), ("bot", "status"), ("cert", "status"), ("update", "status"), ("mimicry",),
          ("traffic", "daily"), ("backup", "list"), ("entry", "list")}
_cache: dict[tuple[str, ...], tuple[float, "Result"]] = {}
_inflight: dict[tuple[str, ...], "asyncio.Task[Result]"] = {}
_gen = 0                            # растёт на каждой записи: чтение, начатое до неё, в кэш не ложится


# Чтения, которые не кэшируются, но и кэш не сбрасывают
READS = {("job", "status"), ("job", "list"), ("log",), ("module", "report"), ("module", "tags"),
         ("module", "check"), ("update", "check"), ("update", "changelog"), ("cert", "find"),
         ("diag", "status"), ("diag", "sniff-list"), ("tunnels", "clients"), ("wgobf", "clients"),
         ("xray", "diag"), ("cascade", "list"), ("module", "backups"), ("backup", "inspect"),
         ("bot", "proxy", "get"), ("bot", "proxy", "candidates"), ("bot", "webapp", "get"), ("server", "params"), ("web", "status"),
         ("traffic", "now"), ("warp", "probe"), ("xray", "probe"), ("antiscan", "status"), ("vkblock", "status"), ("rublock", "status"), ("smtpblock", "status"), ("amnezia", "status"), ("amnezia", "scan"),
         ("rudirect", "status"), ("tunnels", "fail", "list"), ("diag", "route"), ("backup", "pack"),
         ("backup", "key", "status"), ("xray", "sub", "status"),
         ("xray", "observatory", "get")}         # обзор панели спрашивает раз в 3 с — не запись, кэш не сбрасывает


def _cacheable(key: tuple[str, ...]) -> bool:
    return key[:2] in CACHED or key[:1] in CACHED


def _writes(key: tuple[str, ...]) -> bool:
    return not (_cacheable(key) or key[:1] in READS or key[:2] in READS or key[:3] in READS)


def invalidate() -> None:
    global _gen
    _gen += 1
    _cache.clear()
    # Чтения, начатые до записи, дождутся только те, кто их уже ждёт;
    # новые запросы идут заново и видят записанное
    _inflight.clear()


async def _cached_run(key: tuple[str, ...], args: tuple[Any, ...], timeout: float, gen: int) -> "Result":
    r = await _run(*args, timeout=timeout)
    if r.ok and gen == _gen:
        now = asyncio.get_running_loop().time()
        # Ключи с аргументами (traffic daily ИМЯ ДНЕЙ…) копились бы без конца
        for k in [k for k, (t, _) in _cache.items() if now - t >= CACHE_TTL]:
            del _cache[k]
        _cache[key] = (now, r)
    return r


def _inflight_done(key: tuple[str, ...], task: "asyncio.Task[Result]") -> None:
    if _inflight.get(key) is task:
        del _inflight[key]
    if not task.cancelled():
        task.exception()            # прочитано: без «Task exception was never retrieved»


# ── Замер скорости ────────────────────────────────────────
# Сколько думает awg2: по командам (первые два слова — без имён клиентов и
# адресов) с запуска бота, последние вызовы, и для заголовка Server-Timing —
# вызовы текущего запроса панели (REQ_TIMINGS ставит обёртка запроса).
REQ_TIMINGS: contextvars.ContextVar[list | None] = contextvars.ContextVar("awg2_timings", default=None)
_stats: dict[str, list] = {}            # команда → [вызовов, всего мс, максимум мс, последний мс, из кэша]
_recent: collections.deque = collections.deque(maxlen=40)   # (unix-время, команда, мс)
STARTED = time.time()


def perf_key(args: tuple | list) -> str:
    return " ".join(str(a) for a in list(args)[:2])


def _stat(key: str) -> list:
    return _stats.setdefault(key, [0, 0.0, 0.0, 0.0, 0])


def perf_stats() -> list[dict]:
    """Команды awg2 с запуска бота — больше всего времени сверху."""
    rows = [{"cmd": k, "n": n, "avg": round(tot / n) if n else 0, "max": round(mx), "last": round(last), "hits": hits}
            for k, (n, tot, mx, last, hits) in _stats.items()]
    return sorted(rows, key=lambda r: -(r["avg"] * r["n"]))


def perf_recent() -> list[dict]:
    return [{"at": int(t), "cmd": k, "ms": round(ms)} for t, k, ms in reversed(_recent)]


async def call(*args: Any, stdin: str | bytes | None = None, timeout: float = DEFAULT_TIMEOUT,
               env: dict[str, str] | None = None, fresh: bool = False) -> Result:
    """awg2 api АРГУМЕНТЫ... → Result. Не бросает исключений. Чтения из
    CACHED отдаются из кэша CACHE_TTL секунд, записи его сбрасывают.
    env — добавочные переменные окружения awg2 (вызов тогда мимо кэша);
    fresh — мимо кэша (замер скорости)."""
    t0, how = time.monotonic(), []
    r = await _call(args, stdin, timeout, env, fresh, how)
    took = REQ_TIMINGS.get()
    if took is not None:
        took.append((perf_key(args), (time.monotonic() - t0) * 1000, how[0] if how else ""))
    return r


# Секрет в аргументе виден всем в списке процессов, пока awg2 работает: пароль
# прокси, ключ Warp+, ссылка выхода Xray. Вместо него — «-», а сам он первой
# строкой stdin. Ключ — слова команды, секрет — сразу после них.
SECRET_ARGS = (("bot", "proxy", "set"), ("warp", "license"), ("xray", "add"), ("t2s", "up"), ("job", "start", "t2s", "up"))
_secret_stdin = False               # awg2 умеет «-» (поле secret_stdin в version); True — до перезапуска бота


async def _hide_secret(args: tuple) -> tuple[tuple, str | None]:
    """(аргументы, stdin): секрет — в stdin, если установленный awg2 это умеет
    (прежний сохранил бы «-» как значение — ему по-старому, аргументом)."""
    global _secret_stdin
    words = next((w for w in SECRET_ARGS if tuple(str(a) for a in args[:len(w)]) == w), None)
    if words is None or len(args) <= len(words):
        return args, None
    n, value = len(words), str(args[len(words)])
    if value == "-" or not value.strip() or "\n" in value:
        return args, None
    if not _secret_stdin:
        r = await _run("version", batch=False)
        _secret_stdin = r.ok and isinstance(r.data, dict) and r.data.get("secret_stdin") is True
    if not _secret_stdin:
        return args, None
    return (*args[:n], "-", *args[n + 1:]), value + "\n"


async def _call(args: tuple, stdin: str | bytes | None, timeout: float, env: dict[str, str] | None,
                fresh: bool, how: list) -> Result:
    if stdin is None:
        args, stdin = await _hide_secret(args)
    key = tuple(str(a) for a in args)
    if stdin is not None or env or fresh or not _cacheable(key) or CACHE_TTL <= 0:
        if _writes(key):
            invalidate()
        r = await _run(*args, stdin=stdin, timeout=timeout, env=env)
        if _writes(key):
            invalidate()                # и после: пока шла запись, кто-то мог прочитать старое
        return r
    hit = _cache.get(key)
    loop = asyncio.get_running_loop()
    if hit and loop.time() - hit[0] < CACHE_TTL:
        how.append("cache")
        _stat(perf_key(args))[4] += 1
        return hit[1]
    # Общий вызов — отдельная задача: отмена одного из ждущих (закрыли экран,
    # тайм-аут обработчика) не отменяет его остальным — раньше CancelledError
    # доставался всем, вплоть до цикла уведомлений
    task = _inflight.get(key)
    if task is None:
        task = asyncio.ensure_future(_cached_run(key, args, timeout, _gen))
        _inflight[key] = task
        task.add_done_callback(lambda t, k=key: _inflight_done(k, t))
    else:
        how.append("shared")            # тот же вызов уже идёт — ждём его, а не запускаем второй
    return await asyncio.shield(task)


async def direct(*args: Any, timeout: float = DEFAULT_TIMEOUT) -> Result:
    """Один запуск awg2 — мимо кэша и пакета (замер «по одному»)."""
    return await _run(*args, timeout=timeout, batch=False)


async def _run(*args: Any, stdin: str | bytes | None = None,
               timeout: float = DEFAULT_TIMEOUT, env: dict[str, str] | None = None, batch: bool = True) -> Result:
    t0 = time.monotonic()
    try:
        if batch and stdin is None and not env and _batchable(args):
            return await _batched(args, timeout)
        return await _run_proc(args, stdin, timeout, env)
    finally:
        ms, key = (time.monotonic() - t0) * 1000, perf_key(args)
        s = _stat(key)
        s[0] += 1
        s[1] += ms
        s[2] = max(s[2], ms)
        s[3] = ms
        _recent.append((time.time(), key, ms))


# ── Пакет ─────────────────────────────────────────────────
# Читающие вызовы, пришедшие почти разом (обзор шлёт 6–7 запросов, каждый —
# свои сводки), уходят в awg2 одним запуском: awg2 api batch A -- B -- C.
# Запуск awg2 дороже самих сводок: на одном ядре 8 отдельных вызовов ждали
# 4,6 с, из них 3,4 с — запуски. awg2 без batch (старый) — по одному, как раньше.
BATCH_WINDOW = float(os.environ.get("AWG_API_BATCH_MS", 15)) / 1000
BATCH_MAX = 12
# Только то, что и awg2 считает чтением (иначе он откажет пакету — тогда по одному).
# warp status — тоже: ответ Cloudflare он помнит 2 минуты, а экран «Туннели» ждёт
# его вместе с остальными; отдельный запуск awg2 на одном ядре — лишние 0,3 с
BATCHABLE = CACHED | {("log",), ("traffic", "now"), ("wgobf", "clients"), ("diag", "status"), ("tunnels", "clients"),
                      ("amnezia", "status")}
_batch_q: list[tuple[tuple, float, "asyncio.Future[Result]"]] = []
_batch_timer: "asyncio.TimerHandle | None" = None
_batch_on = True                    # awg2 знает batch; ответ «Неизвестная команда» — выключается до перезапуска бота


def _batchable(args: tuple) -> bool:
    key = tuple(str(a) for a in args)
    return (_batch_on and BATCH_WINDOW > 0 and (key[:2] in BATCHABLE or key[:1] in BATCHABLE)
            and "--" not in key)


async def _batched(args: tuple, timeout: float) -> Result:
    global _batch_timer
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[Result] = loop.create_future()
    _batch_q.append((args, timeout, fut))
    if len(_batch_q) >= BATCH_MAX:
        _batch_flush()
    elif _batch_timer is None:
        _batch_timer = loop.call_later(BATCH_WINDOW, _batch_flush)
    return await asyncio.shield(fut)


def _batch_flush() -> None:
    global _batch_timer
    if _batch_timer is not None:
        _batch_timer.cancel()
        _batch_timer = None
    items = _batch_q[:]
    _batch_q.clear()
    if items:
        task = asyncio.ensure_future(_batch_run(items))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)


_tasks: set = set()


async def _batch_run(items: list) -> None:
    try:
        await _batch_run_inner(items)
    except Exception as e:                                     # noqa: BLE001
        log.exception("пакет awg2")
        for _, _, fut in items:     # ждущие не висят: каждому — ошибка
            if not fut.done():
                fut.set_result(Result(False, 1, error=f"сбой пакетного вызова awg2: {e}"))


async def _batch_run_inner(items: list) -> None:
    global _batch_on
    results: list[Result] | None = None
    if len(items) > 1:
        argv: list[str] = []
        for args, _, _ in items:
            argv += [str(a) for a in args] + ["--"]
        r = await _run_proc(("batch", *argv[:-1]), None, max(t for _, t, _ in items), None)
        if r.ok and isinstance(r.data, list) and len(r.data) == len(items) and all(isinstance(x, dict) for x in r.data):
            results = [_result(x, 1) for x in r.data]
        else:
            if "batch" in (r.error or "") or "Неизвестная команда" in (r.error or ""):
                _batch_on = False
                log.info("awg2 не знает пакетный вызов — вызовы по одному")
            else:
                log.warning("пакет awg2 не удался (%s) — вызовы по одному", r.error or r.rc)
    if results is None:
        results = list(await asyncio.gather(*(_run_proc(args, None, t, None) for args, t, _ in items)))
    for (_, _, fut), res in zip(items, results):
        if not fut.done():
            fut.set_result(res)


async def _run_proc(args: tuple, stdin: str | bytes | None, timeout: float,
                    env: dict[str, str] | None) -> Result:
    argv = [AWG2, "api", *(str(a) for a in args)]
    try:
        data = stdin.encode() if isinstance(stdin, str) else stdin
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**os.environ, **env} if env else None)
    except FileNotFoundError:
        return Result(False, 127, error=f"awg2 не найден ({AWG2}) — установи AWG Toolza")
    except OSError as e:
        return Result(False, 126, error=f"awg2 не запускается: {e}")
    except ValueError:                  # \0 или половина суррогатной пары: такое ни в аргумент, ни в stdin
        return Result(False, 2, error="В запросе недопустимые символы")
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        log.warning("awg2 api %s: нет ответа за %s с", " ".join(argv[2:4]), timeout)
        return Result(False, 124, error=f"awg2 не ответил за {int(timeout)} с")
    lines = out.decode(errors="replace").strip().splitlines()
    try:
        env = json.loads(lines[-1])
    except (IndexError, ValueError):
        tail = (out + err).decode(errors="replace").strip()[-500:]
        log.warning("awg2 api %s: ответ не JSON (rc=%s): %s", args[:2], proc.returncode, tail)
        if "нужен root" in tail:
            return Result(False, proc.returncode or 1, error="Бот запущен не от root — awg2 ему недоступен")
        if "api" in tail and ("Неизвестный аргумент" in tail or "--help" in tail):
            return Result(False, proc.returncode or 1,
                          error="Установленный awg2 не знает команду api — обнови AWG Toolza")
        return Result(False, proc.returncode or 1, log=tail, error="awg2 ответил не JSON")
    if not isinstance(env, dict):
        log.warning("awg2 api %s: JSON-ответ не является объектом", args[:2])
        return Result(False, proc.returncode or 1, error="awg2 вернул некорректный JSON-ответ")
    return _result(env, proc.returncode or 1)


def _result(env: dict, rc_fail: int) -> Result:
    """Ответ awg2 (объект ok/rc/data/log/error) → Result."""
    try:
        rc = int(env.get("rc") or 0)
    except (TypeError, ValueError, OverflowError):
        rc = rc_fail
    log_text = env.get("log") if isinstance(env.get("log"), str) else ""
    error = env.get("error") if isinstance(env.get("error"), str) else ""
    # Только JSON true означает успех: bool("false") в Python было бы True,
    # и панель показала бы успешное изменение, которого на сервере не было.
    return Result(env.get("ok") is True, rc, env.get("data"), log_text, error)


async def data(*args: Any, default: Any = None, **kw: Any) -> Any:
    """Только data успешного ответа, иначе default."""
    r = await call(*args, **kw)
    return r.data if r.ok and r.data is not None else default


@dataclass
class Packed:
    data: bytes
    name: str
    encrypted: bool


async def pack_backup(path: str) -> Packed | Result:
    """Бэкап из списка — на выдачу (в чат, скачиванием): awg2 собирает файл
    (каталог — в tar.gz, с паролем бэкапов — зашифрован), здесь он читается и
    удаляется. Ошибка — Result с причиной."""
    r = await call("backup", "pack", path, timeout=300)
    out = str(r.data.get("path") or "") if r.ok and isinstance(r.data, dict) else ""
    if not out:
        return r if not r.ok else Result(False, 1, error="awg2 не выдал файл бэкапа")
    try:
        data = await asyncio.to_thread(_read_drop, out)
    except OSError as e:
        return Result(False, 1, error=f"Файл бэкапа не прочитан: {e.strerror or e}")
    return Packed(data, str(r.data.get("name") or os.path.basename(out)), bool(r.data.get("encrypted")))


def _read_drop(path: str) -> bytes:
    """Прочитать выданный файл и убрать его с каталогом выдачи (backup-out/XXXXXX)."""
    try:
        with open(path, "rb") as f:
            return f.read()
    finally:
        try:
            os.unlink(path)
            parent = os.path.dirname(path)
            if os.path.basename(os.path.dirname(parent)) == "backup-out":
                os.rmdir(parent)
        except OSError:
            pass


async def job_start(*args: Any, stdin: str | bytes | None = None) -> Result:
    """Запуск задачи. data.id — её номер."""
    invalidate()
    return await call("job", "start", *args, stdin=stdin, timeout=60)


async def job_stop(job_id: str) -> Result:
    """Отменить задачу (awg2 прерывает только поиск и диагностику)."""
    return await call("job", "stop", job_id, timeout=30)


async def job_status(job_id: str, offset: int = 0) -> Result:
    r = await call("job", "status", job_id, offset, timeout=60)
    if isinstance(r.data, dict) and r.data.get("state") != "running":
        invalidate()                    # задача что-то поменяла — экраны после неё читают заново
    return r
