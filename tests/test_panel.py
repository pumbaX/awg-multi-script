#!/usr/bin/env python3
"""test_panel.py — панель Mini App в настоящем браузере (Chromium через Playwright).

Поднимает panel_stand.py (сервер панели на песочнице awg2) с профилями
сервера lite и pro и без сервера и гоняет panel_drive.js: клиенты, сервер,
туннели, диагностика, бэкапы, обновление, мастер создания сервера, ошибки в
консоли, текст «null» на экранах. Нет node, Playwright или
Chromium — тест пропускается.

Профили lite и pro идут четырьмя частями по разделам сценария, без сервера —
целиком; все части разом, у каждой свой стенд. В конце — самые долгие шаги и
время разделов (по ним части делятся поровну).

Запуск:  python3 tests/test_panel.py [путь/к/dist/awg2.sh]
         (python с aiogram; AWG_PANEL_SHOTS=каталог — оставить скриншоты;
         AWG_PANEL_ONLY=lite или lite:b — только эти профили или части;
         AWG_PANEL_JOBS=N — частей разом; AWG_PANEL_SLOW=N — запас коротких ожиданий)
"""
import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
fails = checks = 0


def chk(label, cond, detail=""):
    global fails, checks
    checks += 1
    if cond:
        print(f"  OK   {label}")
    else:
        fails += 1
        print(f"  FAIL {label}" + (f"\n       {detail}" if detail else ""))


def skip(why):
    print(f"Панель в браузере пропущена: {why}")
    sys.exit(0)


node = shutil.which("node") or skip("нет node")
npm = shutil.which("npm") or skip("нет npm")
env = dict(os.environ)
env["NODE_PATH"] = subprocess.run([npm, "root", "-g"], capture_output=True, text=True).stdout.strip()
if subprocess.run([node, "-e", "require('playwright')"], env=env, capture_output=True).returncode:
    skip("нет Playwright для node (npm i -g playwright)")
try:
    import aiogram  # noqa: F401
except ImportError:
    skip("нет aiogram (pip install -r awg_bot/requirements.txt)")
if len(sys.argv) > 1:
    env["AWG2_SH"] = os.path.abspath(sys.argv[1])

keep = os.environ.get("AWG_PANEL_SHOTS")
# Кэш вызовов awg2 у стенда — 1 с, а не 5: сценарий ждёт его, когда меняет файлы мимо awg2
env.setdefault("AWG_API_CACHE_TTL", "1")
THEMES = {"lite": "light", "pro": "dark", "none": "light"}      # обе темы Telegram


def run_job(job):
    """Стенд и сценарий одной части профиля; итог — строки для отчёта (печать — по порядку)."""
    profile, part, sections = job
    rows = []
    out = os.path.join(keep, f"{profile}-{part}") if keep else tempfile.mkdtemp(prefix="panel-shots.")
    os.makedirs(out, exist_ok=True)
    stand = subprocess.Popen([sys.executable, os.path.join(HERE, "panel_stand.py")], env=dict(env, PROFILE=profile),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        ready = ""
        for line in stand.stdout:
            if line.startswith("READY"):
                ready = line.split()
                break
        if not ready:
            rows.append(("стенд панели поднялся", False, stand.stdout.read()[-800:] if stand.stdout else ""))
            return rows
        _, port, init, err, root = ready[:5]
        rows.append(("стенд панели поднялся", err == "-", err))
        try:
            run = subprocess.run([node, os.path.join(HERE, "panel_drive.js"), port, init, out, THEMES[profile], profile, root],
                                 env=dict(env, AWG_PANEL_SECTIONS=",".join(sections)), capture_output=True, text=True, timeout=900)
            output = run.stdout + run.stderr
        except subprocess.TimeoutExpired:
            output = "сценарий не уложился в 900 с"
        log = os.path.join(out, "run.log")
        lines = open(log).read().splitlines() if os.path.exists(log) else []
        rows.append(("сценарий браузера отработал", bool(lines), output[-800:]))
        # Итог (ERRORS) сценарий пишет последним: нет его — оборвался на полпути
        rows.append(("сценарий дошёл до конца", any(ln.startswith("ERRORS") for ln in lines), output[-800:]))
        sec = "head"
        for line in lines:
            if line.startswith(("OK", "FAIL")):
                status, _, rest = line.partition(" ")
                rows.append((rest.strip(), status == "OK", rest))
            elif line.startswith("ALERTS"):
                rows.append(("без неожиданных окон с ошибкой", line.strip() == "ALERTS []", line[:600]))
            elif line.startswith("ERRORS"):
                rows.append(("без ошибок в консоли страницы", line.strip() == "ERRORS []", line[:600]))
            elif line.startswith("SECTION"):
                sec = line.split()[1]
            elif line.startswith("TIME"):
                _, took, name = line.split(" ", 2)
                times.append((float(took), profile, sec, name.strip()))
        return rows
    finally:
        stand.terminate()
        stand.wait(timeout=20)
        if not keep:
            shutil.rmtree(out, ignore_errors=True)


# Части независимы (свои песочница, стенд, порт и браузер) — идут разом. Профиль
# режется по разделам сценария (section в panel_drive.js): раздел идёт со
# свежего стенда своего профиля. AWG_PANEL_JOBS=1 — по одному;
# AWG_PANEL_ONLY=lite или lite:screens — только эти профили или части
SECTIONS = ["head", "server", "ru", "tunnels", "diag", "backup", "update", "wgobf", "bot", "cards", "screens", "motion", "newyear"]
# Части — примерно поровну по времени (строка «Разделы» в конце отчёта)
PARTS = {
    "lite": {"a": ["head", "ru", "bot", "cards", "newyear"], "b": ["server", "diag", "update"],
             "c": ["tunnels", "backup", "motion"], "d": ["wgobf", "screens"]},
    "pro": {"a": ["head", "ru", "bot", "cards", "newyear"], "b": ["server", "diag", "update"],
            "c": ["tunnels", "backup"], "d": ["wgobf", "motion"]},
    "none": {"all": SECTIONS},
}
JOBS = [(profile, part, secs) for profile, parts in PARTS.items() for part, secs in parts.items()]
only = [x for x in os.environ.get("AWG_PANEL_ONLY", "").split(",") if x]
if only:
    JOBS = [j for j in JOBS if j[0] in only or f"{j[0]}:{j[1]}" in only]
times = []          # (секунды, профиль, раздел, шаг) — из строк TIME сценария
workers = max(1, int(os.environ.get("AWG_PANEL_JOBS") or len(JOBS)))
t0 = time.time()
with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
    results = list(pool.map(run_job, JOBS))
for (profile, part, _), rows in zip(JOBS, results):
    print(f"Профиль сервера: {profile}, тема {THEMES[profile]}, часть {part}")
    for label, ok, detail in rows:
        chk(label, ok, detail)

if times:
    print("\nСамые долгие шаги:")
    for took, profile, sec, name in sorted(times, reverse=True)[:12]:
        print(f"  {took:6.1f} с  {profile:<5} {sec:<8} {name[:80]}")
    by = {}
    for took, profile, sec, _ in times:
        by[(profile, sec)] = by.get((profile, sec), 0) + took
    print("Разделы, с:")
    for profile in PARTS:
        print(f"  {profile:<5} " + " ".join(f"{sec}={by[(profile, sec)]:.0f}" for sec in SECTIONS if (profile, sec) in by))
    print(f"Всего {time.time() - t0:.0f} с, частей: {len(JOBS)}")
print(f"\nпроверок: {checks}, провалов: {fails}")
sys.exit(1 if fails else 0)
