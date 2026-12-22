#!/usr/bin/env python3
"""run_all.py — все наборы тестов разом, параллельно.

Наборы независимы: у каждого своя песочница во временном каталоге, свои
порты и браузер. Самые долгие стартуют первыми. Длинные наборы сами идут
частями разом (панель — по профилям и разделам; toolza, бот, xray_sub и
regress_f2f3 — tests/parts.py).

Запуск:  python3 tests/run_all.py [путь/к/awg2.sh] [-j N] [--only a,b] [--skip a,b] [--changed [REF]]
         без пути — dist/awg2.sh; -j — сколько наборов разом (по умолчанию —
         число ядер); имена — без «test_» (toolza, bot, panel…)
         --changed — быстрый прогон: только наборы, которые задевают файлы,
         изменённые с REF (по умолчанию — с ответвления от origin/main) вместе с
         незакоммиченными; панель — один профиль. Перед релизом — полный прогон.
Итог — строка на набор со временем; у упавшего — его строки FAIL и хвост журнала.
"""
import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# По убыванию длительности: долгие — первыми, короткие заполняют промежутки
SUITES = ["panel", "toolza", "xray_sub", "regress_f2f3", "bot", "web", "wgobf", "kernel_routing", "amnezia", "cps",
          "kernel_fix", "share_persistence", "meta_menu", "deep_robustness", "api_lock", "reliability", "net", "admins", "tunnels"]
# Браузерные наборы ждут ответа на каждом шаге — у них обычный приоритет; остальные
# (nice 10) берут процессор, который те не заняли: работы столько же, а таймаутов нет
BROWSER = {"panel", "web"}

ap = argparse.ArgumentParser(description="Все тесты параллельно")
ap.add_argument("awg2", nargs="?", default=os.path.join(HERE, "..", "dist", "awg2.sh"))
ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 2)
ap.add_argument("--only", default="")
ap.add_argument("--skip", default="")
ap.add_argument("--timeout", type=int, default=1500)
ap.add_argument("--changed", nargs="?", const="", default=None, metavar="REF")
opt = ap.parse_args()

# Быстрый прогон: путь файла → наборы, что его задевают (первое совпадение; нет
# совпадения — все наборы). Бот, панель и веб зовут awg2 по-настоящему, но в
# быстром прогоне правка src гоняет бота, только если задет API (api.sh, помощник
# на Python, Xray, обфускатор); остальное — полным прогоном перед релизом
SHELL = ["toolza", "regress_f2f3", "xray_sub", "kernel_fix", "kernel_routing", "amnezia", "cps", "meta_menu",
         "api_lock", "wgobf", "deep_robustness", "share_persistence", "reliability", "tunnels"]
BOTPY = ["bot", "deep_robustness", "share_persistence"]
RULES = [
    ("awg_bot/awgbot/webapp/", ["panel", "web"]),
    ("awg_bot/awgbot/panel.py", ["panel", "web", "bot"]),
    ("awg_bot/awgbot/webapp.py", ["panel", "web", "bot"]),
    ("awg_bot/awgbot/web", ["web", "panel"]),
    ("awg_bot/awgbot/net.py", ["net"] + BOTPY),
    ("awg_bot/awgbot/admins.py", ["admins"] + BOTPY),
    ("awg_bot/", BOTPY),
    ("awg-bot-install.sh", ["reliability", "bot", "toolza"]),
    ("src/lib/xray", ["xray_sub", "toolza", "tunnels", "bot"]),
    ("src/lib/wgobf", ["wgobf", "toolza", "tunnels", "bot"]),
    ("src/lib/amnezia", ["amnezia", "toolza"]),
    ("src/lib/module", ["kernel_fix", "toolza"]),
    ("src/lib/api.sh", SHELL + ["bot"]),
    ("src/py/", SHELL + ["bot"]),
    ("src/", SHELL),
    ("awg2.sh", SHELL),
    ("build.sh", SHELL),
    ("CHANGELOG.md", ["toolza", "bot"]),
    ("README.md", []),
    ("LICENSE", []),
    (".github/", []),
    ("tests/run_all.py", []),
    ("tests/parts.py", ["toolza", "bot"]),
    ("tests/ipemu.py", ["toolza", "tunnels", "kernel_routing"]),
    ("tests/kernel_routing.sh", ["kernel_routing"]),
    ("tests/panel_", ["panel"]),
    ("tests/web_", ["web"]),
]


