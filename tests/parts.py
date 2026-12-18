"""parts.py — длинный тест-файл идёт частями разом, каждая в своём процессе.

Разделы файла помечаются строкой-комментарием «# ══ часть: имя» (с любым
отступом: метки годятся и внутри большой функции теста). Куски с одной меткой —
одна часть; «# ══ часть: общее» и всё, что стоит до первой метки, — в каждой
части (общие помощники, итог в конце). Метки ставятся между целыми
операторами одного уровня. У каждой части своя песочница (sandbox.py создаёт
её при импорте), поэтому части не мешают друг другу.

    import parts
    parts.run(__file__)          # сразу после импортов

Часть исполняет файл после этой строки, а строки чужих частей заменены
пустыми: номера строк в ошибках — как в файле.

Без переменных окружения файл запускает все части разом и сводит итог.
AWG_TEST_PART=имя — только эта часть (так их и запускает сам файл);
AWG_TEST_SERIAL=1 — весь файл подряд в одном процессе, как без частей.
"""
import os
import re
import subprocess
import sys
import threading
import time

MARK = re.compile(r"^\s*# ══ часть: (\S+)")
COMMON = "общее"


def split(path):
    """Строки файла и куски после строки parts.run(...): (строки, [(часть, первая, последняя+1)])."""
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines(keepends=True)
    start = next(i for i, ln in enumerate(lines) if ln.startswith("parts.run(")) + 1
    chunks, name, first = [], COMMON, start
    for i in range(start, len(lines)):
        m = MARK.match(lines[i])
        if m:
            if i > first:
                chunks.append((name, first, i))
            name, first = m.group(1), i
    chunks.append((name, first, len(lines)))
    return lines, chunks


def names(chunks):
    out = []
    for name, _, _ in chunks:
        if name != COMMON and name not in out:
            out.append(name)
    return out


def _launch(path, chunks):
    """Все части разом; вывод — по порядку частей, итог — сумма их итогов."""
    todo = names(chunks)
    res = {}

    def go(name):
        t = time.time()
        r = subprocess.run([sys.executable, path, *sys.argv[1:]], env=dict(os.environ, AWG_TEST_PART=name),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        res[name] = (r.returncode, r.stdout, time.time() - t)

    threads = [threading.Thread(target=go, args=(n,)) for n in todo]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    checks = fails = 0
    bad = []
    for name in todo:
        rc, out, took = res[name]
        print(f"\n══ часть {name} ({took:.0f} с) ══")
        body, total = [], None
        for ln in out.splitlines():
            m = re.match(r"\s*проверок: (\d+), провалов: (\d+)", ln)
            if m:
                total = (int(m.group(1)), int(m.group(2)))
            else:
                body.append(ln)
        print("\n".join(body).rstrip())
        if total:
            checks += total[0]
            fails += total[1]
        if rc != 0 or total is None:
            bad.append(name)
            if total is None or not total[1]:
                print(f"  FAIL часть {name} оборвалась (код {rc})")
                fails += 1
    print(f"\nчастей: {len(todo)}, медленная: {max(res[n][2] for n in todo):.0f} с")
    print(f"проверок: {checks}, провалов: {fails}")
    sys.exit(1 if bad or fails else 0)


def run(path):
    """Точка входа: запускает части или исполняет свою часть в глобалах файла."""
    if os.environ.get("AWG_TEST_SERIAL"):
        return
    lines, chunks = split(path)
    part = os.environ.get("AWG_TEST_PART")
    if not part:
        _launch(path, chunks)
    if part not in names(chunks):
        sys.exit(f"нет части {part!r} (есть: {', '.join(names(chunks))})")
    keep = [False] * len(lines)
    for name, first, end in chunks:
        if name in (part, COMMON):
            keep[first:end] = [True] * (end - first)
    src = "".join(ln if ok else "\n" for ln, ok in zip(lines, keep))
    exec(compile(src, path, "exec"), sys._getframe(1).f_globals)
    sys.exit(0)