def changed_suites(ref):
    """Наборы для файлов, изменённых с ref (и незакоммиченных); причина — по первому файлу."""
    git = lambda *a: subprocess.run(["git", "-C", os.path.join(HERE, ".."), *a], capture_output=True, text=True).stdout
    if not ref:
        ref = git("merge-base", "HEAD", "origin/main").strip() or "HEAD"
    files = set(git("diff", "--name-only", ref).split()) | set(git("ls-files", "--others", "--exclude-standard").split())
    picked = {}
    for f in sorted(files):
        m = re.match(r"tests/test_(\w+)\.py$", f)
        hit = [m.group(1)] if m and m.group(1) in SUITES else next((v for k, v in RULES if f.startswith(k)), SUITES)
        for n in hit:
            picked.setdefault(n, f)
    return ref, files, picked


fast = opt.changed is not None
if fast:
    ref, files, picked = changed_suites(opt.changed)
    print(f"быстрый прогон: изменено файлов с {ref[:12]}: {len(files)}")
    for n in SUITES:
        if n in picked:
            print(f"  {n:<18} ← {picked[n]}")
    if not picked:
        sys.exit("наборы не задеты — гонять нечего")
    # Панель — один профиль (lite: все экраны и мастер — в нём и в none)
    os.environ.setdefault("AWG_PANEL_ONLY", "lite,none")

names = [s.strip().removeprefix("test_") for s in opt.only.split(",") if s.strip()] or (
    [n for n in SUITES if n in picked] if fast else SUITES)
skip = {s.strip().removeprefix("test_") for s in opt.skip.split(",") if s.strip()}
unknown = [n for n in names if n not in SUITES]
if unknown:
    sys.exit(f"нет таких наборов: {', '.join(unknown)} (есть: {', '.join(SUITES)})")
names = [n for n in SUITES if n in names and n not in skip]
awg2 = os.path.abspath(opt.awg2)
if not os.path.isfile(awg2):
    sys.exit(f"нет {awg2} — собери: ./build.sh")

logdir = tempfile.mkdtemp(prefix="awg2-tests.")
lock = threading.Lock()
start = time.time()


# Набор (или его часть) пропущен целиком — нет зависимостей; это видно в итоге
SKIPS = ("ПРОПУСК", "тест бота пропущен", "Панель в браузере пропущена", "Веб-панель пропущена", "Браузер пропущен")


def summary(text):
    lines = [ln.strip() for ln in text.splitlines() if re.match(r"(проверок:|провалов:|Ran \d+|OK$|FAILED)", ln.strip())]
    skipped = [ln.strip() for ln in text.splitlines() if any(k in ln for k in SKIPS)]
    return " · ".join(lines[-2:] + ["ПРОПУЩЕНО: " + skipped[0][:80]] if skipped else lines[-2:])


def run(name):
    def go():
        t = time.time()
        log = os.path.join(logdir, name + ".log")
        try:
            with open(log, "w") as f:
                rc = subprocess.run([sys.executable, os.path.join(HERE, f"test_{name}.py"), awg2], stdout=f,
                                    stderr=subprocess.STDOUT, timeout=opt.timeout,
                                    preexec_fn=None if name in BROWSER else lambda: os.nice(10)).returncode
        except subprocess.TimeoutExpired:
            rc = "таймаут"
        return rc, time.time() - t, log
    rc, took, log = go()
    text = open(log, errors="replace").read()
    with lock:
        mark = "OK  " if rc == 0 else "FAIL"
        print(f"{mark} {name:<18} {took:6.0f} с  {summary(text)}", flush=True)
        if rc != 0:
            fails = [ln for ln in text.splitlines() if "FAIL" in ln][:15]
            print("\n".join("     " + ln.strip() for ln in fails) or text[-1500:], flush=True)
            print(f"     журнал: {log}", flush=True)
            if os.environ.get("GITHUB_ACTIONS"):
                print(f"::group::{name} — журнал целиком\n{text}\n::endgroup::", flush=True)
    return rc == 0


print(f"{len(names)} наборов, по {opt.jobs} разом, {os.path.relpath(awg2)}", flush=True)
with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, opt.jobs)) as pool:
    ok = list(pool.map(run, names))
bad = len(ok) - sum(ok)
print(f"\nвсего {time.time() - start:.0f} с, наборов: {len(ok)}, упало: {bad}" + ("" if bad else f"  (журналы: {logdir})"))
sys.exit(1 if bad else 0)
